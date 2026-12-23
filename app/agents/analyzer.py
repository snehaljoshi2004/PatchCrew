import re
from typing import Callable, Dict, List

from tools.code_search import CodeSearch
from tools.repo_scanner import is_test_file
from utils.llm import ModelRouter

# Names from code say much more about where a bug is than ordinary words do
CODE_NAME_WEIGHT = 5
WORD_WEIGHT = 1
# The file that defines a function matters more than the files that call it
DEFINITION_BOOST = 3

STOP_WORDS = {
    "about", "actual", "after", "also", "because", "been", "before", "behavior",
    "behaviour", "being", "bug", "cannot", "could", "current", "currently", "does",
    "doing", "error", "expected", "file", "files", "from", "gets", "have", "instead",
    "into", "issue", "just", "like", "line", "make", "need", "needs", "only", "please",
    "problem", "reproduce", "result", "should", "some", "steps", "than", "that",
    "their", "them", "then", "there", "these", "they", "this", "trying", "used",
    "using", "want", "were", "what", "when", "where", "which", "while", "will",
    "with", "would", "your",
}


class AnalyzerAgent:
    """Analyzes GitHub issues and finds relevant code files"""

    def __init__(self, llm: ModelRouter, log: Callable[[str], None] = print):
        self.llm = llm
        self.log = log

    def analyze_issue(self, issue: Dict, repo_path: str) -> Dict:
        """Find the files related to the issue and summarise the problem"""
        found = self.find_files(issue, repo_path)
        self.log("Working out what needs to be fixed")
        return {**found, "analysis": self._generate_analysis(issue, found["relevant_files"])}

    def find_files(self, issue: Dict, repo_path: str) -> Dict:
        """Find the files related to the issue, the most likely one first"""
        self.log("Searching for the files behind the issue")
        text = f"{issue['title']}\n{issue['body']}"
        keywords = self._extract_keywords(text)
        relevant_files = self._rank_files(text, keywords, CodeSearch(repo_path))
        self.log(f"Found {len(relevant_files)} related files")
        return {"relevant_files": relevant_files, "keywords": list(keywords)}

    def kind_of(self, issue: Dict) -> str:
        """Decide if an issue reports a bug, asks for something new, or is only a question"""
        prompt = f"""Sort this GitHub issue into one group.

Title: {issue['title']}
Text: {issue['body'][:2000]}

BUG: existing code crashes or gives a wrong result
FEATURE: asks for something that does not exist yet
QUESTION: asks for help, or is about the documentation

Answer with one word: BUG, FEATURE or QUESTION."""
        answer = self.llm.generate(prompt, task="explain", temperature=0, max_tokens=10).upper()
        return next((kind for kind in ("QUESTION", "FEATURE") if kind in answer), "BUG")

    def _extract_keywords(self, text: str) -> Dict[str, int]:
        """Return the search keywords, each with its weight"""
        text = re.sub(r"https?://\S+", " ", text)
        text = re.sub(r"[\w./\\:-]+\.py\b", " ", text)  # handled by _is_named
        text = re.sub(r"```\w*", " ", text)

        code_names = []
        for quoted in re.findall(r"`([^`\n]+)`", text):
            code_names += re.findall(r"[A-Za-z_]\w*", quoted)
        code_names += re.findall(r"\b([A-Za-z_]\w*)\(", text)            # call()
        code_names += re.findall(r"\b[A-Za-z]\w*_\w+\b|\b_\w+\b", text)   # snake_case
        code_names += re.findall(r"\b[A-Za-z]*[a-z0-9][A-Z]\w*\b", text)  # CamelCase
        words = re.findall(r"\b[A-Za-z]{4,}\b", text)

        keywords, seen = {}, set()
        for names, weight, limit in ((code_names, CODE_NAME_WEIGHT, 15), (words, WORD_WEIGHT, 10)):
            added = 0
            for name in names:
                key = name.lower()
                if added == limit:
                    break
                if len(name) < 3 or key in seen or key in STOP_WORDS:
                    continue
                seen.add(key)
                keywords[name] = weight
                added += 1
        return keywords

    def _rank_files(self, text: str, keywords: Dict[str, int], searcher: CodeSearch) -> List[Dict]:
        """Order files by how likely they are to contain the problem"""
        files = {}

        def entry(path: str) -> Dict:
            return files.setdefault(path, {"file": path, "score": 0.0, "matches": []})

        mentioned = [p.replace("\\", "/") for p in re.findall(r"[\w./\\:-]+\.py\b", text)]
        named = {f for f in searcher.list_files() if self._is_named(f, mentioned)}
        for path in named:
            entry(path)

        for keyword, weight in keywords.items():
            matches = {}
            for match in searcher.search_keyword(keyword):
                matches.setdefault(match["file"], []).append(match)

            definition = re.compile(rf"(async\s+)?(def|class)\s+{re.escape(keyword)}\b", re.IGNORECASE)
            for path, lines in matches.items():
                defined_here = any(definition.match(m["content"]) for m in lines)
                boost = DEFINITION_BOOST if defined_here else 1
                item = entry(path)
                # A keyword found in few files tells us more than one found everywhere
                item["score"] += weight * boost / len(matches)
                item["matches"] += lines

        # Files named in the issue come first, and tests come after the code they test
        return sorted(
            files.values(),
            key=lambda f: (f["file"] not in named, is_test_file(f["file"]), -f["score"], f["file"]),
        )

    @staticmethod
    def _is_named(path: str, mentioned: List[str]) -> bool:
        """Check if the issue mentions this file, by name or by full path"""
        return any(
            f"/{path}".endswith(f"/{m.removeprefix('./').lstrip('/')}") or m.endswith(f"/{path}")
            for m in mentioned
        )

    def _generate_analysis(self, issue: Dict, files: List[Dict]) -> str:
        """Ask the LLM what needs to be fixed"""
        if not files:
            return "No related Python files were found in this repository."

        found = []
        for item in files[:5]:
            found.append(item["file"])
            lines = {m["line_number"]: m["content"] for m in item["matches"]}
            for number in sorted(lines)[:8]:
                found.append(f"  line {number}: {lines[number][:150]}")
        found_text = "\n".join(found)

        prompt = f"""Analyze this GitHub issue and summarize what needs to be fixed.

Issue title: {issue['title']}
Issue body:
{issue['body'][:3000]}

Files that may be related, most likely first, with matching lines:
{found_text}

Answer briefly:
1. What is the main problem?
2. Which file most likely contains it?
3. What kind of fix is needed?"""

        return self.llm.generate(prompt, task="explain", temperature=0.3, max_tokens=800)
