from utils.llm import LocalLLM
from utils.github_helper import GitHubHelper
from tools.code_search import CodeSearch
from typing import Dict, List

class AnalyzerAgent:
    """Analyzes GitHub issues and finds relevant code files"""
    
    def __init__(self, llm: LocalLLM, github: GitHubHelper):
        self.llm = llm
        self.github = github
        
    def analyze_issue(self, issue: Dict, repo_path: str) -> Dict:
        """Analyze issue and find relevant code"""
        print("\n🔍 Analyzing issue...")
        
        # Create search tool
        searcher = CodeSearch(repo_path)
        
        # Extract keywords from issue
        keywords = self._extract_keywords(issue["title"], issue["body"])
        print(f"   Extracted keywords: {keywords[:5]}...")
        
        # Search for relevant files
        relevant_files = []
        for keyword in keywords[:5]:  # Limit to first 5 keywords
            results = searcher.search_keyword(keyword)
            for result in results:
                if result["file"] not in [f["file"] for f in relevant_files]:
                    relevant_files.append(result)
        
        print(f"   Found {len(relevant_files)} potential matches")
        
        # Analyze code structure
        code_structure = self._analyze_structure(relevant_files, searcher)
        
        return {
            "relevant_files": relevant_files,
            "code_structure": code_structure,
            "keywords": keywords,
            "analysis": self._generate_analysis(issue, relevant_files, code_structure)
        }
    
    def _extract_keywords(self, title: str, body: str) -> List[str]:
        """Extract important keywords from issue"""
        text = f"{title} {body}"
        # Simple keyword extraction (can be improved with LLM)
        words = text.split()
        # Filter common words and keep important ones
        stop_words = {"the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for", "is", "was", "are"}
        keywords = [w.strip(".,!?()[]{}") for w in words if w.lower() not in stop_words and len(w) > 3]
        return list(dict.fromkeys(keywords))[:10]  # Unique, top 10
    
    def _analyze_structure(self, relevant_files: List[Dict], searcher: CodeSearch) -> Dict:
        """Analyze code structure from found files"""
        structure = {}
        for result in relevant_files[:5]:  # Analyze top 5 files
            file_path = result["file"]
            content = searcher.get_file_content(file_path)
            structure[file_path] = {
                "size": len(content),
                "line_count": len(content.split('\n')),
                "has_class": "class " in content,
                "has_function": "def " in content
            }
        return structure
    
    def _generate_analysis(self, issue: Dict, files: List[Dict], structure: Dict) -> str:
        """Generate analysis using LLM"""
        prompt = f"""
        Analyze this GitHub issue and provide a summary of what needs to be fixed.
        
        Issue Title: {issue['title']}
        Issue Body: {issue['body'][:500]}...
        
        Relevant files found:
        {[f['file'] for f in files[:5]]}
        
        Please provide:
        1. What is the main problem?
        2. Which files are likely to contain the issue?
        3. What type of fix is needed?
        """
        
        response = self.llm.generate(prompt, temperature=0.3)
        return response