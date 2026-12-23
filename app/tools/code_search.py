import json
import os
import subprocess
from typing import Dict, List


class SearchError(Exception):
    """Raised when ripgrep is missing or fails"""


class CodeSearch:
    """Searches the Python files of a repository using ripgrep"""

    def __init__(self, repo_path: str):
        self.repo_path = repo_path

    def search_keyword(self, keyword: str) -> List[Dict]:
        """Find every line that contains the keyword as a whole word"""
        # -F: plain text, not a regex   -i: ignore case   -w: whole words only
        output = self._run(["--json", "-F", "-i", "-w", "-e", keyword, "."])

        results = []
        for line in filter(None, output.split("\n")):
            event = json.loads(line)
            if event["type"] != "match":
                continue
            data = event["data"]
            path = data["path"].get("text")
            if path is None:  # file name is not valid UTF-8
                continue
            results.append({
                "file": self._clean_path(path),
                "line_number": data["line_number"],
                "content": data["lines"].get("text", "").strip(),
            })
        return results

    def list_files(self) -> List[str]:
        """List every Python file in the repository"""
        return [self._clean_path(p) for p in filter(None, self._run(["--files", "."]).split("\n"))]

    def get_file_content(self, file_path: str) -> str:
        """Read a file from the repository"""
        with open(os.path.join(self.repo_path, file_path), "r", encoding="utf-8") as f:
            return f.read()

    def _run(self, args: List[str]) -> str:
        """Run ripgrep inside the repository and return its output"""
        cmd = ["rg", "--no-config", "--glob", "*.py", *args]
        try:
            result = subprocess.run(
                cmd, cwd=self.repo_path, capture_output=True, encoding="utf-8",
                errors="replace", timeout=30,
            )
        except FileNotFoundError as e:
            raise SearchError(
                "Could not start ripgrep. Check that `rg --version` works and that "
                f"this folder exists: {self.repo_path}"
            ) from e
        except subprocess.TimeoutExpired as e:
            raise SearchError("ripgrep took longer than 30 seconds") from e

        # 0 = matches found, 1 = no matches, anything else = error
        if result.returncode not in (0, 1):
            raise SearchError(f"ripgrep failed: {result.stderr.strip()}")
        return result.stdout

    @staticmethod
    def _clean_path(path: str) -> str:
        """Turn '.\\src\\app.py' or './src/app.py' into 'src/app.py'"""
        return path.replace("\\", "/").removeprefix("./")
