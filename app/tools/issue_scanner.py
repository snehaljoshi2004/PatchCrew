"""Finds problems in a repository with checks and scanning tools. No AI is used here."""

import ast
import difflib
import inspect
import json
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from bandit.core import extension_loader

from tools.repo_scanner import MAX_FILE_BYTES, SIDE_FOLDERS, RepoScanner, is_test_file
from utils.safe_text import SECRETS

SEVERITIES = ["high", "medium", "low"]

# Rules that point to real mistakes, not to code style
RUFF_RULES = "E9,F,B002,B003,B005,B006,B012,B015,B016,B020,B021,B023,B025,B029,B030,B031,B035,PLE"
RUFF_IGNORED = "F405"  # repeats F403 for every name that is used
RUFF_HIGH = ("F821", "F822", "F823", "F7", "F50", "PLE")
RUFF_LOW = ("F401", "F403", "F541", "F841", "B023")  # B023 is harmless when the function is used at once
BANDIT_LOW = ("B108", "B310")  # often intended
BANDIT_SKIPPED = "B104,B615"  # listening on all addresses, unpinned model downloads: usually intended

# Packages that are imported under a different name than they are installed
PACKAGE_NAMES = {
    "attr": "attrs", "bs4": "beautifulsoup4", "crypto": "pycryptodome", "cv2": "opencv-python",
    "dateutil": "python-dateutil", "docx": "python-docx", "dotenv": "python-dotenv", "faiss": "faiss-cpu",
    "fitz": "pymupdf", "git": "gitpython", "github": "pygithub", "googleapiclient": "google-api-python-client",
    "jose": "python-jose", "jwt": "pyjwt", "magic": "python-magic", "mpl_toolkits": "matplotlib",
    "mysqldb": "mysqlclient", "openssl": "pyopenssl", "pil": "pillow", "pkg_resources": "setuptools",
    "pptx": "python-pptx", "psycopg2": "psycopg2-binary", "pypdf2": "pypdf2", "serial": "pyserial",
    "skimage": "scikit-image", "sklearn": "scikit-learn", "speech_recognition": "speechrecognition",
    "usb": "pyusb", "win32com": "pywin32", "win32api": "pywin32", "yaml": "pyyaml", "zmq": "pyzmq",
}

ONE_PC_PATH = re.compile(r"[A-Za-z]:[\\/]+[^\\/\s:*?\"<>|]+[\\/]|/(home|Users)/[^/\s]+/")


class ScanError(Exception):
    """Raised when a scanning tool is missing or fails"""


