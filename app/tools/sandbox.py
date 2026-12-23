"""Runs a project's tests inside Docker, so its code never runs on this computer."""

import re
import subprocess
import uuid
from pathlib import Path
from typing import Dict, List

IMAGE = "python:3.11-slim"
INSTALL_MINUTES = 15
TEST_MINUTES = 5

# Tests get no internet, no extra rights, and limited memory and processes
LOCKED = [
    "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "1000:1000",
    "--read-only", "--tmpfs", "/tmp:rw,size=256m,mode=1777", "--tmpfs", "/work:rw,size=1g,mode=1777",
    "--memory", "4g", "--pids-limit", "256", "--cpus", "2",
]


class SandboxError(Exception):
    """Raised when Docker is not running or the project cannot be prepared"""


class Sandbox:
    """One project's packages in Docker, used for all test runs of that project"""

    def __init__(self, files: List[str], packages: List[str]):
        self.files = files
        self.packages = packages  # used when the project has no requirements file
        self.volume = f"patchcrew-{uuid.uuid4().hex[:12]}"
        self.ready = False

    @staticmethod
    def check() -> None:
        try:
            result = subprocess.run(["docker", "info"], capture_output=True, encoding="utf-8", errors="replace", timeout=30)
        except FileNotFoundError as e:
            raise SandboxError("Docker is not installed. PatchCrew needs it to test fixes safely.") from e
        except subprocess.TimeoutExpired as e:
            raise SandboxError("Docker does not answer. Restart Docker Desktop.") from e
        if result.returncode:
            raise SandboxError("Docker is not running. Open Docker Desktop and wait until the engine is running.")

    def prepare(self, repo_path: str) -> None:
        """Install the project's packages. This step needs the internet, so none of the project's tests run in it."""
        if self.ready:
            return
        self.check()
        wanted = [f for f in self.files if re.fullmatch(r"requirements([-_.]?(dev|test|tests))?\.txt", Path(f).name.lower())]
        needs = ["pytest", *(f"-r {self._quote('/src/' + f)}" for f in wanted)]
        if not wanted and {"pyproject.toml", "setup.py"} & set(self.files):
            needs.append("/tmp/project")
        elif not wanted:
            needs += [self._quote(p) for p in self.packages]
        # Everything in one command, so pip chooses versions that fit together
        script = "cp -r /src /tmp/project && pip install -q --disable-pip-version-check --target /deps " + " ".join(needs)

        result = self._run(repo_path, script, INSTALL_MINUTES, [
            "--mount", f"type=volume,source={self.volume},target=/deps",
            "--mount", "type=volume,source=patchcrew-pip-cache,target=/root/.cache/pip",
        ])
        if result["code"]:
            raise SandboxError(f"The project's packages could not be installed:\n{result['output'][-600:]}")
        self.ready = True

    def run_tests(self, repo_path: str, tests: List[str], import_folder: str) -> Dict:
        """Run pytest on a copy of the project. No tests given means all of them."""
        self.prepare(repo_path)
        paths = " ".join(self._quote(t) for t in tests)
        script = f"""cp -r /src/. /work && cd /work || exit 99
timeout {int(TEST_MINUTES * 60)} python -m pytest -q -rfE --tb=short -p no:cacheprovider --continue-on-collection-errors {paths} > /tmp/out 2>&1
code=$?
tail -c 20000 /tmp/out
exit $code"""
        folders = ["/work", "/work/src"] + ([f"/work/{import_folder}"] if import_folder else []) + ["/deps"]
        result = self._run(repo_path, script, TEST_MINUTES + 1, [
            *LOCKED, "--env", "PYTHONPATH=" + ":".join(folders), "--env", "PYTHONDONTWRITEBYTECODE=1", "--env", "HOME=/tmp",
            "--mount", f"type=volume,source={self.volume},target=/deps,readonly",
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
            "failed": sorted(set(re.findall(r"^(?:FAILED|ERROR) (\S+)", output, re.MULTILINE))),
            "output": output,
        }

    def _run(self, repo_path: str, script: str, minutes: int, options: List[str]) -> Dict:
        name = f"patchcrew-{uuid.uuid4().hex[:12]}"
        cmd = [
            "docker", "run", "--rm", "--name", name, *options,
            "--mount", f"type=bind,source={Path(repo_path).resolve()},target=/src,readonly",
            IMAGE, "sh", "-c", script,
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=minutes * 60)
        except subprocess.TimeoutExpired as e:
            # Stopping the docker command does not stop the container itself
            subprocess.run(["docker", "kill", name], capture_output=True)
            raise SandboxError(f"Docker took longer than {minutes} minutes") from e
        if result.returncode in (125, 126, 127):  # Docker itself failed
            raise SandboxError(f"Docker could not start the container:\n{result.stderr.strip()[-600:]}")
        return {"code": result.returncode, "output": result.stdout + result.stderr}

    def close(self) -> None:
        """Delete the installed packages. Downloads stay cached for next time."""
        if self.ready:
            subprocess.run(["docker", "volume", "rm", "-f", self.volume], capture_output=True)
            self.ready = False

    @staticmethod
    def _quote(text: str) -> str:
        return "'" + text.replace("'", "'\\''") + "'"
