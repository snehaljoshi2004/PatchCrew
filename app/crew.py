import os
from typing import Callable, Dict

from dotenv import load_dotenv

from agents.analyzer import AnalyzerAgent
from agents.explainer import ExplainerAgent
from agents.reviewer import ReviewerAgent
from tools.code_search import SearchError
from tools.issue_scanner import ScanError
from tools.repo_scanner import RepoScanner
from utils.github_helper import GitHubError, GitHubHelper
from utils.llm import LLMError, LocalLLM

load_dotenv()

# Everything that can go wrong with a clear message for the user
CREW_ERRORS = (ValueError, GitHubError, SearchError, ScanError, LLMError)


class PatchCrew:
    """Runs the agents on a repository or issue. Used by the web page and the terminal."""

    def __init__(self, log: Callable[[str], None] = print):
        self.log = log  # receives a line of text for every step
        self.llm = LocalLLM()
        self.token = os.getenv("GITHUB_TOKEN")
        self.github = GitHubHelper(self.token)

    def check_setup(self) -> None:
        """Make sure Ollama and the GitHub token work. Raises an error that says what is wrong."""
        self.llm.check()
        if self.token:
            self.github.check_token()
        else:
            self.log("No GITHUB_TOKEN in .env: only public repositories, with a low hourly limit")

    def process(self, url: str) -> Dict:
        """Explain and check a repository, or find the cause of one GitHub issue"""
        owner, repo = self.github.parse_repo_url(url)
        issue_number = self.github.parse_issue_url(url)
        info = self.github.get_repo_info(owner, repo)
        issue = self.github.get_issue(owner, repo, issue_number) if issue_number else None

        self.log(f"Downloading {info['name']}")
        repo_path = self.github.clone_repo(info["clone_url"])
        try:
            if issue:
                analysis = AnalyzerAgent(self.llm, self.log).analyze_issue(issue, repo_path)
                return {"kind": "issue", "name": info["name"], "issue": issue, **analysis}
            return {"kind": "repo", "name": info["name"], **self._study(info, repo_path)}
        finally:
            self.github.delete_repo(repo_path)

    def _study(self, info: Dict, repo_path: str) -> Dict:
        self.log("Reading the files")
        scanner = RepoScanner(repo_path)
        facts = scanner.scan()

        reviewer = ReviewerAgent(self.llm, self.log)
        issues = reviewer.find_issues(scanner, facts)
        reviewer.explain_issues(scanner, issues)
        facts = ExplainerAgent(self.llm, self.log).explain(facts, issues, info["description"])
        return {"facts": facts, "issues": issues}
