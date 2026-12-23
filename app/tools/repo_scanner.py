"""Collects facts about a cloned repository by reading its code. No AI is used here."""

import ast
import difflib
import re
import warnings
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from git import Repo

from utils.llm import ONLINE

ENTRY_NAMES = ["main.py", "app.py", "web_ui.py", "run.py", "server.py", "cli.py"]
# Programs in these folders are extras, not the project itself
SIDE_FOLDERS = {"examples", "example", "scripts", "docs", "benchmarks", "tools"}
# Set by the operating system, not by the user of the project
SYSTEM_ENV_VARS = {"HOME", "PATH", "USER", "USERNAME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "SHELL"}
# Larger or deeper files are generated or hostile, and could use up all memory
MAX_FILE_BYTES = 1_000_000
MAX_DEPTH = 200
MAX_PYTHON_FILES = 400 if ONLINE else 3000
RUN_TOOLS = r"(?:python3?|py|streamlit|uvicorn|gunicorn|flask|docker|docker-compose|jupyter|ollama)"


def is_test_file(path: str) -> bool:
    *folders, name = path.split("/")
    return (
        "tests" in folders or "test" in folders
        or name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"
    )


class RepoScanner:
    """Finds the structure, entry points and requirements of a repository"""

    def __init__(self, repo_path: str):
        self.root = Path(repo_path)
        with Repo(repo_path) as repo:
            tracked = [line.split("\t", 1) for line in repo.git.ls_files("-s", "-z").split("\0") if line]
        # Links (120000) are skipped so a repository can never make us read or change files outside it
        self.files = sorted({
            path for mode, path in tracked
            if not mode.startswith("120000") and (self.root / path).is_file() and not (self.root / path).is_symlink()
        })
        if sum(f.endswith(".py") for f in self.files) > MAX_PYTHON_FILES:
            raise ValueError(f"This repository has more than {MAX_PYTHON_FILES} Python files, which is too many for PatchCrew")
        self.trees: Dict[str, ast.Module] = {}
        self.python = {f: self._parse(f) for f in self.files if f.endswith(".py")}
        self._link_imports()
        self._find_env_vars()

    def scan(self) -> Dict:
        readme = next((f for f in self.files if f.lower() in ("readme.md", "readme.rst", "readme.txt", "readme")), None)
        readme_text = self.read(readme) if readme else ""
        commands = self._readme_commands(readme_text)
        return {
            "files": self.files,
            "tree": self._tree(),
            "python": self.python,
            "entry_points": self._entry_points(commands),
            "install": self._install_commands(),
            "env_vars": self._env_vars(),
            "notebooks": [f for f in self.files if f.endswith(".ipynb")],
            "docker": [f for f in self.files if re.fullmatch(r"dockerfile|(docker-)?compose\.ya?ml", Path(f).name.lower())],
            "readme": readme_text,
            "readme_commands": commands,
            "readme_missing_files": self._missing_files(commands),
        }

    def read(self, path: str) -> str:
        return (self.root / path).read_text(encoding="utf-8-sig", errors="replace")

    def read_exact(self, path: str) -> str:
        """Read a file that will be changed. Fails instead of losing characters."""
        try:
            return (self.root / path).read_bytes().decode("utf-8-sig").replace("\r\n", "\n")
        except UnicodeDecodeError as e:
            raise ValueError(f"{path} is not saved as UTF-8, so PatchCrew cannot change it safely") from e

    def encode_exact(self, path: str, text: str) -> bytes:
        """Turn text into a file with the line endings and marks that the original has"""
        original = (self.root / path).read_bytes() if path in self.files else b""
        if b"\r\n" in original:
            old = original.decode("utf-8-sig").split("\n")
            new = text.split("\n")
            usual = "\r" if original.count(b"\r\n") * 2 >= original.count(b"\n") else ""
            endings = [usual] * (len(new) - 1) + [""]
            # Lines keep the ending they had, so a file with mixed endings only changes where it should
            matcher = difflib.SequenceMatcher(None, [x.removesuffix("\r") for x in old], new, autojunk=False)
            for _, old_from, old_to, new_from, new_to in matcher.get_opcodes():
                for i, j in zip(range(old_from, old_to), range(new_from, new_to)):
                    endings[j] = "\r" if old[i].endswith("\r") else ""
            text = "\n".join(line + ending for line, ending in zip(new, endings))
        mark = b"\xef\xbb\xbf" if original.startswith(b"\xef\xbb\xbf") else b""
        return mark + text.encode("utf-8")

    # ---------- Python files ----------

    def _parse(self, path: str) -> Dict:
        """Read the useful facts from one Python file"""
        info = {
            "outline": "", "doc": "", "functions": [], "classes": [], "imports": [], "imported_by": [],
            "error": None, "skipped": False, "edits_path": False, "run_as": None, "app_name": None, "env_vars": [],
            "conditions": {}, "uses_when": {},
        }
        size = (self.root / path).stat().st_size
        if size > MAX_FILE_BYTES:
            info["error"], info["skipped"] = f"it is too large to check ({size / 1_000_000:.1f} MB)", True
            return info
        source = self.read(path)
        info["outline"] = source.strip()[:1500]
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")  # old-style escapes in the scanned code
                tree = ast.parse(source)
            if self._depth(tree) > MAX_DEPTH:
                raise RecursionError
        except (RecursionError, MemoryError):
            info["error"], info["skipped"] = "its code is nested too deeply to check", True
            return info
        except (SyntaxError, ValueError) as e:
            info["skipped"] = "nested" in str(e) or "complex" in str(e)  # would crash the scanning tools too
            info["error"] = f"line {e.lineno}: {e.msg}" if isinstance(e, SyntaxError) else str(e)
            return info

        info["doc"] = (ast.get_docstring(tree) or "").strip()
        info["functions"] = [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        info["classes"] = [n.name for n in tree.body if isinstance(n, ast.ClassDef)]
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                info["imports"] += [(0, a.name, None) for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                info["imports"] += [(node.level, node.module or "", a.name) for a in node.names]
        info["conditions"] = self._conditions(tree)
        info["outline"] = self._outline(tree)
        self.trees[path] = tree
        info["edits_path"] = any(
            isinstance(n, ast.Call) and ast.unparse(n.func) in ("sys.path.insert", "sys.path.append")
            for n in ast.walk(tree)
        )
        info["run_as"], info["app_name"] = self._how_it_runs(tree)
        return info

    @staticmethod
    def _depth(tree: ast.AST) -> int:
        level, depth = [tree], 0
        while level and depth <= MAX_DEPTH:
            level = [child for node in level for child in ast.iter_child_nodes(node)]
            depth += 1
        return depth

    @staticmethod
    def _outline(tree: ast.Module, limit: int = 2500) -> str:
        """What the file contains, without the details inside its functions"""
        def signature(node) -> str:
            doc = (ast.get_docstring(node) or "").strip().split("\n")[0]
            args = "" if isinstance(node, ast.ClassDef) else f"({ast.unparse(node.args)})"
            kind = "class" if isinstance(node, ast.ClassDef) else "def"
            return f"{kind} {node.name}{args}" + (f"  # {doc}" if doc else "")

        parts = []
        functions = (ast.FunctionDef, ast.AsyncFunctionDef)
        for node in tree.body:
            if isinstance(node, functions):
                parts.append(signature(node))
            elif isinstance(node, ast.ClassDef):
                parts.append(signature(node))
                parts += ["    " + signature(n) for n in node.body if isinstance(n, functions)]
            elif not isinstance(node, ast.Import):
                text = ast.unparse(node)
                parts.append(text if len(text) <= 300 else text[:300] + "...")
        # Functions say the most, so they come before the other lines when space is short
        parts.sort(key=lambda p: not p.lstrip().startswith(("class ", "def ")))
        return "\n".join(parts)[:limit]

    @staticmethod
    def _conditions(tree: ast.Module) -> Dict[str, str]:
        """Imports that depend on a choice, such as `if choice == "1"`, with that choice in words"""
        menu: Dict[str, str] = {}  # a printed line such as "1. Start the camera" explains choice 1
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and ast.unparse(node.func) in ("print", "input"):
                for text in (a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)):
                    for line in text.splitlines():
                        if option := re.match(r"\s*[\[(]?(\w{1,3})[\])}.:-]+\s*(\S.{0,60})$", line):
                            menu.setdefault(option[1], option[2].strip())

        found: Dict[str, str] = {}

        def visit(node: ast.AST, label: str) -> None:
            if isinstance(node, ast.If):
                for child in node.body:
                    visit(child, choice(node.test) or label)
                for child in node.orelse:
                    visit(child, label)
            elif isinstance(node, ast.Import) and label:
                for alias in node.names:
                    found.setdefault(alias.name, label)
            elif isinstance(node, ast.ImportFrom) and label:
                found.setdefault(node.module or "", label)
            else:
                for child in ast.iter_child_nodes(node):
                    visit(child, label)

        def choice(test: ast.expr) -> str:
            if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq)):
                return ""
            name, value = test.left, test.comparators[0]
            if isinstance(name, ast.Constant):
                name, value = value, name
            if not isinstance(value, ast.Constant) or not isinstance(value.value, (str, int)) or "__name__" in ast.unparse(name):
                return ""
            wanted = str(value.value)
            return f"Choose {wanted}: {menu[wanted]}" if wanted in menu else f"When {ast.unparse(name)[:40]} is {wanted[:40]}"

        visit(tree, "")
        return found

    def _find_env_vars(self) -> None:
        """Find the settings each file reads, also through helpers such as settings.text("X")"""
        readers: Dict[str, set] = {path: set() for path in self.python}  # helper functions per file

        found = True
        while found:  # a helper can call another helper
            found = False
            for path, tree in self.trees.items():
                for node in ast.walk(tree):
                    if not isinstance(node, ast.FunctionDef) or node.name in readers[path] or not node.args.args:
                        continue
                    first = next((a.arg for a in node.args.args if a.arg not in ("self", "cls")), None)
                    keys = self._env_keys(node, self._known_readers(path, readers))
                    if any(isinstance(k, ast.Name) and k.id == first for k in keys):
                        readers[path].add(node.name)
                        found = True

        for path, tree in self.trees.items():
            keys = self._env_keys(tree, self._known_readers(path, readers))
            names = {k.value for k in keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
            self.python[path]["env_vars"] = sorted(names - SYSTEM_ENV_VARS)

    def _known_readers(self, path: str, readers: Dict[str, set]) -> set:
        """Ways this file can call the helpers: text(...) or settings.text(...)"""
        names = set(readers[path])
        for used in self.python[path]["uses"]:
            module = Path(used).stem if Path(used).name != "__init__.py" else Path(used).parent.name
            names |= {f"{module}.{name}" for name in readers[used]}
            imported = {name for _, _, name in self.python[path]["imports"]}
            names |= readers[used] & imported
        return names

    @staticmethod
    def _env_keys(tree: ast.AST, helpers: set) -> List[ast.expr]:
        """The X in os.getenv(X), os.environ.get(X), os.environ[X] and helper(X)"""
        keys = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args:
                function = ast.unparse(node.func)
                if re.fullmatch(r"(os\.)?(getenv|environ\.get)", function) or function in helpers:
                    keys.append(node.args[0])
            elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
                if not re.fullmatch(r"(os\.)?environ", ast.unparse(node.value)):
                    continue
                keys.append(node.slice)
        return keys

    @staticmethod
    def _how_it_runs(tree: ast.Module) -> Tuple[Optional[str], Optional[str]]:
        """Decide if a file can be started, and with what"""
        streamlit_names, guard, runs_code, web_app = set(), False, False, None
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                streamlit_names |= {a.asname or a.name for a in node.names if a.name == "streamlit"}

        uses_streamlit = False
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom)):
                continue
            if isinstance(node, ast.If) and "__name__" in ast.unparse(node.test):
                guard = True
            if any(isinstance(n, ast.Name) and n.id in streamlit_names for n in ast.walk(node)):
                uses_streamlit = True
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and isinstance(node.targets[0], ast.Name):
                maker = ast.unparse(node.value.func).split(".")[-1]
                if maker in ("FastAPI", "Flask"):
                    web_app = (maker.lower(), node.targets[0].id)
            is_call = isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
            if is_call or isinstance(node, (ast.For, ast.While, ast.With)):
                runs_code = True

        if streamlit_names and (uses_streamlit or guard):
            return "streamlit", None
        if web_app and web_app[0] == "fastapi" and not guard:
            return web_app
        if guard:
            return "python", None
        if web_app:
            return web_app
        return ("script", None) if runs_code else (None, None)

    def _link_imports(self) -> None:
        """Work out which files of the repository import each other"""
        for path, info in self.python.items():
            info["uses"], info["run_from"] = [], None
            folder = Path(path).parent
            for level, module, name in info["imports"]:
                if level:
                    bases = [folder.joinpath(*[".."] * (level - 1))]
                    info["run_from"] = info["run_from"] or "."
                else:
                    bases = [folder, *folder.parents, Path("src")]
                target, base = self._find_module(path, module, name, bases)
                if target is None:
                    continue
                # The import only works when Python starts from this parent folder
                if not level and base in folder.parents and not info["edits_path"]:
                    info["run_from"] = base.as_posix()
                if module in info["conditions"]:
                    info["uses_when"].setdefault(target, info["conditions"][module])
                if target not in info["uses"]:
                    info["uses"].append(target)
                    self.python[target]["imported_by"].append(path)

    def _find_module(
        self, path: str, module: str, name: Optional[str], bases: List[Path]
    ) -> Tuple[Optional[str], Optional[Path]]:
        """Find the file that an import in `path` refers to"""
        parts = module.split(".") if module else []
        options = [parts + [name], parts] if name else [parts]
        for option in options:
            if not option:
                continue
            for base in bases:
                target = self.normal(base.joinpath(*option))
                for candidate in (f"{target}.py", f"{target}/__init__.py"):
                    # A file such as web/app.py can share its name with the package it imports
                    if candidate in self.python and candidate != path:
                        return candidate, base
        return None, None

    @staticmethod
    def normal(path: Path) -> str:
        """Resolve '..' without touching the disk"""
        parts = []
        for part in path.parts:
            if part == ".." and parts:
                parts.pop()
            elif part != "..":
                parts.append(part)
        return "/".join(parts) or "."

    # ---------- How to run ----------

    def _entry_points(self, readme_commands: List[str]) -> List[Dict]:
        """Files the user can start, the most likely one first"""
        entries = []
        for path, info in self.python.items():
            name = Path(path).name
            folders = path.split("/")[:-1]
            if is_test_file(path) or name in ("setup.py", "__init__.py", "conf.py"):
                continue
            module = path[:-3].replace("/", ".")
            # The author's own command is the best one, when the README has it
            written = [c for c in readme_commands if {path, f"./{path}", module} & set(c.replace("\\", "/").split())]
            if not info["run_as"] and not written:
                continue
            if info["run_as"] == "streamlit" and "pages" in folders:
                continue  # Streamlit opens these pages from the main file
            if info["imported_by"] and not written and info["run_as"] in ("script", "streamlit"):
                continue  # a helper file, not a starting point
            position = readme_commands.index(written[0]) if written else len(readme_commands)
            entries.append({"file": path, "position": position, "command": min(written, key=len) if written else self._command(path, info)})

        def rank(entry: Dict):
            path, info = entry["file"], self.python[entry["file"]]
            name = Path(path).name
            return (
                bool(SIDE_FOLDERS & set(path.split("/")[:-1])),
                name != "manage.py",
                info["run_as"] not in ("streamlit", "fastapi", "flask"),
                name not in ENTRY_NAMES,
                entry["position"],  # the order in which the README explains them
                info["run_as"] in ("script", None),
                bool([f for f in info["imported_by"] if not is_test_file(f)]),
                path.count("/"),
                path,
            )
        return sorted(entries, key=rank)

    def _command(self, path: str, info: Dict) -> str:
        def quote(text: str) -> str:
            return f'"{text}"' if " " in text else text

        run_from = info["run_from"]
        if run_from == "." and path.startswith("src/") and "src/__init__.py" not in self.python:
            run_from = "src"  # "src" only holds the package, it is not part of its name
        folder, _, name = path.rpartition("/")
        inner = path if run_from in (None, ".") else path[len(run_from) + 1:]
        module = inner[:-3].replace("/", ".")
        place = f"   (from inside the {run_from} folder)" if run_from not in (None, ".") else ""

        if name == "manage.py":
            return f"python {quote(path)} runserver"
        if info["run_as"] == "streamlit":
            return f"streamlit run {quote(path)}"
        if info["run_as"] == "fastapi":
            if run_from or not folder:
                return f"uvicorn {module}:{info['app_name']}{place}"
            return f"uvicorn {name[:-3]}:{info['app_name']} --app-dir {quote(folder)}"
        if info["run_as"] == "flask":
            return f"flask --app {module if run_from else quote(path)} run{place}"
        if run_from and "/" in path:
            return f"python -m {module}{place}"
        return f"python {quote(path)}"

    def _install_commands(self) -> List[str]:
        """Commands that install what the project needs"""
        found = [
            f for f in self.files
            if re.fullmatch(r"requirements\.txt", Path(f).name.lower()) and f.split("/")[0].lower() not in ("docs", "doc")
        ]
        commands = [f'pip install -r "{f}"' if " " in f else f"pip install -r {f}" for f in found]
        if not commands and {"pyproject.toml", "setup.py"} & set(self.files):
            commands.append("pip install .")
        for name in ("environment.yml", "environment.yaml"):
            if name in self.files:
                commands.append(f"conda env create -f {name}")
        return commands

    def _env_vars(self) -> List[str]:
        return sorted({v for path, info in self.python.items() if not is_test_file(path) for v in info["env_vars"]})

    @staticmethod
    def _readme_commands(text: str) -> List[str]:
        """Run commands written in the README's code blocks"""
        commands = []
        for block in re.findall(r"```[^\n]*\n(.*?)```", text, re.DOTALL):
            block = re.sub(r"\s*[\\`^]\s*\n\s*", " ", block)  # join commands split over lines
            for line in block.splitlines():
                line = re.sub(r"^\s*(\$|>|PS>)\s*", "", line)
                line = re.sub(r"\s+#.*$", "", line).strip()
                if re.match(rf"{RUN_TOOLS}\s+\S", line) and not re.match(r"python3?\s+-m\s+(venv|pip)\b", line):
                    if line not in commands:
                        commands.append(line)
        return commands

    def _missing_files(self, commands: List[str]) -> List[str]:
        """Python files that the README says to run but that do not exist"""
        missing = []
        for command in commands:
            for name in re.findall(r"(?:^|\s)([\w./\\-]+\.py)\b", command):
                wanted = "/" + name.replace("\\", "/").removeprefix("./").lstrip("/")
                if name not in missing and not any(f"/{f}".endswith(wanted) for f in self.python):
                    missing.append(name)
        return missing

    # ---------- Folder tree ----------

    def _tree(self, max_lines: int = 100) -> str:
        """Draw the folder structure, showing fewer levels when the project is large"""
        root: Dict = {}
        for path in self.files:
            node = root
            *folders, name = path.split("/")
            for folder in folders:
                node = node.setdefault(folder + "/", {})
            node[name] = None

        depth = max((f.count("/") for f in self.files), default=0) + 1
        lines = self._draw(root, depth)
        while len(lines) > max_lines and depth > 1:
            depth -= 1
            lines = self._draw(root, depth)
        return "\n".join(lines)

    def _draw(self, node: Dict, depth: int, prefix: str = "", max_files: int = 12) -> List[str]:
        folders = [n for n in node if node[n] is not None]
        files = [n for n in node if node[n] is None]
        if len(files) > max_files:
            # Code is what matters here, so data files are hidden first
            files.sort(key=lambda n: (not n.endswith(".py"), n))
            files = files[:max_files] + [f"... {len(files) - max_files} more files"]

        lines = []
        names = folders + files
        for i, name in enumerate(names):
            last = i == len(names) - 1
            inside = node.get(name)
            closed = f"  ({self._count(inside)} files)" if inside and depth == 1 else ""
            lines.append(f"{prefix}{'└── ' if last else '├── '}{name}{closed}")
            if inside and depth > 1:
                lines += self._draw(inside, depth - 1, prefix + ("    " if last else "│   "))
        return lines

    def _count(self, node: Dict) -> int:
        return sum(1 if inside is None else self._count(inside) for inside in node.values())
