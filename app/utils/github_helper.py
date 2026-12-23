from github import Github, Auth, GithubException
from git import Repo
import os
import re
from typing import Optional, Dict, Tuple
import tempfile
import shutil

class GitHubHelper:
    """Handles GitHub API operations and repository cloning"""
    
    def __init__(self, token: str):
        self.auth = Auth.Token(token)
        self.github = Github(auth=self.auth)
        
    def parse_issue_url(self, url: str) -> Tuple[str, str, int]:
        """Parse GitHub issue URL to get owner, repo, and issue number"""
        # Pattern: https://github.com/owner/repo/issues/123
        pattern = r"github\.com/([^/]+)/([^/]+)/issues/(\d+)"
        match = re.search(pattern, url)
        if not match:
            raise ValueError(f"Invalid GitHub issue URL: {url}")
        owner, repo, issue_num = match.groups()
        return owner, repo, int(issue_num)
    
    def get_issue(self, owner: str, repo: str, issue_num: int) -> Dict:
        """Fetch issue details from GitHub"""
        try:
            repo_obj = self.github.get_repo(f"{owner}/{repo}")
            issue = repo_obj.get_issue(number=issue_num)
            return {
                "title": issue.title,
                "body": issue.body or "",
                "number": issue.number,
                "state": issue.state,
                "labels": [label.name for label in issue.labels],
                "url": issue.html_url,
                "created_at": issue.created_at,
                "comments": issue.comments
            }
        except GithubException as e:
            raise Exception(f"Failed to fetch issue: {e}")
    
    def clone_repo(self, repo_url: str, target_dir: Optional[str] = None) -> str:
        """Clone a GitHub repository locally"""
        if target_dir is None:
            target_dir = tempfile.mkdtemp()
        
        try:
            repo = Repo.clone_from(repo_url, target_dir)
            return target_dir
        except Exception as e:
            raise Exception(f"Failed to clone repository: {e}")
    
    def delete_repo(self, repo_path: str):
        """Delete cloned repository to clean up"""
        try:
            shutil.rmtree(repo_path)
        except:
            pass
    
    def get_repo_url(self, owner: str, repo: str) -> str:
        """Get clone URL for repository"""
        return f"https://github.com/{owner}/{repo}.git"