class IssueScanner:
    """Runs every check and returns the problems, the most serious first"""

    def __init__(self, scanner: RepoScanner):
        self.scanner = scanner
        self.issues: List[Dict] = []
        self.references: Dict[str, str] = {}

    def find(self, facts: Dict) -> List[Dict]:
        self.packages = self._declared_packages()
        self._check_imports()
        self._check_one_pc_paths()
        self._check_secrets()
        self._check_readme(facts)
        if self.scanner.python:
            self._run_ruff()
            self._run_bandit()

        grouped: Dict[Tuple, Dict] = {}
        for issue in sorted(self.issues, key=lambda i: i["line"] or 0):
            key = (issue["file"], issue["rule"], issue["title"])
            lines = grouped.setdefault(key, {**issue, "lines": []})["lines"]
            if issue["line"] and issue["line"] not in lines:
                lines.append(issue["line"])
        return sorted(
            grouped.values(),
            key=lambda i: (SEVERITIES.index(i["severity"]), is_test_file(i["file"] or ""), i["file"] or "", i["line"] or 0),
        )

    def _add(self, severity: str, title: str, file: Optional[str] = None, line: Optional[int] = None,
             detail: str = "", rule: str = "", reference: str = "", stops_file: bool = False,
             new_files: Optional[Dict[str, str]] = None, wanted: Optional[Dict] = None) -> None:
        self.issues.append({
            "severity": severity, "title": title, "file": file, "line": line,
            "detail": detail, "rule": rule, "reference": reference, "stops_file": stops_file,
            "new_files": new_files,  # the exact fix, when the check already knows it
            "wanted": wanted,  # for a broken import: the module, and the file that was probably meant
        })

    # ---------- Imports ----------

    def _check_imports(self) -> None:
        """Find imports of project files that do not exist, and of packages nobody installs"""
        missing: set = set()
        for path, tree in self.scanner.trees.items():
            folder = Path(path).parent
            for level, module, line, at_start in self._required_imports(tree):
                parts = module.split(".") if module else []
                if not parts:
                    continue
                if level:
                    base = Path(self.scanner.normal(folder.joinpath(*[".."] * (level - 1))))
                    if not self._exists(base, parts):
                        self._broken_import(path, line, module, [base], parts, at_start)
                    continue

                name = parts[0]
                if name in sys.stdlib_module_names or name == "__future__":
                    continue
                bases = [folder, *folder.parents, Path("src")]
                local = any(self._exists(base, [name], python_only=True) for base in bases)
                if self._is_declared(name):
                    continue  # an installed package can share its name with a folder
                if not local:
                    # Tests, examples and tooling often have their own list of packages
                    extra = is_test_file(path) or path.startswith(".") or SIDE_FOLDERS & set(path.split("/")[:-1])
                    if not extra and not self._exists_anywhere([name]):
                        missing.add(PACKAGE_NAMES.get(name.lower(), name))
                elif not any(self._exists(b, parts) for b in bases) and not self._exists_anywhere(parts):
                    self._broken_import(path, line, module, bases, parts, at_start)
        self._report_missing_packages(missing)

    @staticmethod
    def _required_imports(tree: ast.Module) -> Iterator[Tuple[int, str, int, bool]]:
        """Every import the code cannot do without: (level, module, line, runs when the file starts)"""
        def visit(node: ast.AST, at_start: bool) -> Iterator[Tuple[int, str, int, bool]]:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    yield 0, alias.name, node.lineno, at_start
            elif isinstance(node, ast.ImportFrom):
                yield node.level, node.module or "", node.lineno, at_start
            elif isinstance(node, ast.Try) and any(
                h.type is None or re.search(r"ImportError|ModuleNotFoundError|Exception", ast.unparse(h.type))
                for h in node.handlers
            ):
                return  # the author already handles a missing package
            elif isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test):
                return
            else:
                inside = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
                for child in ast.iter_child_nodes(node):
                    yield from visit(child, at_start and not inside)
        yield from visit(tree, True)

    def _exists(self, base: Path, parts: List[str], python_only: bool = False) -> bool:
        target = base.joinpath(*parts).as_posix()
        if python_only:
            return f"{target}.py" in self.scanner.python or any(f.startswith(target + "/") for f in self.scanner.python)
        # Compiled modules such as fast.pyx or fast.pyd count too
        return any(f.startswith((target + ".", target + "/")) for f in self.scanner.files)

    def _exists_anywhere(self, parts: List[str]) -> bool:
        """True if the module is in another folder; the project may be started from there"""
        target = "/" + "/".join(parts)
        return any(f"/{f}".endswith(target + ".py") or target + "/" in f"/{f}" for f in self.scanner.python)

    def _broken_import(self, path: str, line: int, module: str, bases: List[Path], parts: List[str], at_start: bool) -> None:
        if self._is_generated(bases, parts):
            return
        known = {f[:-3].replace("/", ".").removesuffix(".__init__"): f for f in self.scanner.python if f != path}
        full = [".".join([*b.parts, *parts]) for b in bases]
        found = {}
        for base, name in zip(bases, full):
            prefix = "".join(f"{p}." for p in base.parts)
            for match in difflib.get_close_matches(name, known, n=1, cutoff=0.85):
                if match.startswith(prefix):
                    found.setdefault(match.removeprefix(prefix), known[match])
        hint, new_files, meant = "", None, None
        if found:
            # The same module can be written in several ways; keep the one the author uses
            right = max(found, key=lambda m: difflib.SequenceMatcher(None, module, m).ratio())
            hint, meant = f"Did you mean {right}?", found[right]
            new_files = self._change_line(path, line, module, right)
        effect = "The file crashes as soon as it is used." if at_start else "The function crashes when it is called."
        self._add("high", f"Imports {module}, which does not exist", path, line,
                  f"{effect} {hint}".strip(), "broken-import", stops_file=at_start, new_files=new_files,
                  wanted={"module": module, "file": meant})

    def _change_line(self, path: str, line: int, old: str, new: str) -> Optional[Dict[str, str]]:
        try:
            lines = self.scanner.read_exact(path).split("\n")
        except ValueError:
            return None
        if old not in lines[line - 1]:
            return None
        lines[line - 1] = lines[line - 1].replace(old, new, 1)
        return {path: "\n".join(lines)}

    def _add_import(self, path: str, statement: str, module: Optional[str] = None) -> Optional[Dict[str, str]]:
        """Add an import below the last one, or below the one that already uses this module"""
        imports = [n for n in self.scanner.trees[path].body if isinstance(n, (ast.Import, ast.ImportFrom))]
        if module:
            imports = [n for n in imports if isinstance(n, ast.ImportFrom) and n.module == module and not n.level]
        if not imports:
            return None
        try:
            lines = self.scanner.read_exact(path).split("\n")
        except ValueError:
            return None
        lines.insert(imports[-1].end_lineno, statement)
        return {path: "\n".join(lines)}

    def _is_generated(self, bases: List[Path], parts: List[str]) -> bool:
        """Files listed in .gitignore, such as _version.py, are made later and are not missing"""
        paths = [f"{b.joinpath(*parts).as_posix()}.py" for b in bases]
        result = subprocess.run(["git", "check-ignore", *paths], cwd=self.scanner.root, capture_output=True)
        return result.returncode == 0

    # ---------- Packages ----------

    def _declared_packages(self) -> Optional[set]:
        """Every name in the dependency files, or None if there are no such files"""
        files = [
            f for f in self.scanner.files
            if re.fullmatch(r"(requirements.*\.(txt|in)|pyproject\.toml|setup\.(py|cfg)|pipfile|environment\.ya?ml)", Path(f).name.lower())
            or (Path(f).suffix == ".txt" and Path(f).parent.name == "requirements")
        ]
        if not files:
            return None
        text = "\n".join(re.sub(r"(^|\s)#.*", "", self.scanner.read(f)) for f in files)
        return {self._plain(word) for word in re.findall(r"[A-Za-z0-9][\w.-]*", text)}

    @staticmethod
    def _plain(name: str) -> str:
        return re.sub(r"[-_.]+", "-", name.lower())

    def _is_declared(self, name: str) -> bool:
        if not self.packages:
            return False
        wanted = {self._plain(name), PACKAGE_NAMES.get(name.lower(), "")} - {""}
        # opencv-python-headless also provides cv2, and google-genai provides google
        return any(p == w or p.startswith(w + "-") for w in wanted for p in self.packages)

    def _report_missing_packages(self, missing: set) -> None:
        if not missing:
            return
        names = ", ".join(sorted(missing, key=str.lower))
        if self.packages is None:
            self._add("medium", "There is no requirements.txt",
                      detail=f"Nobody can tell what to install. The code uses: {names}", rule="no-requirements",
                      new_files={"requirements.txt": "\n".join(sorted(missing, key=str.lower)) + "\n"})
        else:
            self._add("medium", f"Packages that are used but not in the requirements: {names}",
                      detail="Some may be installed together with another package, but nothing guarantees that.",
                      rule="missing-package")

    # ---------- Paths, secrets and README ----------

    def _check_one_pc_paths(self) -> None:
        for path, tree in self.scanner.trees.items():
            if is_test_file(path):
                continue
            docs = {
                id(node.value) for node in ast.walk(tree)
                if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
            }
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
                    if ONE_PC_PATH.match(node.value) and "\n" not in node.value:
                        self._add("medium", f"Path that only exists on one computer: {node.value[:80]}", path, node.lineno,
                                  "This cannot work for anyone else. Use a path inside the project or a setting.", "one-pc-path")

    def _check_secrets(self) -> None:
        for path in self.scanner.files:
            name = Path(path).name.lower()
            if name == ".env" or (name.startswith(".env.") and not re.search(r"example|sample|template|dist", name)):
                self._add("high", "The .env file is in the repository", path,
                          detail="It usually holds passwords or keys. Remove it, add it to .gitignore and replace those keys.",
                          rule="env-file")
            if (self.scanner.root / path).stat().st_size > MAX_FILE_BYTES:
                continue
            text = self.scanner.read(path)
            for kind, pattern in SECRETS.items():
                for match in re.finditer(pattern, text):
                    if len(set(match[0])) < 14:  # a placeholder such as sk-xxxxxxxx
                        continue
                    line = text.count("\n", 0, match.start()) + 1
                    # The secret itself is never shown
                    self._add("medium" if is_test_file(path) else "high", f"Contains what looks like a {kind}", path, line,
                              "Anyone who can see the code can use it. Cancel it and create a new one.", "secret")

    def _check_readme(self, facts: Dict) -> None:
        for missing in facts["readme_missing_files"]:
            self._add("medium", f"The README says to run {missing}, which does not exist", rule="readme")
        if not facts["readme"].strip():
            self._add("low", "There is no README", rule="readme")

    # ---------- Scanning tools ----------

    def _run_tool(self, name: str, *args: str) -> str:
        # -I keeps Python from running files of the scanned repository, for example its own json.py
        cmd = [sys.executable, "-I", "-m", name, *args]
        try:
            result = subprocess.run(cmd, cwd=self.scanner.root.resolve(), capture_output=True, encoding="utf-8",
                                    errors="replace", timeout=180)
        except subprocess.TimeoutExpired as e:
            raise ScanError(f"{name} took longer than 3 minutes") from e
        if result.returncode not in (0, 1):  # 1 = problems found
            raise ScanError(f"{name} failed: {result.stderr.strip()[-300:]}")
        if not result.stdout.strip():
            raise ScanError(f"{name} did not run. Install it with: pip install {name}\n{result.stderr.strip()[-300:]}")
        return result.stdout

    def _path(self, name: str) -> Optional[str]:
        """Turn a tool's file name into ours; None for files that are not checked"""
        path = Path(name)
        if path.is_absolute():
            root = self.scanner.root.resolve()
            path = path.parent.resolve() / path.name
            if not path.is_relative_to(root):
                return None
            path = path.relative_to(root)
        path = path.as_posix().removeprefix("./")
        return path if path in self.scanner.python and not is_test_file(path) else None

    def _skipped(self, option: str) -> List[str]:
        """Leave out files that are so large or deep that they would crash the tools"""
        names = [f"./{f}".replace(",", "?") if option == "-x" else f.replace(",", "?")
                 for f, info in self.scanner.python.items() if info["skipped"]]
        return [option, ",".join(names)] if names else []

    def _run_ruff(self) -> None:
        """Ruff finds likely bugs"""
        output = self._run_tool("ruff", "check", "--isolated", "--no-cache", "--target-version", "py313",
                                "--select", RUFF_RULES, "--ignore", RUFF_IGNORED, "--output-format", "json", *self._skipped("--exclude"), ".")
        for item in json.loads(output):
            path = self._path(item["filename"])
            if not path:
                continue
            rule = item["code"] or "invalid-syntax"
            broken = rule in ("invalid-syntax", "E999")
            severity = "high" if broken or rule.startswith(RUFF_HIGH) else "low" if rule in RUFF_LOW else "medium"
            title = f"Python cannot read this file: {item['message']}" if broken else item["message"]
            detail, new_files = self._missing_name(path, item["message"]) if rule == "F821" else ("", None)
            reference = "" if broken or severity == "low" else self._ruff_reference(rule)
            self._add(severity, title, path, item["location"]["row"], detail, rule, reference, stops_file=broken,
                      new_files=new_files)

    def _ruff_reference(self, rule: str) -> str:
        """Ruff's own explanation of a rule"""
        if rule not in self.references:
            self.references[rule] = json.loads(self._run_tool("ruff", "rule", rule, "--output-format", "json"))["explanation"]
        return self.references[rule]

    def _missing_name(self, path: str, message: str) -> Tuple[str, Optional[Dict[str, str]]]:
        """Look in the rest of the project for the import that was forgotten"""
        name = re.search(r"`(\w+)`", message)
        if not name:
            return "", None
        name = name[1]
        effect = "The program crashes when it reaches this code."
        here = Path(path).parent
        for other, info in self.scanner.python.items():
            if other != path and Path(other).parent == here and name in info["classes"] + info["functions"]:
                module = Path(other).stem
                return (f"{effect} {name} exists in {other} but is not imported here.",
                        self._add_import(path, f"from {module} import {name}", module))
        imports = Counter()
        for tree in self.scanner.trees.values():
            for node in ast.walk(tree):
                if isinstance(node, (ast.Import, ast.ImportFrom)) and not getattr(node, "level", 0):
                    for alias in node.names:
                        if (alias.asname or alias.name) == name:
                            source = f"from {node.module} " if isinstance(node, ast.ImportFrom) else ""
                            imports[f"{source}import {ast.unparse(alias)}"] += 1
        if imports:
            statement = imports.most_common(1)[0][0]
            return f"{effect} The import is missing. Other files here use: {statement}", self._add_import(path, statement)
        return "", None

    def _run_bandit(self) -> None:
        """Bandit finds security problems"""
        with tempfile.TemporaryDirectory(prefix="patchcrew_") as folder:
            # An own settings file, because Bandit would otherwise obey a .bandit file in the repository
            settings = Path(folder, "bandit.ini")
            settings.write_text("[bandit]\n", encoding="utf-8")
            output = self._run_tool("bandit", "-r", ".", "-ll", "-q", "-s", BANDIT_SKIPPED, "-f", "json",
                                    "--ini", str(settings), *self._skipped("-x"))
        for item in json.loads(output)["results"]:
            path = self._path(item["filename"])
            if path:
                certain = item["issue_severity"] == "HIGH" and item["issue_confidence"] != "LOW"
                severity = "low" if item["test_id"] in BANDIT_LOW else "high" if certain else "medium"
                self._add(severity, item["issue_text"].split("\n")[0], path,
                          item["line_number"], rule=item["test_id"],
                          reference="" if severity == "low" else self._bandit_reference(item["test_id"]))

    @staticmethod
    def _bandit_reference(rule: str) -> str:
        """Bandit's own explanation of a rule"""
        for plugin in extension_loader.MANAGER.plugins:
            if plugin.plugin._test_id == rule:
                return inspect.getdoc(plugin.plugin) or inspect.getdoc(sys.modules[plugin.plugin.__module__]) or ""
        return ""


def count_by_severity(issues: List[Dict]) -> str:
    counts = Counter(i["severity"] for i in issues)
    return ", ".join(f"{counts[s]} {s}" for s in SEVERITIES if counts[s]) or "none"
