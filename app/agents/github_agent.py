from github import Github, Auth, GithubException
from typing import Dict
import os

class GitHubAgent:
    """Handles PR creation and GitHub interactions"""
    
    def __init__(self, token: str):
        self.auth = Auth.Token(token)
        self.github = Github(auth=self.auth)
        
    def create_branch(self, repo_name: str, branch_name: str, base_branch: str = "main") -> bool:
        """Create a new branch for the changes"""
        try:
            repo = self.github.get_repo(repo_name)
            
            # Get the base branch reference
            base_ref = repo.get_git_ref(f"heads/{base_branch}")
            
            # Create new branch
            repo.create_git_ref(
                ref=f"refs/heads/{branch_name}",
                sha=base_ref.object.sha
            )
            return True
        except GithubException as e:
            print(f"Branch creation error: {e}")
            return False
    
    def create_pr(
        self,
        repo_name: str,
        title: str,
        body: str,
        head_branch: str,
        base_branch: str = "main"
    ) -> Dict:
        """Create a pull request"""
        try:
            repo = self.github.get_repo(repo_name)
            
            pr = repo.create_pull(
                title=title,
                body=body,
                head=head_branch,
                base=base_branch
            )
            
            return {
                "url": pr.html_url,
                "number": pr.number,
                "state": pr.state
            }
        except GithubException as e:
            return {"error": str(e), "url": None}
    
    def add_comment(self, repo_name: str, issue_number: int, comment: str) -> bool:
        """Add a comment to an issue"""
        try:
            repo = self.github.get_repo(repo_name)
            issue = repo.get_issue(number=issue_number)
            issue.create_comment(comment)
            return True
        except GithubException as e:
            print(f"Comment error: {e}")
            return False
    
    def get_authenticated_user(self) -> str:
        """Get the authenticated user's login"""
        user = self.github.get_user()
        return user.login