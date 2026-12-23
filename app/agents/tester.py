import ast
import re
from pathlib import Path
from typing import Callable, Dict, List, Tuple

from agents.coder import CoderAgent
from tools.repo_scanner import is_test_file
from utils.llm import ModelRouter


class TesterAgent:
    """Writes a test that shows a reported bug"""

    def __init__(self, llm: ModelRouter, log: Callable[[str], None] = print):
        self.llm = llm
        self.log = log

    def write_test(self, issue: Dict, path: str, source: str, focus: List[str], module: str, feedback: str,
                   last_try: bool = False) -> str:
        """Return the code of a test that fails now and passes once the bug is fixed"""
        prompt = f"""Write a pytest test that proves this bug exists.

Bug report: {issue['title']}
{issue['body'][:3500]}

Code of {path}:
```python
{CoderAgent.relevant_code(source, focus, [])}
```

{"Your last test was not usable:" + chr(10) + feedback[-2000:] + chr(10) if feedback else ""}
Rules:
- The test must FAIL with the code above and PASS after the bug is fixed.
- Check the correct behaviour that the report asks for. Do not check that the bug happens.
- Import from the module like this: from {module} import ...
- Call the real code. Do not copy it into the test, and use no internet, files or user input.
- If the report would accept more than one result, choose the first one it names and test only that.
- Write one short test function. Answer only with the Python code."""
        answer = self.llm.generate(prompt, task="test", temperature=0.2 if not feedback else 0.5, max_tokens=1200,
                                   last_try=last_try)
        blocks = re.findall(r"```(?:python|py)?[ \t]*\n(.*?)```", answer, re.DOTALL)
        return (max(blocks, key=len) if blocks else answer).strip() + "\n"

    @staticmethod
    def keep_one(code: str, failing: List[str]) -> Tuple[str, List[str]]:
        """Keep only the first of several tests that fail because of the bug.

        Such tests can ask for different results, and then no fix could ever pass them all.
        Returns the shorter code and the names of the tests that were left out.
        """
        names = {re.sub(r"\[.*", "", test).split("::")[-1] for test in failing}
        found = [n for n in ast.parse(code).body if isinstance(n, ast.FunctionDef) and n.name in names]
        lines = code.split("\n")
        for node in reversed(found[1:]):
            first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            del lines[first - 1:node.end_lineno]
        return "\n".join(lines).strip() + "\n", [n.name for n in found[1:]]

    @staticmethod
    def problem_with(code: str, module: str) -> str:
        """Say why a test cannot be used, or return an empty text"""
        try:
            tree = ast.parse(code)
        except SyntaxError as e:
            return f"The test is not valid Python: line {e.lineno}: {e.msg}"
        if not any(isinstance(n, ast.FunctionDef) and n.name.startswith("test") for n in ast.walk(tree)):
            return "There is no test function"
        imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        imported |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        if module not in imported:
            return f"The test does not import the code from {module}"
        return ""

    @staticmethod
    def test_path(files: List[str], number: int) -> str:
        """Put the test next to the project's own tests, under a name that is not used yet"""
        folders = [Path(f).parent.as_posix() for f in files if is_test_file(f) and f.endswith(".py")]
        folder = max(set(folders), key=folders.count) if folders else "tests"
        base = f"test_issue_{number}" if folder == "." else f"{folder}/test_issue_{number}"
        path, extra = f"{base}.py", 2
        while path in files:
            path, extra = f"{base}_{extra}.py", extra + 1
        return path
