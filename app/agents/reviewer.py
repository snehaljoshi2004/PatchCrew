from collections import Counter
from typing import Dict, List

from tools.issue_scanner import IssueScanner, count_by_severity
from tools.repo_scanner import RepoScanner
from utils.llm import LLMError, LocalLLM

# The most serious problems get an explanation; the rest are only listed
MAX_EXPLAINED = 10
MAX_SHOWN = 25


class ReviewerAgent:
    """Finds the problems of a repository and explains them"""

    def __init__(self, llm: LocalLLM):
        self.llm = llm

    def find_issues(self, scanner: RepoScanner, facts: Dict) -> List[Dict]:
        print("\nLooking for problems...")
        issues = IssueScanner(scanner).find(facts)
        print(f"   Found: {count_by_severity(issues)}")
        return issues

    def explain_issues(self, scanner: RepoScanner, issues: List[Dict]) -> None:
        """Add an explanation to serious problems that only have a short tool message"""
        unclear = [i for i in issues if not i["detail"] and i["file"] and i["line"] and i["severity"] != "low"]
        for issue in unclear[:MAX_EXPLAINED]:
            print(f"   Explaining {issue['file']}:{issue['line']}...")
            lines = scanner.read(issue["file"]).splitlines()
            start = max(0, issue["line"] - 6)
            code = "\n".join(f"{n}: {text}" for n, text in enumerate(lines[start:issue["line"] + 5], start + 1))
            prompt = f"""A scanning tool reported a problem in Python code.

File: {issue['file']}
Line: {issue['line']}
Problem: {issue['title']}

What the tool's documentation says about this rule:
{issue['reference'][:2000] or 'nothing'}

Code around it:
{code[:3000]}

In at most two short sentences, say what can go wrong because of this and how to fix it.
The fix must follow the documentation. Talk only about this problem. Answer with the sentences only."""
            try:
                issue["detail"] = " ".join(self.llm.generate(prompt, task="read_code", temperature=0.1, max_tokens=150).split())
            except LLMError as e:
                issue["detail"] = f"(no explanation: {e})"


def format_issues(issues: List[Dict]) -> str:
    """Turn the problems into text for the terminal"""
    lines = ["", "=" * 60, f"Problems found: {count_by_severity(issues)}", "=" * 60]
    serious = [i for i in issues if i["severity"] != "low"]
    for number, issue in enumerate(serious[:MAX_SHOWN], 1):
        place = issue["file"] or "whole project"
        if issue["lines"]:
            place += f", line{'s' if len(issue['lines']) > 1 else ''} {', '.join(map(str, issue['lines'][:10]))}"
        lines.append(f"{number}. [{issue['severity'].upper()}] {issue['title']}")
        lines.append(f"      {place}")
        if issue["detail"]:
            lines.append(f"      {issue['detail']}")
    if len(serious) > MAX_SHOWN:
        lines.append(f"... and {len(serious) - MAX_SHOWN} more")

    small = Counter()
    for issue in issues:
        if issue["severity"] == "low":
            small[issue["rule"]] += len(issue["lines"]) or 1
    names = {"F401": "unused imports", "F403": "imports with *", "F541": "f-strings without a value",
             "F841": "unused variables", "B023": "loop variables used inside functions",
             "B108": "fixed temporary folders", "B310": "URLs opened without a check", "readme": "missing README"}
    if small:
        lines.append("\nSmall things: " + ", ".join(
            f"{count} {names[rule]}" for rule, count in small.most_common()))
    if not issues:
        lines.append("Nothing found by these checks. That does not prove the code has no bugs.")
    return "\n".join(lines)
