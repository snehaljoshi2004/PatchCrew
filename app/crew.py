import os
import re
from pathlib import Path
from typing import Callable, Dict, Optional

from dotenv import load_dotenv

from agents.analyzer import AnalyzerAgent
from agents.explainer import ExplainerAgent
from agents.reviewer import ReviewerAgent
from graph.fix_graph import Fixer
from tools.code_search import SearchError
from tools.issue_scanner import IssueScanner, ScanError
from tools.repo_scanner import RepoScanner
from tools.sandbox import Sandbox, SandboxError
from utils.github_helper import GitHubError, GitHubHelper
from utils.llm import LLMError, LocalLLM

load_dotenv()

# Outside every project, so a saved fix never changes the user's own code
SAVED_FIXES = Path.home() / "PatchCrew_fixes"

# Everything that can go wrong with a clear message for the user
CREW_ERRORS = (ValueError, GitHubError, SearchError, ScanError, SandboxError, LLMError)

# Problems that a change in the code cannot solve
NOT_FIXABLE = {
    "secret": "Removing it from the code is not enough, because it stays in the Git history. Cancel the key and create a new one.",
    "env-file": "Removing the file is not enough, because it stays in the Git history. Replace the keys in it first.",
    "missing-package": "Check yourself which of these packages you need, and add them to the requirements.",
    "readme": "Only you know what the README should say.",
}


class PatchCrew:
    """Studies one repository at a time and fixes its problems"""

    def __init__(self, log: Callable[[str], None] = print):
        self.log = log  # receives a line of text for every step
        self.llm = LocalLLM()
        self.token = os.getenv("GITHUB_TOKEN")
        self.github = GitHubHelper(self.token)
        self.repo_path: Optional[str] = None
        self.fixer: Optional[Fixer] = None
        self.info: Dict = {}

    def check_setup(self) -> None:
        """Make sure Ollama and the GitHub token work. Raises an error that says what is wrong."""
        self.llm.check()
        if self.token:
            self.github.check_token()
        else:
            self.log("No GITHUB_TOKEN in .env: only public repositories, with a low hourly limit")

    def open(self, url: str) -> Dict:
        """Explain and check a repository, or find the cause of one GitHub issue"""
        self.close()
        owner, repo = self.github.parse_repo_url(url)
        issue_number = self.github.parse_issue_url(url)
        info = self.info = self.github.get_repo_info(owner, repo)
        issue = self.github.get_issue(owner, repo, issue_number) if issue_number else None
        reported = [] if issue else self.github.get_open_issues(owner, repo)

        self.log(f"Downloading {info['name']}")
        self.repo_path = self.github.clone_repo(info["clone_url"])
        self.log("Reading the files")
        scanner = RepoScanner(self.repo_path)
        facts = scanner.scan()

        if issue:
            issues = IssueScanner(scanner).find(facts)
            analysis = AnalyzerAgent(self.llm, self.log).analyze_issue(issue, self.repo_path)
            result = {"kind": "issue", "name": info["name"], "issue": issue, **analysis}
        else:
            reviewer = ReviewerAgent(self.llm, self.log)
            issues = reviewer.find_issues(scanner, facts)
            reviewer.explain_issues(scanner, issues)
            facts = ExplainerAgent(self.llm, self.log).explain(facts, issues, info["description"])
            result = {"kind": "repo", "name": info["name"], "facts": facts, "issues": issues,
                      "reported": reported}

        packages = next((list(i["new_files"].values())[0].split() for i in issues if i["rule"] == "no-requirements"), [])
        self.fixer = Fixer(self.llm, scanner, issues, Sandbox(scanner.files, packages), self.log)
        return result

    def fix(self, problem: Dict) -> Dict:
        """Fix one found problem or one GitHub issue. Nothing is changed in the repository itself."""
        if "number" in problem:
            Sandbox.check()  # a reported bug can only be proven by running a test
            analysis = AnalyzerAgent(self.llm, self.log).find_files(problem, self.repo_path)
            files = [f["file"] for f in analysis["relevant_files"]]
            if not files:
                raise ValueError("No Python file seems to belong to this issue")
            self.log(f"Most likely file: {files[0]}")
            return self.fixer.fix({**problem, "keywords": analysis["keywords"]}, files[0])
        if problem["rule"] in NOT_FIXABLE:
            raise ValueError(f"PatchCrew does not fix this one. {NOT_FIXABLE[problem['rule']]}")
        return self.fixer.fix(problem)

    def can_open_pull_request(self) -> bool:
        return bool(self.token and self.info.get("can_push"))

    def open_pull_request(self, problem: Dict, result: Dict) -> str:
        """Send an approved fix to GitHub as a pull request and return its address"""
        def safe(text: str) -> str:
            return text.replace("@", "@\u200b")  # do not notify people whose names are in the text

        number = problem.get("number")
        branch = f"patchcrew/{self._short_name(problem)}"
        lines = [f"Fixes #{number}" if number else f"Fixes this problem: {safe(problem['title'])}"]
        if problem.get("detail"):
            lines += ["", safe(problem["detail"])]
        lines += ["", "**Checked**", *(f"- {p}" for p in result["proof"])]
        if result["unproven"]:
            lines += ["", "**Not checked**", *(f"- {p}" for p in result["unproven"])]
        lines += ["", "Opened by PatchCrew. Please read the change before you merge it."]

        self.log("Opening the pull request")
        title = safe(f"Fix: {problem['title']}")[:120]
        return self.github.open_pull_request(self.info["name"], self.repo_path, branch, title, "\n".join(lines),
                                             self._fixed_files(result))

    def save_fix(self, problem: Dict, result: Dict) -> str:
        """Save the complete fixed files in the user's home folder and return that folder"""
        folder = SAVED_FIXES / self.info["name"].split("/")[1] / self._short_name(problem)
        for path, content in self._fixed_files(result).items():
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / path).write_bytes(content)
        return str(folder)

    def _fixed_files(self, result: Dict) -> Dict[str, bytes]:
        return {path: self.fixer.scanner.encode_exact(path, text) for path, text in result["files"].items()}

    @staticmethod
    def _short_name(problem: Dict) -> str:
        if "number" in problem:
            return f"issue-{problem['number']}"
        return re.sub(r"[^a-z0-9]+", "-", problem["title"].lower()).strip("-")[:50].strip("-")

    def close(self) -> None:
        """Delete the downloaded repository and its packages"""
        if self.fixer:
            self.fixer.sandbox.close()
            self.fixer = None
        if self.repo_path:
            self.github.delete_repo(self.repo_path)
            self.repo_path = None
