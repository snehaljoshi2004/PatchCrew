import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional

from dotenv import load_dotenv

from agents.analyzer import AnalyzerAgent
from agents.explainer import ExplainerAgent
from agents.reviewer import ReviewerAgent
from graph.fix_graph import ChangedCopy, Fixer
from tools.code_search import SearchError
from tools.issue_scanner import IssueScanner, ScanError
from tools.repo_scanner import RepoScanner
from tools.sandbox import Sandbox, SandboxError, packages_of
from utils.github_helper import GitHubError, GitHubHelper
from utils.llm import ONLINE, LLMError, ModelRouter
from utils.safe_text import for_display

load_dotenv()

# Outside every project, so a saved fix never changes the user's own code
SAVED_FIXES = Path.home() / "PatchCrew_fixes"

# Everything that can go wrong with a clear message for the user
CREW_ERRORS = (ValueError, OSError, GitHubError, SearchError, ScanError, SandboxError, LLMError)

# Problems that a change in the code cannot solve
NOT_FIXABLE = {
    "secret": "Removing it from the code is not enough, because it stays in the Git history. Cancel the key and create a new one.",
    "env-file": "Removing the file is not enough, because it stays in the Git history. Replace the keys in it first.",
    "missing-package": "Check yourself which of these packages you need, and add them to the requirements.",
    "readme": "Only you know what the README should say.",
}
# Small problems that Ruff can solve without changing what the code does
TIDY_RULES = "F401,F541"


class NotABug(ValueError):
    """Raised when an issue asks for something else than a bug fix"""


