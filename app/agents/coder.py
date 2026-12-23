import ast
import re
from typing import Callable, List

from utils.llm import ModelRouter

# About as much code as fits in the prompt together with the answer
MAX_CODE = 11_000


class EditError(Exception):
    """Raised when the model's answer cannot be applied to the file"""


class CoderAgent:
    """Changes one file to fix one problem"""

    def __init__(self, llm: ModelRouter, log: Callable[[str], None] = print):
        self.llm = llm
        self.log = log

    def write_fix(self, path: str, source: str, problem: str, focus: List[str], lines: List[int], feedback: str,
                  last_try: bool = False) -> str:
        """Ask the model for a fix and return the new content of the file"""
        prompt = f"""You fix one problem in a Python file with the smallest possible change.

File: {path}

Problem:
{problem[:4000]}

{"Your last attempt was not accepted:" + chr(10) + feedback[-2500:] + chr(10) if feedback else ""}
Code:
```python
{self.relevant_code(source, focus, lines)}
```

Answer only with one or more blocks in exactly this form:
<<<<<<< SEARCH
lines copied exactly from the code above
=======
the lines that replace them
>>>>>>> REPLACE

Rules:
- Copy the SEARCH lines exactly, with their indentation. Include enough lines to be found only once.
- Fix only this problem. Do not rename, reformat or remove anything else, and do not write tests.
- If you use something that is not imported yet, add the import with its own block."""
        answer = self.llm.generate(prompt, task="fix", temperature=0.2 if not feedback else 0.5, max_tokens=2500,
                                   last_try=last_try)
        return self.apply(source, answer)

    @staticmethod
    def relevant_code(source: str, focus: List[str], lines: List[int]) -> str:
        """The whole file, or only the parts that matter when it is long"""
        if len(source) <= MAX_CODE:
            return source.rstrip()
        all_lines = source.split("\n")
        tree = ast.parse(source)
        words = {w.lower() for w in focus}
        parts = []  # (importance, first line, last line)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            if any(first <= n <= node.end_lineno for n in lines):
                parts.append((0, first, node.end_lineno))
            elif node.name.lower() in words:
                parts.append((1, first, node.end_lineno))
            elif words & set(re.findall(r"\w+", "\n".join(all_lines[first - 1:node.end_lineno]).lower())):
                parts.append((2, first, node.end_lineno))
        parts += [(0, max(1, n - 15), min(len(all_lines), n + 15)) for n in lines]
        imports = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
        keep = {n for node in imports for n in range(node.lineno, node.end_lineno + 1)}
        size = sum(len(all_lines[n - 1]) + 1 for n in keep)
        for _, first, last in sorted(parts):
            new = [n for n in range(first, last + 1) if n not in keep]
            extra = sum(len(all_lines[n - 1]) + 1 for n in new)
            if size + extra <= MAX_CODE:
                keep.update(new)
                size += extra
        shown, previous = [], 0
        for n in sorted(keep):
            if n != previous + 1:
                shown.append("# ... code that is not shown ...")
            shown.append(all_lines[n - 1])
            previous = n
        return "\n".join(shown)

    @classmethod
    def apply(cls, source: str, answer: str) -> str:
        """Apply the SEARCH/REPLACE blocks of an answer"""
        blocks = re.findall(
            r"^<{5,9} ?SEARCH[^\n]*\n(.*?)^={5,9}[^\n]*\n(.*?)^>{5,9} ?REPLACE", answer, re.DOTALL | re.MULTILINE)
        if not blocks:
            raise EditError("The answer had no SEARCH/REPLACE block")
        for old, new in blocks:
            source = cls._replace(source, old.split("\n")[:-1], new.split("\n")[:-1])
        return source

    @staticmethod
    def _replace(source: str, old: List[str], new: List[str]) -> str:
        while old and not old[0].strip():
            old = old[1:]
        while old and not old[-1].strip():
            old = old[:-1]
        if not old:
            raise EditError("A SEARCH part was empty. Copy the lines that should change.")
        lines = source.split("\n")

        def places(clean: Callable[[str], str]) -> List[int]:
            wanted = [clean(x) for x in old]
            return [i for i in range(len(lines) - len(old) + 1) if [clean(x) for x in lines[i:i + len(old)]] == wanted]

        found = places(str.rstrip)
        shift = ""
        if not found:
            # Models often drop the indentation that all lines share
            found = places(str.strip)
            if len(found) == 1:
                pairs = [(o, r) for o, r in zip(old, lines[found[0]:]) if o.strip()]
                shifts = {r[:len(r) - len(r.lstrip())].removesuffix(o[:len(o) - len(o.lstrip())]) for o, r in pairs}
                if len(shifts) != 1:
                    raise EditError("The indentation of the SEARCH lines is different from the file")
                shift = shifts.pop()
        if not found:
            raise EditError("These SEARCH lines are not in the file:\n" + "\n".join(old[:8]))
        if len(found) > 1:
            raise EditError(f"These SEARCH lines are in the file {len(found)} times. Include more lines around them:\n" + "\n".join(old[:8]))
        lines[found[0]:found[0] + len(old)] = [shift + x if x.strip() else x for x in new]
        return "\n".join(lines)
