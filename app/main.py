import os
from dotenv import load_dotenv
from graph.state import create_initial_state, AgentStep
from utils.llm import LocalLLM
from utils.github_helper import GitHubHelper
from agents.analyzer import AnalyzerAgent
from agents.coder import CoderAgent
from agents.tester import TesterAgent
from agents.github_agent import GitHubAgent
from tools.code_search import CodeSearch

load_dotenv()

class SoftwareEngineeringAgent:
    """Main orchestrator for the software engineering agent"""
    
    def __init__(self):
        print("Initializing Software Engineering Agent...")
        self.llm = LocalLLM()
        
        # Initialize GitHub helper
        token = os.getenv("GITHUB_TOKEN")
        if not token:
            print("❌ GITHUB_TOKEN not found in .env file")
            print("   Please add your token to .env file")
            self.github = None
            self.github_agent = None
        else:
            self.github = GitHubHelper(token)
            self.github_agent = GitHubAgent(token)
        
        self.state = create_initial_state()
        self.repo_path = None
        
    def check_setup(self) -> bool:
        """Check if everything is configured correctly"""
        print("\n=== Checking Setup ===")
        
        # Check Ollama
        print("Testing Ollama connection...")
        if not self.llm.test_connection():
            print("❌ Ollama is not running or model not available")
            return False
        print("✅ Ollama is running")
        
        # Check GitHub token
        if not self.github:
            print("❌ GitHub token not configured")
            return False
        print("✅ GitHub token configured")
        
        return True
    
    def process_issue(self, issue_url: str):
        """Process a GitHub issue"""
        print(f"\n📝 Processing issue: {issue_url}")
        
        try:
            # Parse URL
            print("📌 Parsing issue URL...")
            owner, repo, issue_num = self.github.parse_issue_url(issue_url)
            print(f"   Owner: {owner}, Repo: {repo}, Issue: #{issue_num}")
            
            # Fetch issue
            print("📥 Fetching issue details...")
            issue = self.github.get_issue(owner, repo, issue_num)
            print(f"   Title: {issue['title']}")
            print(f"   State: {issue['state']}")
            
            # Clone repository
            print("📦 Cloning repository...")
            repo_url = self.github.get_repo_url(owner, repo)
            self.repo_path = self.github.clone_repo(repo_url)
            print(f"   Cloned to: {self.repo_path}")
            
            # Analyze issue
            analyzer = AnalyzerAgent(self.llm, self.github)
            analysis = analyzer.analyze_issue(issue, self.repo_path)
            
            # Update state
            self.state["issue_title"] = issue["title"]
            self.state["issue_description"] = issue["body"]
            self.state["repo_path"] = self.repo_path
            self.state["analysis"] = analysis["analysis"]
            self.state["relevant_files"] = [f["file"] for f in analysis["relevant_files"]]
            
            # Ask if user wants to proceed with code changes
            print("\n" + "="*50)
            print("📊 Analysis Complete!")
            print(f"   Files to check: {len(analysis['relevant_files'])}")
            if analysis['relevant_files']:
                print(f"   Top file: {analysis['relevant_files'][0]['file']}")
            print("="*50)
            
            proceed = input("\n🔧 Generate code fix? (y/n): ").strip().lower()
            if proceed != 'y':
                print("Skipping code generation.")
                return
            
            # Generate code fixes
            coder = CoderAgent(self.llm)
            changes = []
            
            # Get top relevant file
            if analysis['relevant_files']:
                top_file = analysis['relevant_files'][0]['file']
                searcher = CodeSearch(self.repo_path)
                file_content = searcher.get_file_content(top_file)
                
                if file_content:
                    fix = coder.generate_fix(issue, analysis, file_content, top_file)
                    changes.append(fix)
                    
                    # Show the changes
                    print("\n" + "="*50)
                    print("💡 Proposed Changes:")
                    print("="*50)
                    print(f"File: {fix['file_path']}")
                    print("\nDiff:")
                    print(coder.create_patch(fix))
                    
                    # Ask for approval
                    approve = input("\n✅ Approve these changes? (y/n): ").strip().lower()
                    if approve != 'y':
                        print("Changes rejected.")
                        return
                    
                    # Write the change to file
                    full_path = os.path.join(self.repo_path, fix['file_path'])
                    with open(full_path, 'w', encoding='utf-8') as f:
                        f.write(fix['fixed_content'])
                    print(f"✅ Changes written to {fix['file_path']}")
                    
                    # Generate tests
                    tester = TesterAgent(self.repo_path)
                    test_path = coder.write_tests(fix['file_path'], fix, self.repo_path)
                    
                    # Validate changes
                    validation = tester.validate_change(fix, test_path)
                    if validation['valid']:
                        print("✅ Validation passed!")
                    else:
                        print("❌ Validation failed:")
                        for error in validation['errors']:
                            print(f"   - {error}")
                        return
                    
                    # Ask about PR creation
                    create_pr = input("\n📬 Create Pull Request? (y/n): ").strip().lower()
                    if create_pr == 'y':
                        branch_name = f"fix/issue-{issue_num}"
                        print(f"Creating branch: {branch_name}")
                        
                        repo_full_name = f"{owner}/{repo}"
                        self.github_agent.create_branch(repo_full_name, branch_name)
                        
                        pr_body = f"""Fixes #{issue_num}

## Changes Made
- Modified `{fix['file_path']}`
- Added tests for validation

## Issue Description
{issue['title']}

## AI Analysis
{analysis['analysis'][:500]}

## Testing
- ✅ Syntax validation passed
- ✅ Tests passed

---
*This PR was automatically generated by the PatchCrew*
"""
                        
                        pr = self.github_agent.create_pr(
                            repo_full_name,
                            f"Fix: {issue['title']}",
                            pr_body,
                            branch_name
                        )
                        
                        if pr.get('url'):
                            print(f"✅ PR Created: {pr['url']}")
                            
                            # Add comment to issue
                            self.github_agent.add_comment(
                                repo_full_name,
                                issue_num,
                                f"🔧 PR created to fix this issue: {pr['url']}"
                            )
                        else:
                            print(f"❌ PR creation failed: {pr.get('error', 'Unknown error')}")
                else:
                    print("❌ Could not read file content")
            else:
                print("❌ No relevant files found to modify")
                
        except Exception as e:
            print(f"\n❌ Error: {e}")
            self.state["errors"].append(str(e))
            self.state["current_step"] = AgentStep.ERROR
            import traceback
            traceback.print_exc()
    
    def cleanup(self):
        """Clean up cloned repositories"""
        if self.repo_path and os.path.exists(self.repo_path):
            print(f"\n🧹 Cleaning up: {self.repo_path}")
            self.github.delete_repo(self.repo_path)
    
    def run(self):
        """Main execution loop"""
        print("\n=== PatchCrew  ===")
        print("I can now write code, create tests, and open PRs!")
        print("Type 'exit' to quit\n")
        
        while True:
            issue_url = input("Enter GitHub issue URL (or 'exit'): ").strip()
            
            if issue_url.lower() == 'exit':
                break
            
            if not issue_url:
                print("Please enter a valid URL")
                continue
            
            self.process_issue(issue_url)
        
        self.cleanup()
        print("\nGoodbye!")

def main():
    """Entry point"""
    agent = SoftwareEngineeringAgent()
    
    if not agent.check_setup():
        print("\nSetup check failed. Please fix issues and restart.")
        return
    
    agent.run()

if __name__ == "__main__":
    main()