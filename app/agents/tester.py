from utils.llm import LocalLLM
from typing import Dict, List
import os
import subprocess
import re


class TesterAgent:
    """Tests code and validates fixes"""

    def __init__(self, llm: LocalLLM):
        self.llm = llm

    def generate_tests(self, file_path: str, changes: Dict, repo_path: str) -> str:
        """Generate and run tests for the changes"""
        print(f"\n🧪 Generating tests for {file_path}...")

        function_names = self._extract_function_names(changes["fixed_content"])

        prompt = f"""
Write pytest tests for the following code changes.

File: {file_path}

Functions to test: {', '.join(function_names) if function_names else 'main functionality'}

Original code:
{changes['original_content'][:800]}

Fixed code:
{changes['fixed_content'][:800]}

Write complete pytest test code with imports and test functions.
Only output the test code.
"""
        response = self.llm.generate(prompt, temperature=0.3)
        test_code = self._extract_code(response, "# Test generation failed")

        test_path = self._create_test_file(file_path, test_code, repo_path)
        return test_path

    def _extract_function_names(self, code: str) -> List[str]:
        """Extract function names from code"""
        pattern = r"def\s+(\w+)\s*\("
        matches = re.findall(pattern, code)
        return matches[:5]

    def _extract_code(self, response: str, original: str) -> str:
        """Extract code from LLM response"""
        pattern1 = r"```python\s*\n(.*?)```"
        matches = re.findall(pattern1, response, re.DOTALL)
        if matches:
            return matches[0].strip()

        pattern2 = r"```\s*\n(.*?)```"
        matches2 = re.findall(pattern2, response, re.DOTALL)
        if matches2:
            return matches2[0].strip()

        if "def " in response or "class " in response or "import " in response:
            return response.strip()

        return original

    def _create_test_file(self, original_path: str, test_code: str, repo_path: str) -> str:
        """Create a test file"""
        base_name = os.path.basename(original_path)
        name_without_ext = os.path.splitext(base_name)[0]
        test_name = f"test_{name_without_ext}.py"

        tests_dir = os.path.join(repo_path, "tests")
        if not os.path.exists(tests_dir):
            os.makedirs(tests_dir, exist_ok=True)

        test_path = os.path.join(tests_dir, test_name)

        with open(test_path, "w", encoding="utf-8") as f:
            f.write(test_code)

        print(f"✅ Test file created: {test_path}")
        return test_path

    def run_tests(self, test_path: str) -> Dict:
        """Run pytest on the test file"""
        print(f"\n🏃 Running tests: {test_path}")

        try:
            result = subprocess.run(
                ["pytest", test_path, "-v", "--tb=short"],
                capture_output=True,
                text=True,
                timeout=30,
            )

            return {
                "success": result.returncode == 0,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "returncode": result.returncode,
            }
        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "stdout": "",
                "stderr": "Tests timed out after 30 seconds",
                "returncode": -1,
            }
        except FileNotFoundError:
            return {
                "success": False,
                "stdout": "",
                "stderr": "pytest not found. Please install pytest: pip install pytest",
                "returncode": -1,
            }

    def validate_fix(self, changes: Dict, test_results: Dict) -> Dict:
        """Validate if the fix works based on test results"""
        print(f"\n🔍 Validating fix for {changes['file_path']}...")

        if test_results["success"]:
            return {
                "valid": True,
                "message": "All tests passed! The fix is working.",
                "details": test_results["stdout"],
            }
        else:
            return {
                "valid": False,
                "message": "Tests failed. The fix needs more work.",
                "details": test_results["stderr"],
            }

    def analyze_failure(self, test_results: Dict, changes: Dict) -> str:
        """Analyze test failures and suggest fixes"""
        print(f"\n📊 Analyzing test failures...")

        prompt = f"""
The following tests failed after applying code changes.

Test Output:
{test_results['stderr'][:1500]}

Code Changes Made:
Original: {changes['original_content'][:500]}
Fixed: {changes['fixed_content'][:500]}

Analyze why the tests failed and suggest specific fixes.
Focus on the most critical issues first.
"""
        response = self.llm.generate(prompt, temperature=0.4)
        return response