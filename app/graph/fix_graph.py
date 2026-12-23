"""The fixing workflow: write a test, write a fix, check it, test it, and try again when it fails."""

import ast
import difflib
import os
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, TypedDict

from langgraph.graph import END, START, StateGraph

from agents.coder import CoderAgent, EditError
from agents.tester import TesterAgent
from tools.issue_scanner import IssueScanner
from tools.repo_scanner import RepoScanner, is_test_file
from tools.sandbox import Sandbox, SandboxError
from utils.llm import LocalLLM

MAX_TRIES = 3


class FixState(TypedDict, total=False):
    problem: Dict          # a found problem or a GitHub issue
    path: str              # the file to change
    test_path: str
    test_code: str
    test_tries: int
    tries: int
    feedback: str          # why the last attempt was not accepted
    new_files: Dict[str, str]
    status: str            # "retry", "ok" or "failed"
    proof: List[str]       # what was checked
    unproven: List[str]    # what could not be checked
    reason: str


class Fixer:
    """Fixes problems of one repository. The original files are never changed."""

    def __init__(self, llm: LocalLLM, scanner: RepoScanner, issues: List[Dict], sandbox: Sandbox, log: Callable[[str], None] = print):
        self.scanner = scanner
        self.sandbox = sandbox
        self.log = log
        self.coder = CoderAgent(llm, log)
        self.tester = TesterAgent(llm, log)
        self.known = {self._key(i) for i in issues if i["severity"] != "low"}
        self.failed_before = None  # tests that already failed before any change
        self.graph = self._build()

    def _build(self):
        graph = StateGraph(FixState)
        graph.add_node("write_test", self._write_test)
        graph.add_node("write_fix", self._write_fix)
        graph.add_node("check", self._check)
        graph.add_node("run_tests", self._run_tests)
        graph.add_conditional_edges(START, lambda s: "write_test" if self._reported(s["problem"]) else "write_fix",
                                    ["write_test", "write_fix"])
        graph.add_conditional_edges("write_test", self._next("write_test", "write_fix"), ["write_test", "write_fix", END])
        graph.add_conditional_edges("write_fix", self._next("write_fix", "check"), ["write_fix", "check", END])
        graph.add_conditional_edges("check", self._next("write_fix", "run_tests"), ["write_fix", "run_tests", END])
        graph.add_conditional_edges("run_tests", self._next("write_fix", END), ["write_fix", END])
        return graph.compile()

    @staticmethod
    def _next(again: str, forward: str) -> Callable[[FixState], str]:
        return lambda state: {"retry": again, "ok": forward, "failed": END}[state["status"]]

    def fix(self, problem: Dict, path: str = "") -> Dict:
        """Try to fix a problem. Returns the changed files, the diff and what was proven."""
        state = self.graph.invoke({
            "problem": problem, "path": path or problem.get("file") or "", "tries": 0, "test_tries": 0,
            "feedback": "", "new_files": {}, "proof": [], "unproven": [], "reason": "",
        })
        fixed = state["status"] == "ok"
        files = dict(state["new_files"]) if fixed else {}
        if fixed and state.get("test_code"):
            files[state["test_path"]] = state["test_code"]
        return {
            "fixed": fixed, "files": files, "diff": self._diff(files), "tries": state["tries"],
            "proof": state["proof"], "unproven": state["unproven"], "reason": state["reason"],
        }

    # ---------- Steps ----------

    def _write_test(self, state: FixState) -> Dict:
        """Write a test that fails because of the reported bug"""
        issue, path = state["problem"], state["path"]
        tries = state["test_tries"] + 1
        self.log(f"Writing a test that shows the bug (try {tries} of {MAX_TRIES})")
        module = self._module(path)
        code = self.tester.write_test(issue, path, self._source(path), issue["keywords"], module, state["feedback"])
        test_path = self.tester.test_path(self.scanner.files, issue["number"])

        problem = self.tester.problem_with(code, module)
        if not problem:
            self.log("Running the test on the current code, where it should fail")
            result = self._test({test_path: code}, [test_path], path)
            wrong = re.search(r"^E\s+(ImportError|ModuleNotFoundError|NameError|fixture .*)", result["output"], re.MULTILINE)
            if result["passed"]:
                problem = "The test passed, although the bug is not fixed yet. It does not show the bug."
            elif result["timed_out"] or result["none"] or wrong or not result["failed"]:
                problem = "The test itself does not work:\n" + self._short(result["output"])
        if problem:
            if tries < MAX_TRIES:
                return {"test_tries": tries, "feedback": problem, "status": "retry"}
            return {"test_tries": tries, "status": "failed", "reason": f"No test could show the bug. Last try: {problem}"}
        return {
            "test_tries": tries, "test_path": test_path, "test_code": code, "feedback": "", "status": "ok",
            "proof": ["A new test fails on the current code, so it shows the bug"],
        }

    def _write_fix(self, state: FixState) -> Dict:
        problem, tries = state["problem"], state["tries"] + 1
        proof = state["proof"][:1] if state.get("test_code") else []  # forget what an earlier attempt proved
        if problem.get("new_files"):  # the scanner already knows the exact fix
            if tries > 1:
                return {"tries": tries - 1, "status": "failed", "reason": state["feedback"]}
            self.log("Applying the fix, no AI needed")
            return {"tries": tries, "new_files": problem["new_files"], "proof": proof, "status": "ok"}

        self.log(f"Writing a fix (try {tries} of {MAX_TRIES})")
        path, source = state["path"], self._source(state["path"])
        if self._reported(problem):
            text = f"{problem['title']}\n{problem['body']}\n\nThis test must pass:\n{state['test_code']}"
            focus, lines = problem["keywords"], []
        else:
            text = f"{problem['title']} (line {', '.join(map(str, problem['lines']))})\n{problem['detail']}\n{problem['reference'][:1500]}"
            focus, lines = [], problem["lines"]
        try:
            new = self.coder.write_fix(path, source, text, focus, lines, state["feedback"])
            if new == source:
                raise EditError("The change did not change anything")
        except EditError as e:
            return self._again(tries, str(e))
        return {"tries": tries, "new_files": {path: new}, "proof": proof, "status": "ok"}

    def _check(self, state: FixState) -> Dict:
        """Check the changed code without running it"""
        self.log("Checking the changed code")
        for path, new in state["new_files"].items():
            if not path.endswith(".py"):
                continue
            try:
                after = ast.parse(new)
            except (SyntaxError, ValueError) as e:
                return self._again(state["tries"], f"The changed file is not valid Python: {e}")
            if path in self.scanner.trees:
                lost = self._names(self.scanner.trees[path]) - self._names(after)
                if lost:
                    return self._again(state["tries"], f"The change removed {', '.join(sorted(lost))}. Keep everything else in place.")

        with _Copy(self.scanner, state["new_files"]) as folder:
            scanner = RepoScanner(folder)
            left = {self._key(i) for i in IssueScanner(scanner).find(scanner.scan()) if i["severity"] != "low"}
        proof = list(state["proof"])
        if not self._reported(state["problem"]):
            if self._key(state["problem"]) in left:
                return self._again(state["tries"], f"The problem is still there: {state['problem']['title']}")
            proof.append("The check that found the problem no longer finds it")
        new_problems = left - self.known
        if new_problems:
            return self._again(state["tries"], "The change caused a new problem: " + "; ".join(k[2] for k in sorted(new_problems, key=str)))
        proof.append("The change causes no new problems in the other checks")
        return {"proof": proof, "status": "ok"}

    def _run_tests(self, state: FixState) -> Dict:
        """Run the new test and the project's own tests in Docker"""
        proof, unproven = list(state["proof"]), []
        files, path = dict(state["new_files"]), state["path"]
        own_tests = any(is_test_file(f) and re.search(r"(^|/)(test_[^/]*|[^/]*_test)\.py$", f) for f in self.scanner.files)
        try:
            if state.get("test_code"):
                files[state["test_path"]] = state["test_code"]
                self.log("Running the new test on the fixed code")
                result = self._test(files, [state["test_path"]], path)
                if not result["passed"]:
                    return self._again(state["tries"], "The new test still fails:\n" + self._short(result["output"]))
                proof.append("The new test passes on the fixed code")
            if own_tests:
                if self.failed_before is None:
                    self.log("Running the project's tests on the current code")
                    before = self._test({}, [], path)
                    self.failed_before = None if before["timed_out"] else set(before["failed"])
                if self.failed_before is None:
                    unproven.append("The project's own tests take too long to run")
                else:
                    self.log("Running the project's tests on the fixed code")
                    result = self._test(files, [], path)
                    broken = set(result["failed"]) - self.failed_before
                    if broken or result["timed_out"]:
                        return self._again(state["tries"], f"Tests that passed before now fail: {', '.join(sorted(broken)) or 'they never finish'}\n"
                                           + self._short(result["output"]))
                    count = len(self.failed_before)
                    proof.append("The project's own tests give the same result as before"
                                 + (f" ({count} already failed)" if count else ", and all pass"))
            else:
                unproven.append("The project has no tests of its own, so nothing shows that the rest still works")
        except SandboxError as e:
            unproven.append(f"The project's tests did not run. {e}")
        return {"proof": proof, "unproven": unproven, "status": "ok"}

    # ---------- Helpers ----------

    @staticmethod
    def _again(tries: int, feedback: str) -> Dict:
        if tries < MAX_TRIES:
            return {"tries": tries, "feedback": feedback, "status": "retry", "new_files": {}}
        return {"tries": tries, "status": "failed", "reason": f"No fix passed the checks. Last try: {feedback}"}

    @staticmethod
    def _reported(problem: Dict) -> bool:
        return "number" in problem

    @staticmethod
    def _key(issue: Dict) -> tuple:
        return issue["file"], issue["rule"], issue["title"]

    @staticmethod
    def _names(tree: ast.Module) -> set:
        return {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}

    @staticmethod
    def _short(output: str) -> str:
        return output.strip()[-1800:]

    def _source(self, path: str) -> str:
        return self.scanner.read_exact(path)

    def _module(self, path: str) -> str:
        """The name to import a file by. The folders for this are set in the sandbox."""
        folder, _, name = path.rpartition("/")
        if folder and self.scanner.python[path]["run_from"] is None and f"{folder}/__init__.py" not in self.scanner.python:
            return name[:-3]
        return path.removeprefix("src/")[:-3].replace("/", ".")

    def _test(self, files: Dict[str, str], tests: List[str], path: str) -> Dict:
        with _Copy(self.scanner, files) as folder:
            return self.sandbox.run_tests(folder, tests, path.rpartition("/")[0])

    def _diff(self, files: Dict[str, str]) -> str:
        parts = []
        for path, new in files.items():
            old = self._source(path) if path in self.scanner.files else ""
            lines = difflib.unified_diff(old.splitlines(), new.splitlines(), f"a/{path}" if old else "/dev/null", f"b/{path}", lineterm="")
            parts.append("\n".join(lines))
        return "\n".join(parts)


class _Copy:
    """A temporary copy of the repository with some files changed"""

    def __init__(self, scanner: RepoScanner, files: Dict[str, str]):
        self.scanner = scanner
        self.files = files

    def __enter__(self) -> str:
        self.folder = tempfile.mkdtemp(prefix="patchcrew_")
        shutil.copytree(self.scanner.root, self.folder, dirs_exist_ok=True, symlinks=True)
        os.chmod(self.folder, 0o755)  # the tests run as another user
        for path, text in self.files.items():
            target = Path(self.folder, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(self.scanner.encode_exact(path, text))
        subprocess.run(["git", "add", "-A", "-N"], cwd=self.folder, capture_output=True)
        return self.folder

    def __exit__(self, *_) -> None:
        def make_writable(remove, path, _):
            os.chmod(path, stat.S_IWRITE)
            remove(path)
        shutil.rmtree(self.folder, onerror=make_writable)
