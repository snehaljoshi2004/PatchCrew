"""Runs a project's tests inside Docker, so its code never runs on this computer.

The packages are installed first, with internet. That step only unpacks ready-made packages, so no
code of the project or of a package runs in it. The tests run afterwards, without internet.
"""

import ast
import re
import subprocess
import tomllib
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from tools.repo_scanner import RepoScanner
from utils.llm import ONLINE

IMAGE = "python:3.11-slim"
INSTALL_MINUTES = 15
TEST_MINUTES = 5

LIMITS = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "256", "--cpus", "2",
          "--memory", "4g", "--log-driver", "none", "--tmpfs", "/tmp:rw,size=256m,mode=1777"]
# Tests also get no internet, no root user, and no place to write except a temporary copy
LOCKED = [*LIMITS, "--network", "none", "--user", "1000:1000", "--read-only", "--tmpfs", "/work:rw,size=1g,mode=1777"]

# A plain package such as "requests>=2.31": no options, links or folders, which could run foreign code
PLAIN_PACKAGE = re.compile(r"[A-Za-z0-9][\w.-]*(\[[\w,. -]*\])?\s*([<>=!~][\w.*+!,<>=~ -]*)?(;[^@]*)?")


class SandboxError(Exception):
    """Raised when Docker is not running or the project cannot be prepared"""


class Sandbox:
    """One project's packages in Docker, used for all test runs of that project"""

    def __init__(self, packages: List[str]):
        self.packages = [p for p in packages if PLAIN_PACKAGE.fullmatch(p)]
        self.skipped = [p for p in packages if p not in self.packages]
        self.volume = f"patchcrew-{uuid.uuid4().hex[:12]}"
        self.ready = False
        self.problem: Optional[str] = None  # why preparing failed, so it is not tried again and again

    @staticmethod
    def check() -> None:
        if ONLINE:  # a server must never run code from strangers
            raise SandboxError("The online version does not run any code. Use PatchCrew on your own computer for that.")
        try:
            result = subprocess.run(["docker", "info"], capture_output=True, encoding="utf-8", errors="replace", timeout=30)
        except FileNotFoundError as e:
            raise SandboxError("Docker is not installed. PatchCrew needs it to test fixes safely.") from e
        except subprocess.TimeoutExpired as e:
            raise SandboxError("Docker does not answer. Restart Docker Desktop.") from e
        if result.returncode:
            raise SandboxError("Docker is not running. Open Docker Desktop and wait until the engine is running.")

    def prepare(self) -> None:
        if self.ready:
            return
        if self.problem:
            raise SandboxError(self.problem)
        self.check()
        pip = "pip install -q --disable-pip-version-check --only-binary :all: --target /deps"
        everything = " ".join(self._quote(p) for p in self.packages)
        one_by_one = "\n".join(f"{pip} {self._quote(p)} || echo SKIPPED {self._quote(p)}" for p in self.packages)
        script = f"""{pip} pytest {everything} > /tmp/out 2>&1 && exit 0
rm -rf /deps/* && {pip} pytest > /tmp/out 2>&1 || {{ tail -c 2000 /tmp/out; exit 1; }}
({one_by_one or ':'}) 2>/dev/null | grep ^SKIPPED
exit 0"""
        try:
            result = self._run(script, INSTALL_MINUTES, [
                *LIMITS, "--mount", f"type=volume,source={self.volume},target=/deps",
                "--mount", "type=volume,source=patchcrew-pip-cache,target=/root/.cache/pip",
            ])
            if result["code"]:
                raise SandboxError(f"The project's packages could not be installed:\n{result['output'][-600:]}")
        except SandboxError as e:
            self.problem = str(e)
            raise
        self.skipped += re.findall(r"^SKIPPED (.+)$", result["output"], re.MULTILINE)
        self.ready = True

    def run_tests(self, repo_path: str, tests: List[str], import_folder: str) -> Dict:
        """Run pytest on a copy of the project. No tests given means all of them."""
        self.prepare()
        paths = " ".join(self._quote("./" + t) for t in tests)
        script = f"""cp -r /src/. /work && cd /work || exit 99
timeout {int(TEST_MINUTES * 60)} python -m pytest -q -rfE --tb=short -p no:cacheprovider --continue-on-collection-errors {paths} > /tmp/out 2>&1
code=$?
tail -c 20000 /tmp/out
exit $code"""
        folders = ["/work", "/work/src"] + ([f"/work/{import_folder}"] if import_folder else []) + ["/deps"]
        result = self._run(script, TEST_MINUTES + 1, [
            *LOCKED, "--env", "PYTHONPATH=" + ":".join(folders), "--env", "PYTHONDONTWRITEBYTECODE=1", "--env", "HOME=/tmp",
            "--mount", f"type=volume,source={self.volume},target=/deps,readonly",
            "--mount", f"type=bind,source={Path(repo_path).resolve()},target=/src,readonly",
        ])
        output = result["output"]
        # pytest: 0 = passed, 1 = some failed, 2 = could not load the tests, 5 = there are no tests
        if result["code"] == 124:
            output += f"\nThe tests took longer than {TEST_MINUTES} minutes"
        elif result["code"] not in (0, 1, 2, 5):
            raise SandboxError(f"The tests could not run in Docker:\n{output[-600:]}")
        return {
            "passed": result["code"] == 0,
            "none": result["code"] == 5,
            "timed_out": result["code"] == 124,
            "failed": sorted(set(re.findall(r"^(?:FAILED|ERROR) (.+?)(?: - .*)?$", output, re.MULTILINE))),
            "output": output,
        }

    @staticmethod
    def _run(script: str, minutes: float, options: List[str]) -> Dict:
        name = f"patchcrew-{uuid.uuid4().hex[:12]}"
        finished = False
        try:
            result = subprocess.run(["docker", "run", "--rm", "--name", name, *options, IMAGE, "sh", "-c", script],
                                    capture_output=True, encoding="utf-8", errors="replace", timeout=minutes * 60)
            finished = True
        except subprocess.TimeoutExpired as e:
            raise SandboxError(f"Docker took longer than {minutes} minutes") from e
        finally:
            if not finished:  # also after Ctrl+C: stopping the docker command does not stop the container
                subprocess.run(["docker", "kill", name], capture_output=True)
        if result.returncode in (125, 126, 127):  # Docker itself failed
            raise SandboxError(f"Docker could not start the container:\n{result.stderr.strip()[-600:]}")
        return {"code": result.returncode, "output": result.stdout + result.stderr}

    def close(self) -> None:
        """Delete the installed packages. Downloads stay cached for next time."""
        if self.ready or self.problem:
            subprocess.run(["docker", "volume", "rm", "-f", self.volume], capture_output=True)
            self.ready = False

    @staticmethod
    def _quote(text: str) -> str:
        return "'" + text.replace("'", "'\\''") + "'"


