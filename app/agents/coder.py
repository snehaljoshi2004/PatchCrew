from utils.llm import LocalLLM
from typing import Dict, List
import os
import re


class CoderAgent:
    """Writes and modifies code based on analysis"""

    def __init__(self, llm: LocalLLM):
        self.llm = llm

    def generate_fix(self, issue: Dict, analysis: Dict, file_content: str, file_path: str) -> Dict:
        """Generate code fix for the issue"""
        print(f"\n💻 Generating fix for {file_path}...")

        prompt = f"""You are a Python developer fixing a GitHub issue.

Issue Title: {issue['title']}
Issue Description: {issue['body'][:1000]}

Analysis: {analysis.get('analysis', 'No analysis available')[:500]}

Current file: {file_path}
Current code:
```python
{file_content[:2000]}
```

Generate the fixed version of this file. Only output the complete updated code with no explanations.
Make minimal changes to fix the issue."""

        response = self.llm.generate(prompt, temperature=0.2)

        if not response or len(response.strip()) == 0:
            print("⚠️ LLM returned empty response, using original code")
            fixed_code = file_content
        else:
            fixed_code = self._extract_code(response, file_content)

        return {
            "file_path": file_path,
            "original_content": file_content,
            "fixed_content": fixed_code,
            "changed": fixed_code != file_content,
        }

    def _extract_code(self, response: str, original: str) -> str:
        """Extract code from LLM response"""

        # Try to extract code blocks with python specifier
        pattern1 = r"```python\s*\n(.*?)```"
        matches = re.findall(pattern1, response, re.DOTALL)
        if matches:
            return matches[0].strip()

        # Try without language specifier
        pattern2 = r"```\s*\n(.*?)```"
        matches2 = re.findall(pattern2, response, re.DOTALL)
        if matches2:
            return matches2[0].strip()

        # Check if response looks like code
        if "def " in response or "class " in response or "import " in response:
            # Clean up the response - remove any explanatory text
            lines = response.split("\n")
            code_lines = []
            in_code = False

            for line in lines:
                if (
                    line.strip().startswith("def ")
                    or line.strip().startswith("class ")
                    or line.strip().startswith("import ")
                ):
                    in_code = True
                if in_code:
                    code_lines.append(line)

            if code_lines:
                return "\n".join(code_lines).strip()

        return original

    def write_tests(self, file_path: str, changes: Dict, repo_path: str) -> str:
        """Generate tests for the changes"""
        print(f"\n🧪 Generating tests for {file_path}...")

        function_names = self._extract_function_names(changes["fixed_content"])

        prompt = f"""Write pytest tests for the following code changes.

File: {file_path}

Functions to test: {', '.join(function_names) if function_names else 'main functionality'}

Fixed code:
{changes['fixed_content'][:800]}

Write complete pytest test code with imports and test functions.
Only output the test code with no explanations."""

        response = self.llm.generate(prompt, temperature=0.3)
        test_code = self._extract_code(response, "# Test generation failed")

        # Fix: was calling _create_test_file (non-existent); use public create_test_file
        test_path = self.create_test_file(file_path, test_code, repo_path)
        return test_path

    def _extract_function_names(self, code: str) -> List[str]:
        """Extract function names from code"""
        # Fix: was missing closing \( in regex
        pattern = r"def\s+(\w+)\s*\("
        matches = re.findall(pattern, code)
        return matches[:5]

    def create_test_file(self, original_path: str, test_code: str, repo_path: str) -> str:
        """Create a test file"""
        base_name = os.path.basename(original_path)
        name_without_ext = os.path.splitext(base_name)[0]
        # Fix: added underscore separator to follow pytest naming convention
        test_name = f"test_{name_without_ext}.py"

        tests_dir = os.path.join(repo_path, "tests")
        if not os.path.exists(tests_dir):
            os.makedirs(tests_dir, exist_ok=True)

        test_path = os.path.join(tests_dir, test_name)

        with open(test_path, "w", encoding="utf-8") as f:
            f.write(test_code)

        print(f"✅ Test file created: {test_path}")
        return test_path

    def create_patch(self, changes: Dict) -> str:
        """Create a git patch from changes"""
        diff = []
        diff.append(f"--- a/{changes['file_path']}")
        diff.append(f"+++ b/{changes['file_path']}")

        original_lines = changes["original_content"].split("\n")
        fixed_lines = changes["fixed_content"].split("\n")

        diff.append(f"@@ -1,{len(original_lines)} +1,{len(fixed_lines)} @@")

        for i, line in enumerate(fixed_lines):
            if i < len(original_lines) and line != original_lines[i]:
                diff.append(f"-{original_lines[i]}")
                diff.append(f"+{line}")
            elif i < len(original_lines):
                diff.append(f" {original_lines[i]}")
            else:
                diff.append(f"+{line}")

        return "\n".join(diff)