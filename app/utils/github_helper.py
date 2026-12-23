import base64
import os
import re
import shutil
import stat
import tempfile
from typing import Dict, List, Optional, Tuple

from git import GitCommandError, Repo
from github import Auth, Github, GithubException, InputGitTreeElement
from requests.exceptions import RequestException

from utils.llm import ONLINE

MAX_REPO_MB = 60 if ONLINE else 500
API_ERRORS = (GithubException, RequestException)


class GitHubError(Exception):
    """Raised when GitHub refuses a request or a repository cannot be used"""


class GitHubHelper:
    """Handles GitHub API operations and repository cloning"""

    def __init__(self, token: Optional[str] = None):
        # Public repositories also work without a token, but with a much lower limit
        # Few retries, because the default can wait for up to an hour when the limit is used up
        options = {"timeout": 20, "retry": 2}
        self.token = token
        self.github = Github(auth=Auth.Token(token), **options) if token else Github(**options)

    def check_token(self) -> str:
        """Ask GitHub who the token belongs to. Raises GitHubError if it is not accepted."""
        try:
            return self.github.get_user().login
        except API_ERRORS as e:
            raise self._explain(e, "Token check failed") from e

    def parse_repo_url(self, url: str) -> Tuple[str, str]:
        """Get owner and repo from any GitHub link to a repository"""
        match = re.match(r"(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9_.-]+)(?=[/?#]|$)", url.strip())
        if not match or match[2] in (".", "..", ".git"):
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
            info = {"name": data.full_name, "description": data.description or "", "clone_url": data.clone_url,
                    "private": data.private,
                    "can_push": bool(data.permissions and data.permissions.push and not data.archived)}
            size_mb = data.size / 1024
            if ONLINE and data.private:  # the server's token must not show its owner's private code to visitors
                raise GitHubError(f"Could not open {owner}/{repo}: It does not exist, or it is private")
        except API_ERRORS as e:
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
        except API_ERRORS as e:
            raise self._explain(e, f"Could not open issue #{issue_num}") from e

    def get_open_issues(self, owner: str, repo: str, limit: int = 10) -> List[Dict]:
        """Fetch the newest open issues, without pull requests"""
        found = []
        try:
            for issue in self.github.get_repo(f"{owner}/{repo}").get_issues(state="open").get_page(0):
                if not issue.pull_request:
                    found.append({"number": issue.number, "title": issue.title, "body": issue.body or "", "state": "open"})
        except API_ERRORS as e:
            raise self._explain(e, "Could not read the open issues") from e
        return found[:limit]

    def open_pull_request(self, name: str, repo_path: str, branch: str, title: str, body: str, files: Dict[str, bytes]) -> str:
        """Put the files on a new branch and open a pull request. The default branch is never changed."""
        with Repo(repo_path) as clone:
            start = clone.head.commit.hexsha
            modes = {line.split("\t", 1)[1]: line.split()[0] for line in clone.git.ls_files("-s", "-z").split("\0") if line}
        created = None
        try:
            repo = self.github.get_repo(name)
            parent = repo.get_git_commit(start)
            tree = []
            for path, content in files.items():
                blob = repo.create_git_blob(base64.b64encode(content).decode(), "base64")
                tree.append(InputGitTreeElement(path, "100755" if modes.get(path) == "100755" else "100644", "blob", sha=blob.sha))
            commit = repo.create_git_commit(title, repo.create_git_tree(tree, base_tree=parent.tree), [parent])
            try:
                created = repo.create_git_ref(f"refs/heads/{branch}", commit.sha)
            except GithubException as e:
                if e.status == 422:
                    raise GitHubError(f"The branch {branch} already exists, probably from an earlier pull request. "
                                      "Merge or close that one and delete its branch first.") from e
                raise
            return repo.create_pull(repo.default_branch, branch, title=title, body=body).html_url
        except API_ERRORS as e:
            if created:
                created.delete()  # do not leave a branch without a pull request
            if getattr(e, "status", None) in (403, 404):
                raise GitHubError(f"The token may not change {name}. On GitHub, edit the token: give it access to this repository "
                                  "and set Contents and Pull requests to Read and write.") from e
            raise self._explain(e, "Could not open the pull request") from e

    def clone_repo(self, clone_url: str, private: bool = False) -> str:
        """Download the newest version of a repository into a temporary folder"""
        target_dir = tempfile.mkdtemp(prefix="patchcrew_")
        # Fail instead of waiting for a password or for a download that got stuck
        env = {"GIT_TERMINAL_PROMPT": "0", "GIT_HTTP_LOW_SPEED_LIMIT": "1000", "GIT_HTTP_LOW_SPEED_TIME": "60"}
        if private and self.token:
            # Given to this one command only, so the token is never saved in the clone
            login = base64.b64encode(f"x-access-token:{self.token}".encode()).decode()
            env |= {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                    "GIT_CONFIG_VALUE_0": f"Authorization: Basic {login}"}
        try:
            Repo.clone_from(clone_url, target_dir, depth=1, env=env).close()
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
    def _explain(error: Exception, what: str) -> GitHubError:
        if isinstance(error, RequestException):
            return GitHubError(f"{what}: GitHub cannot be reached. Check your internet connection.")
        reasons = {
            401: "GitHub did not accept the token. Create a new one and put it in .env",
            403: "GitHub refused the request. The hourly limit may be used up, or the token has no access",
            404: "It does not exist, or it is private and the token has no access to it",
        }
        return GitHubError(f"{what}: {reasons.get(error.status, error)}")