def packages_of(scanner: RepoScanner) -> List[str]:
    """What the project says it needs. The files are only read, never run."""
    found: List[str] = []
    for path in scanner.files:
        name = Path(path).name.lower()
        if re.fullmatch(r"requirements([-_.]?(dev|test|tests))?\.txt", name) or (name.endswith(".txt") and Path(path).parent.name == "requirements"):
            for line in scanner.read(path).splitlines():
                line = re.sub(r"(^|\s)#.*", "", line).strip()
                if line and not re.match(r"(-r|--requirement|-c|--constraint)\b", line):
                    found.append(line)
    if "pyproject.toml" in scanner.files:
        try:
            data = tomllib.loads(scanner.read("pyproject.toml"))
        except tomllib.TOMLDecodeError:
            data = {}
        def table(*names: str) -> Dict:
            value = data
            for name in names:
                value = value.get(name) if isinstance(value, dict) else None
            return value if isinstance(value, dict) else {}

        groups = [table("project").get("dependencies")]
        groups += [g for n, g in table("project", "optional-dependencies").items() if re.search("test|dev", n)]
        groups += [g for n, g in table("dependency-groups").items() if re.search("test|dev", n)]
        found += [d for group in groups if isinstance(group, list) for d in group if isinstance(d, str)]
        found += [d for d in table("tool", "poetry", "dependencies") if d.lower() != "python"]
    if "setup.py" in scanner.trees:
        for node in ast.walk(scanner.trees["setup.py"]):
            if isinstance(node, ast.keyword) and node.arg in ("install_requires", "tests_require") and isinstance(node.value, ast.List):
                found += [e.value for e in node.value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return list(dict.fromkeys(found))