class PatchCrew:
    """Studies one repository at a time and fixes its problems"""

    def __init__(self, log: Callable[[str], None] = print):
        self.log = lambda text: log(for_display(text))  # receives a line of text for every step
        self.llm = ModelRouter()
        self.token = os.getenv("GITHUB_TOKEN", "").strip() or None
        self.github = GitHubHelper(self.token)
        self.repo_path: Optional[str] = None
        self.fixer: Optional[Fixer] = None
        self.info: Dict = {}
        self.saved: Dict[str, str] = {}  # changed file: the folder it was saved in

    def check_setup(self) -> None:
        """Make sure Ollama and the GitHub token work. Raises an error that says what is wrong."""
        self.llm.check()
        if self.token:
            self.github.check_token()
        elif not ONLINE:
            self.log("No GITHUB_TOKEN in .env: only public repositories, with a low hourly limit")
        if self.llm.has_stronger and not ONLINE:
            self.log(f"If the local model keeps failing, code is sent to {self.llm.hosted_model} at {self.llm.hosted_url}")

    def open(self, url: str) -> Dict:
        """Explain and check a repository, or find the cause of one GitHub issue"""
        self.close()
        owner, repo = self.github.parse_repo_url(url)
        issue_number = self.github.parse_issue_url(url)
        info = self.info = self.github.get_repo_info(owner, repo)
        issue = self.github.get_issue(owner, repo, issue_number) if issue_number else None
        reported = [] if issue else self.github.get_open_issues(owner, repo)

        self.log(f"Downloading {info['name']}")
        self.repo_path = self.github.clone_repo(info["clone_url"], info.get("private", False))
        self.log("Reading the files")
        scanner = RepoScanner(self.repo_path)
        facts = scanner.scan()

        if issue:
            issues = IssueScanner(scanner).find(facts)
            analysis = AnalyzerAgent(self.llm, self.log).analyze_issue(issue, self.repo_path)
            result = {"kind": "issue", "name": info["name"], "issue": issue, "facts": facts, "issues": issues, "reported": [], **analysis}
        else:
            reviewer = ReviewerAgent(self.llm, self.log)
            issues = reviewer.find_issues(scanner, facts)
            reviewer.explain_issues(scanner, issues)
            facts = ExplainerAgent(self.llm, self.log).explain(facts, issues, info["description"])
            result = {"kind": "repo", "name": info["name"], "facts": facts, "issues": issues, "reported": reported}

        # Without a requirements file, the names of the imported packages have to do
        packages = packages_of(scanner) or next(
            (i["new_files"]["requirements.txt"].split() for i in issues if i["rule"] == "no-requirements"), [])
        self.fixer = Fixer(self.llm, scanner, issues, Sandbox(packages), self.log)
        return result

    # ---------- Fixing ----------

    def fix(self, problems: List[Dict], force: bool = False) -> Dict:
        """Fix one or more problems. Each fix builds on the ones before it. Nothing is changed in the repository itself."""
        files: Dict[str, str] = {}
        results, solved, failed = [], [], []
        for number, problem in enumerate(problems, 1):
            if len(problems) > 1:
                self.log(f"Problem {number} of {len(problems)}: {problem['title']}")
            try:
                result = self._fix_one(problem, files, force)
            except NotABug:
                raise
            except CREW_ERRORS as e:
                if len(problems) == 1:
                    raise
                failed.append((problem["title"], str(e)))
                continue
            if result["fixed"]:
                files |= result["files"]
                results.append(result)
                solved.append(problem)
            else:
                failed.append((problem["title"], result["reason"]))

        def collect(key: str) -> List[str]:
            return list(dict.fromkeys(text for r in results for text in r[key]))

        return {"fixed": bool(solved), "files": files, "diff": self.fixer.diff(files), "solved": solved, "failed": failed,
                "proof": collect("proof"), "unproven": collect("unproven"), "warnings": collect("warnings")}

    def _fix_one(self, problem: Dict, files: Dict[str, str], force: bool) -> Dict:
        if problem.get("rule") in NOT_FIXABLE:
            raise ValueError(f"PatchCrew does not fix this one. {NOT_FIXABLE[problem['rule']]}")
        if not files:
            return self._fix_in(self.fixer, self.repo_path, problem, force)

        # Work on a copy that already has the earlier fixes, and look the problem up again: its line may have moved
        with ChangedCopy(self.fixer.scanner, files) as folder:
            scanner = RepoScanner(folder)
            issues = IssueScanner(scanner).find(scanner.scan())
            fixer = Fixer(self.llm, scanner, issues, self.fixer.sandbox, self.log)
            if problem.get("rule") == "tidy":
                problem = self.tidy_problem(scanner)
                if not problem:
                    return {"fixed": True, "files": {}, "proof": [], "unproven": [], "warnings": []}
            elif "number" not in problem:
                same = next((i for i in issues if Fixer.key(i) == Fixer.key(problem)), None)
                if not same:
                    return {"fixed": True, "files": {}, "proof": [], "unproven": [], "warnings": []}  # solved by an earlier fix
                problem = {**same, "detail": problem["detail"]}
            return self._fix_in(fixer, folder, problem, force)

    def _fix_in(self, fixer: Fixer, folder: str, problem: Dict, force: bool) -> Dict:
        if "number" not in problem:
            return fixer.fix(problem)
        Sandbox.check()  # a reported bug can only be proven by running a test
        analyzer = AnalyzerAgent(self.llm, self.log)
        kind = "BUG" if force else analyzer.kind_of(problem)
        if kind != "BUG":
            raise NotABug("This issue seems to ask for something new" if kind == "FEATURE" else "This issue seems to be a question")
        found = analyzer.find_files(problem, folder)
        paths = [f["file"] for f in found["relevant_files"]]
        if not paths:
            raise ValueError("No Python file seems to belong to this issue")
        self.log(f"Most likely file: {paths[0]}")
        return fixer.fix({**problem, "keywords": found["keywords"]}, paths[0])

    def tidy_problem(self, scanner: Optional[RepoScanner] = None) -> Optional[Dict]:
        """Unused imports and similar small things, as one problem with a known fix"""
        scanner = scanner or self.fixer.scanner
        files = []
        for path, info in scanner.python.items():
            users = [name for user in info["imported_by"] for _, module, name in scanner.python[user]["imports"]
                     if module.split(".")[-1] == Path(path).stem]
            imported = {name.split(".")[0] for _, module, name in info["imports"] if name} | {m.split(".")[0] for _, m, _ in info["imports"]}
            # An import that looks unused can be there for the files that import this one
            if not info["error"] and not path.endswith("__init__.py") and "*" not in users and not imported & set(users):
                files.append(path)
        with ChangedCopy(scanner, {}) as folder:
            for start in range(0, len(files), 100):  # Windows limits the length of a command
                subprocess.run([sys.executable, "-I", "-m", "ruff", "check", "--isolated", "--no-cache", "-q", "--fix", "--select", TIDY_RULES,
                                "--", *files[start:start + 100]], cwd=folder, capture_output=True, timeout=120)
            changed = RepoScanner(folder)
            new_files = {}
            for path in files:
                try:
                    if (new := changed.read_exact(path)) != scanner.read_exact(path):
                        new_files[path] = new
                except ValueError:
                    continue  # not UTF-8
        if not new_files:
            return None
        return {"title": f"Unused imports in {len(new_files)} files", "file": None, "rule": "tidy", "lines": [], "detail": "",
                "severity": "low", "new_files": new_files}

    # ---------- Using a fix ----------

    def can_open_pull_request(self) -> bool:
        return bool(not ONLINE and self.token and self.info.get("can_push"))

    def open_pull_request(self, result: Dict) -> str:
        """Send an approved fix to GitHub as a pull request and return its address"""
        def safe(text: str) -> str:
            # Text from the repository must not notify people or point to other issues
            return re.sub(r"([@#])", "\\1\u200b", for_display(text))

        solved = result["solved"]
        lines = []
        for problem in solved:
            lines.append(f"- Fixes #{problem['number']}" if "number" in problem else f"- {safe(problem['title'])}")
            if problem.get("detail"):
                lines.append(f"  {safe(problem['detail'])}")
        for heading, texts in (("Please look at this first", result["warnings"]), ("Checked", result["proof"]), ("Not checked", result["unproven"])):
            if texts:
                lines += ["", f"**{heading}**", *(f"- {safe(t)}" for t in texts)]
        lines += ["", "Opened by PatchCrew. Please read the change before you merge it."]

        self.log("Opening the pull request")
        title = safe(f"Fix: {solved[0]['title']}")[:100] + (f" and {len(solved) - 1} more" if len(solved) > 1 else "")
        return self.github.open_pull_request(self.info["name"], self.repo_path, f"patchcrew/{self._short_name(solved)}", title,
                                             "\n".join(lines), self.fixed_files(result))

    def save_fix(self, result: Dict) -> str:
        """Save the complete fixed files in the user's home folder and return that folder"""
        folder = (SAVED_FIXES / self.info["name"].split("/")[1] / self._short_name(result["solved"])).resolve()
        for path, content in self.fixed_files(result).items():
            target = (folder / path).resolve()
            if not target.is_relative_to(folder):
                raise ValueError(f"{path} is outside the folder for fixes")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            self.saved[path] = str(folder)
        return str(folder)

    def saved_elsewhere(self, result: Dict) -> List[str]:
        """Files that another saved fix also changes. Copying both would undo one of them."""
        folder = self._short_name(result["solved"])
        return [path for path in result["files"] if path in self.saved and Path(self.saved[path]).name != folder]

    def fixed_files(self, result: Dict) -> Dict[str, bytes]:
        return {path: self.fixer.scanner.encode_exact(path, text) for path, text in result["files"].items()}

    @staticmethod
    def _short_name(problems: List[Dict]) -> str:
        """A name for the folder and the branch, always the same for the same problems"""
        if len(problems) == 1 and "number" in problems[0]:
            return f"issue-{problems[0]['number']}"
        keys = json.dumps([[p.get("number"), p.get("file"), p["title"]] for p in problems])
        words = f"{len(problems)}-fixes" if len(problems) > 1 else re.sub(r"[^a-z0-9]+", "-", problems[0]["title"].lower()).strip("-")[:40]
        return f"{words.strip('-') or 'fix'}-{hashlib.sha256(keys.encode()).hexdigest()[:6]}"

    def close(self) -> None:
        """Delete the downloaded repository and its packages"""
        self.saved = {}
        if self.fixer:
            self.fixer.sandbox.close()
            self.fixer = None
        if self.repo_path:
            self.github.delete_repo(self.repo_path)
            self.repo_path = None
