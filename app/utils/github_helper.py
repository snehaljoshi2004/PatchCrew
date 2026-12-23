import os
import re
import shutil
import stat
import tempfile
from typing import Dict, List, Optional, Tuple

from git import GitCommandError, Repo
from github import Auth, Github, GithubException

MAX_REPO_MB = 500


class GitHubError(Exception):
    """Raised when GitHub refuses a request or a repository cannot be used"""


class GitHubHelper:
    """Handles GitHub API operations and repository cloning"""

    def __init__(self, token: Optional[str] = None):
        # Public repositories also work without a token, but with a much lower limit
        self.github = Github(auth=Auth.Token(token)) if token else Github()

    def check_token(self) -> str:
        """Ask GitHub who the token belongs to. Raises GitHubError if it is not accepted."""
        try:
            return self.github.get_user().login
        except GithubException as e:
            raise self._explain(e, "Token check failed") from e

    def parse_repo_url(self, url: str) -> Tuple[str, str]:
        """Get owner and repo from any GitHub link to a repository"""
        match = re.match(r"(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9-]+)/([\w.-]+)", url.strip())
        if not match:
            raise ValueError("This is not a GitHub repository URL. Example: https://github.com/owner/repo")
        return match[1], match[2].removesuffix(".git")

    def parse_issue_url(self, url: str) -> Optional[int]:
        """Get the issue number, or None if the URL is not an issue"""
        match = re.search(r"github\.com/[^/]+/[^/]+/issues/(\d+)", url)
        return int(match[1]) if match else None

    def get_repo_info(self, owner: str, repo: str) -> Dict:
        """Fetch basic facts, and make sure the repository exists and is not too large"""
        try:
            data = self.github.get_repo(f"{owner}/{repo}")
            info = {"name": data.full_name, "description": data.description or "", "clone_url": data.clone_url}
            size_mb = data.size / 1024
        except GithubException as e:
            raise self._explain(e, f"Could not open {owner}/{repo}") from e
        if size_mb > MAX_REPO_MB:
            raise GitHubError(f"{owner}/{repo} is too large ({size_mb:.0f} MB, the limit is {MAX_REPO_MB} MB)")
        return info

    def get_issue(self, owner: str, repo: str, issue_num: int) -> Dict:
        """Fetch issue details from GitHub"""
        try:
            issue = self.github.get_repo(f"{owner}/{repo}").get_issue(number=issue_num)
            return {
                "title": issue.title,
                "body": issue.body or "",
                "number": issue.number,
                "state": issue.state,
                "url": issue.html_url,
            }
        except GithubException as e:
            raise self._explain(e, f"Could not open issue #{issue_num}") from e

    def get_open_issues(self, owner: str, repo: str, limit: int = 10) -> List[Dict]:
        """Fetch the newest open issues, without pull requests"""
        found = []
        try:
            for issue in self.github.get_repo(f"{owner}/{repo}").get_issues(state="open").get_page(0):
                if not issue.pull_request:
                    found.append({"number": issue.number, "title": issue.title, "body": issue.body or "", "state": "open"})
        except GithubException as e:
            raise self._explain(e, "Could not read the open issues") from e
        return found[:limit]

    def clone_repo(self, clone_url: str) -> str:
        """Download the newest version of a repository into a temporary folder"""
        target_dir = tempfile.mkdtemp(prefix="patchcrew_")
        try:
            Repo.clone_from(clone_url, target_dir, depth=1).close()
        except GitCommandError as e:
            self.delete_repo(target_dir)
            raise GitHubError(f"Could not clone the repository: {e.stderr.strip()}") from e
        return target_dir

    def delete_repo(self, repo_path: str) -> None:
        """Delete a cloned repository"""
        def make_writable(remove, path, _):
            os.chmod(path, stat.S_IWRITE)  # Git marks its files read-only on Windows
            remove(path)

        shutil.rmtree(repo_path, onerror=make_writable)

    @staticmethod
    def _explain(error: GithubException, what: str) -> GitHubError:
        reasons = {
            401: "GitHub did not accept the token. Create a new one and put it in .env",
            403: "GitHub refused the request. The hourly limit may be used up, or the token has no access",
            404: "It does not exist, or it is private and the token has no access to it",
        }
        return GitHubError(f"{what}: {reasons.get(error.status, error)}")
