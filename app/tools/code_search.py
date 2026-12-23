import subprocess
import os
from typing import List, Dict, Optional
from pathlib import Path

class CodeSearch:
    """Fast code search using ripgrep"""
    
    def __init__(self, repo_path: str, rg_path: str = "./rg.exe"):
        self.repo_path = repo_path
        self.rg_path = rg_path
        
    def search_pattern(self, pattern: str, file_types: List[str] = None) -> List[Dict]:
        """Search for pattern in codebase"""
        cmd = [self.rg_path, pattern, self.repo_path]
        
        if file_types:
            for ft in file_types:
                cmd.extend(["-t", ft])
        
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            return self._parse_results(result.stdout)
        except subprocess.TimeoutExpired:
            return []
        except Exception as e:
            print(f"Search error: {e}")
            return []
    
    def search_keyword(self, keyword: str) -> List[Dict]:
        """Search for specific keyword in code"""
        return self.search_pattern(keyword)
    
    def search_function(self, func_name: str) -> List[Dict]:
        """Search for function definitions"""
        pattern = f"def {func_name}\\("
        return self.search_pattern(pattern, ["py"])
    
    def search_import(self, module_name: str) -> List[Dict]:
        """Search for imports"""
        pattern = f"import {module_name}|from {module_name} import"
        return self.search_pattern(pattern, ["py"])
    
    def find_files(self, pattern: str) -> List[str]:
        """Find files matching pattern using ripgrep's --files flag"""
        cmd = [self.rg_path, "--files", self.repo_path, "--glob", pattern]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            return result.stdout.strip().split('\n') if result.stdout else []
        except:
            return []
    
    def _parse_results(self, output: str) -> List[Dict]:
        """Parse ripgrep output into structured format"""
        results = []
        for line in output.strip().split('\n'):
            if ':' in line:
                parts = line.split(':', 2)
                if len(parts) >= 3:
                    results.append({
                        "file": parts[0],
                        "line_number": parts[1],
                        "content": parts[2]
                    })
        return results
    
    def get_file_content(self, file_path: str) -> str:
        """Read file content from repo"""
        full_path = os.path.join(self.repo_path, file_path)
        try:
            with open(full_path, 'r', encoding='utf-8', errors='ignore') as f:
                return f.read()
        except:
            return ""