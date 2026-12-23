import os
import sys

from dotenv import load_dotenv

from agents.analyzer import AnalyzerAgent
from agents.explainer import ExplainerAgent, format_report
from agents.reviewer import ReviewerAgent, format_issues
from tools.code_search import SearchError
from tools.issue_scanner import ScanError
from tools.repo_scanner import RepoScanner
from utils.github_helper import GitHubError, GitHubHelper
from utils.llm import LLMError, LocalLLM

load_dotenv()


class PatchCrew:
    """Runs the agents on the repository or issue that the user gives"""

    def __init__(self):
        self.llm = LocalLLM()
        self.token = os.getenv("GITHUB_TOKEN")
        self.github = GitHubHelper(self.token)

    def check_setup(self) -> bool:
        """Check that everything the agents need is working"""
        print("\n=== Checking setup ===")
        if not self.llm.test_connection():
            print("Error: Ollama is not ready")
            return False
        print("Ollama is ready")

        if not self.token:
            print("Warning: no GITHUB_TOKEN in .env: only public repositories, with a low hourly limit")
            return True
        try:
            print(f"GitHub token works ({self.github.check_token()})")
        except GitHubError as e:
            print(f"Error: {e}")
            return False
        return True

    def process(self, url: str) -> None:
        """Explain a repository and its problems, or analyze one GitHub issue"""
        owner, repo = self.github.parse_repo_url(url)
        issue_number = self.github.parse_issue_url(url)
        info = self.github.get_repo_info(owner, repo)
        issue = self.github.get_issue(owner, repo, issue_number) if issue_number else None

        print(f"\nCloning {info['name']}...")
        repo_path = self.github.clone_repo(info["clone_url"])
        try:
            if issue:
                self._show_issue(issue, repo_path)
            else:
                self._show_repo(info, repo_path)
        finally:
            self.github.delete_repo(repo_path)

    def _show_repo(self, info: dict, repo_path: str) -> None:
        print("Reading the repository...")
        scanner = RepoScanner(repo_path)
        facts = scanner.scan()
        print(f"   {len(facts['files'])} files, {len(facts['python'])} of them Python")

        reviewer = ReviewerAgent(self.llm)
        issues = reviewer.find_issues(scanner, facts)
        reviewer.explain_issues(scanner, issues)
        facts = ExplainerAgent(self.llm).explain(facts, issues, info["description"])
        print(format_report(info["name"], facts))
        print(format_issues(issues))

    def _show_issue(self, issue: dict, repo_path: str) -> None:
        print(f"Issue #{issue['number']} ({issue['state']}): {issue['title']}")
        analysis = AnalyzerAgent(self.llm, self.github).analyze_issue(issue, repo_path)
        print("\nMost likely files:")
        for item in analysis["relevant_files"][:5]:
            print(f"   {item['file']}")
        print(f"\n{analysis['analysis']}")

    def run(self) -> None:
        """Ask for URLs until the user leaves"""
        print("\n=== PatchCrew ===")
        print("Paste a GitHub repository URL to get it explained and checked, or an issue URL to find its cause.")
        while True:
            try:
                url = input("\nGitHub URL (or 'exit'): ").strip()
                if url.lower() == "exit":
                    break
                if url:
                    self.process(url)
            except (ValueError, GitHubError, SearchError, ScanError, LLMError) as e:
                print(f"Error: {e}")
            except (KeyboardInterrupt, EOFError):
                break
        print("\nGoodbye!")


def main():
    if sys.version_info < (3, 10):
        sys.exit("PatchCrew needs Python 3.10 or newer")
    app = PatchCrew()
    if app.check_setup():
        app.run()


if __name__ == "__main__":
    main()
