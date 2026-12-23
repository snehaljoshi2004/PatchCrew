import re
from collections import Counter
from typing import Callable, Dict, List

from tools.issue_scanner import IssueScanner, count_by_severity
from tools.repo_scanner import RepoScanner
from utils.llm import LLMError, ModelRouter

# The most serious problems get an explanation; the rest are only listed
MAX_EXPLAINED = 10
MAX_SHOWN = 25


class ReviewerAgent:
    """Finds the problems of a repository and explains them"""

    def __init__(self, llm: ModelRouter, log: Callable[[str], None] = print):
        self.llm = llm
        self.log = log

    def find_issues(self, scanner: RepoScanner, facts: Dict) -> List[Dict]:
        self.log("Looking for problems")
        issues = IssueScanner(scanner).find(facts)
        self.log(f"Found: {count_by_severity(issues)}")
        return issues

    def explain_issues(self, scanner: RepoScanner, issues: List[Dict]) -> None:
        """Add an explanation to serious problems that only have a short tool message"""
        unclear = [i for i in issues if not i["detail"] and i["file"] and i["line"] and i["severity"] != "low"]
        if self.llm.saves_requests:
            return self._explain_together(scanner, unclear[:MAX_EXPLAINED])
        for issue in unclear[:MAX_EXPLAINED]:
            self.log(f"Explaining {issue['file']}:{issue['line']}")
            lines = scanner.read(issue["file"]).split("\n")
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

    def _explain_together(self, scanner: RepoScanner, issues: List[Dict]) -> None:
        """Explain all problems with one request"""
        if not issues:
            return
        self.log("Explaining the problems")
        parts = []
        for number, issue in enumerate(issues, 1):
            lines = scanner.read(issue["file"]).split("\n")
            code = "\n".join(lines[max(0, issue["line"] - 4):issue["line"] + 3])
            parts.append(f"PROBLEM {number}: {issue['title']}\nRule: {issue['reference'][:500]}\nCode in {issue['file']}, line {issue['line']}:\n{code[:600]}")
        prompt = f"""A scanning tool reported these problems in Python code.

{chr(10).join(parts)}

For each problem, say in at most two short sentences what can go wrong because of it and how to fix it.
Answer with one line for each problem, written as
number: sentences"""
        try:
            answer = self.llm.generate(prompt, task="read_code", temperature=0.1, max_tokens=90 * len(issues) + 100)
        except LLMError:
            return  # the title of the problem has to do
        for line in answer.splitlines():
            found = re.match(r"\W*(?:PROBLEM )?(\d+)\W*[:.]\W*(\S.*)", line)
            if found and 0 < int(found[1]) <= len(issues):
                issues[int(found[1]) - 1]["detail"] = found[2].strip()


# Problems that are only counted, not shown one by one
SMALL_PROBLEMS = {
    "F401": "unused imports", "F403": "imports with *", "F541": "f-strings without a value",
    "F841": "unused variables", "B023": "loop variables used inside functions",
    "B108": "fixed temporary folders", "B310": "URLs opened without a check", "readme": "missing README",
}


def count_small(issues: List[Dict]) -> Counter:
    small = Counter()
    for issue in issues:
        if issue["severity"] == "low":
            small[issue["rule"]] += len(issue["lines"]) or 1
    return small


def serious_issues(issues: List[Dict]) -> List[Dict]:
    """The problems that are shown with a number"""
    return [i for i in issues if i["severity"] != "low"]


def format_issues(issues: List[Dict]) -> str:
    """Turn the problems into text for the terminal"""
    lines = ["", "=" * 60, f"Problems found: {count_by_severity(issues)}", "=" * 60]
    serious = serious_issues(issues)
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

    small = count_small(issues)
    if small:
        lines.append("\nSmall things: " + ", ".join(
            f"{count} {SMALL_PROBLEMS[rule]}" for rule, count in small.most_common()))
    if not issues:
        lines.append("Nothing found by these checks. That does not prove the code has no bugs.")
    return "\n".join(lines)
