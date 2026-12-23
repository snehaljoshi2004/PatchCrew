import re
from typing import Callable, Dict, List, Set, Tuple

from tools.repo_scanner import is_test_file
from utils.llm import LLMError, ModelRouter

# Larger projects have too many files to describe one by one
MAX_FILES = 25
MAX_FILES_TOGETHER = 10


class ExplainerAgent:
    """Explains what a repository is, what its files do and how to run it"""

    def __init__(self, llm: ModelRouter, log: Callable[[str], None] = print):
        self.llm = llm
        self.log = log

    def explain(self, facts: Dict, issues: List[Dict], description: str = "") -> Dict:
        self.log("Explaining the project")
        # The LLM would describe what a file is meant to do, even when it cannot run
        broken = {i["file"]: f"Does not work: line {i['line']} {i['title'][0].lower()}{i['title'][1:]}."
                  for i in reversed(issues) if i["stops_file"]}
        if self.llm.saves_requests:
            facts["file_notes"], facts["file_labels"] = self._describe_together(facts, broken)
        else:
            facts["file_notes"] = self._describe_files(facts, broken)
            facts["file_labels"] = self._labels({f: n for f, n in facts["file_notes"].items() if f not in broken})
        # A file behind a broken import is meant to be used
        meant = {i["wanted"]["file"] for i in issues if i.get("wanted")}
        facts["overview"] = self._overview(facts, description, meant)
        return facts

    def _describe_files(self, facts: Dict, broken: Dict[str, str]) -> Dict[str, str]:
        """One line about each important file"""
        python = facts["python"]
        files = self._important_files(facts)
        notes: Dict[str, str] = {}
        visiting = set()

        def describe(path: str) -> None:
            if path in notes or path in visiting or path not in files:
                return
            visiting.add(path)
            info = python[path]
            if known := self._known_note(path, info, broken):
                notes[path] = known
            else:
                # A file is easier to understand when we know what the files it uses do
                for used in info["uses"]:
                    describe(used)
                self.log(f"Explaining {path}")
                notes[path] = self._describe_file(path, info, {u: notes[u] for u in info["uses"] if u in notes})

        for path in files:
            describe(path)
        return {path: notes[path] for path in files}

    @staticmethod
    def _important_files(facts: Dict) -> List[str]:
        python = facts["python"]
        starts = [e["file"] for e in facts["entry_points"]]
        first = starts[0] if starts else None
        files = [
            f for f, info in python.items()
            if not is_test_file(f) and info["outline"] and not f.endswith("__init__.py")
        ]
        files.sort(key=lambda f: (f != first, -len(python[f]["imported_by"]), f not in starts, f))
        return files[:MAX_FILES]

    def _known_note(self, path: str, info: Dict, broken: Dict[str, str]) -> str:
        """What can be said about a file without asking a model"""
        if path in broken:
            return broken[path]
        if info["error"]:
            return f"Python cannot read this file: {info['error']}"
        return self._first_sentence(info["doc"]) if info["doc"] else ""  # the author already explained it

    def _describe_together(self, facts: Dict, broken: Dict[str, str]) -> Tuple[Dict[str, str], Dict[str, str]]:
        """Describe the most important files with one request: a sentence and a few words about each"""
        python, files = facts["python"], self._important_files(facts)
        notes = {f: known for f in files if (known := self._known_note(f, python[f], broken))}
        labels: Dict[str, str] = {}
        ask = [f for f in files if f not in broken and not python[f]["error"]][:MAX_FILES_TOGETHER]
        if not ask:
            return notes, labels
        outlines = "\n\n".join(f"FILE {path}\nUses: {', '.join(python[path]['uses'][:6]) or 'no other file'}\n{python[path]['outline'][:900]}" for path in ask)
        prompt = f"""Here are outlines of Python files from one project.

{outlines}

For each file, tell a new developer in one sentence of at most 25 words what happens when it is used. Name the concrete input and result.
Do not list libraries, and do not add anything the outline does not show.
Also give each file a caption: one short phrase of 3 to 5 simple words that says what it does, such as "Trains the detector" or "Reads text aloud".
A caption is never a list of single words such as "Load, Train".
Answer with one line for each file, written as
file | sentence | caption"""
        self.log(f"Explaining the {len(ask)} most important files")
        try:
            answer = self.llm.generate(prompt, task="read_code", temperature=0.1, max_tokens=70 * len(ask) + 100)
        except LLMError as e:
            self.log(f"Continuing without the AI's explanations. {e}")
            return notes, labels
        for line in answer.splitlines():
            path, *texts = [part.strip(" `*\"") for part in line.strip(" -*|").split("|")]
            path = path.removeprefix("FILE ")
            if path in ask and len(texts) == 2 and all(texts):
                notes.setdefault(path, self._first_sentence(texts[0]))
                if self._is_caption(texts[1]):
                    labels[path] = texts[1].rstrip(".")
        return notes, labels

    def _describe_file(self, path: str, info: Dict, uses: Dict[str, str]) -> str:
        modules = sorted({module.split(".")[0] for level, module, _ in info["imports"] if module and not level})
        used = "\n".join(f"- {file}: {note}" for file, note in list(uses.items())[:8])
        prompt = f"""Here is an outline of one Python file from a project.

File: {path}
Libraries: {', '.join(modules[:20]) or 'none'}
Other files of the project that it uses:
{used or '- none'}

Outline:
{info['outline']}

In one sentence of at most 25 words, tell a new developer what happens when this file is used.
Name the concrete input and result. Do not list libraries, and do not add anything the outline does not show.
Answer with the sentence only."""
        try:
            return self._first_sentence(self.llm.generate(prompt, task="read_code", temperature=0.1, max_tokens=120))
        except LLMError as e:
            return f"(no description: {e})"

    @staticmethod
    def _is_caption(words: str) -> bool:
        """A phrase that says something, and not a list such as "Load, Train". Otherwise the sentence is used."""
        return 2 <= len(words.split()) <= 7 and len(words) <= 45 and not re.search(r"[,;/|]", words)

    def _labels(self, notes: Dict[str, str]) -> Dict[str, str]:
        """A few words about each file, for places that are too small for a sentence"""
        if not notes:
            return {}
        prompt = f"""Shorten each description to 2 to 5 simple words that start with a verb, such as "Trains the detector".

{chr(10).join(f'{path}: {note}' for path, note in notes.items())}

Answer with one line for each file, in the same order, written as
file: words"""
        self.log("Shortening the descriptions for the picture")
        try:
            answer = self.llm.generate(prompt, task="read_code", temperature=0.1, max_tokens=40 * len(notes) + 100)
        except LLMError:
            return {}  # the full sentences are used instead
        labels = {}
        for line in answer.splitlines():
            path, _, words = line.strip(" -*`").partition(":")
            words = words.strip(" `\"'.*")
            if path.strip(" `*") in notes and self._is_caption(words):
                labels[path.strip(" `*")] = words
        return labels

    def _overview(self, facts: Dict, description: str, meant: Set[str]) -> str:
        """A short summary of the whole project"""
        notes = "\n".join(f"- {path}: {note}" for path, note in facts["file_notes"].items())
        # A README often describes how the parts should work together one day
        starts = [e["file"] for e in facts["entry_points"]][:1]
        unused = [f for f in self._important_files(facts) if f not in {*starts, *meant} and not facts["python"][f]["imported_by"]][:10]
        # Badges, pictures and HTML say nothing about the project
        readme = re.sub(r"!\[[^\]]*\]\([^)]*\)|<[^>]+>|```.*?```", "", facts["readme"], flags=re.DOTALL)
        readme = re.sub(r"\n\s*\n+", "\n\n", readme).strip()
        prompt = f"""Explain this software project to a developer who has never seen it.

Description: {description or 'none'}

README:
{readme[:3000 if self.llm.saves_requests else 5000] or 'This project has no README.'}

Main files:
{notes[:4000] or 'none'}

{f"No other file uses these files: {', '.join(unused)}. Do not say that another part uses or starts them." if unused else ''}

Write 3 to 5 plain sentences: what the project does and how its main parts work together.
Every statement must come from the text above. Do not say who the project is for unless the README says it. Do not explain how to install or run it. Do not use headings or lists."""
        self.log("Writing the overview")
        try:
            return self.llm.generate(prompt, task="explain", temperature=0.2, max_tokens=400).strip()
        except LLMError as e:
            # Online the page works without AI too; the author's own description is the next best thing
            return description if self.llm.saves_requests else f"(no overview: {e})"

    @staticmethod
    def _first_sentence(text: str) -> str:
        paragraph = re.split(r"\n\s*(?:\n|[-*•]\s)", text.strip())[0]  # stop before a list
        paragraph = " ".join(paragraph.split()).strip("\"' ")
        sentence = re.split(r"(?<=[.!?])\s+(?=[A-Z])", paragraph)[0]
        return sentence if len(sentence) <= 300 else sentence[:297] + "..."


def format_report(name: str, facts: Dict) -> str:
    """Turn the collected facts into text for the terminal"""
    lines: List[str] = []

    def section(title: str) -> None:
        lines.extend(["", "=" * 60, title, "=" * 60])

    section(name)
    lines.append(facts["overview"])

    section("Folder structure")
    lines.append(facts["tree"])

    section("What the files do")
    if facts["file_notes"]:
        lines += [f"• {path}\n    {note}" for path, note in facts["file_notes"].items()]
        described = [f for f, i in facts["python"].items() if not is_test_file(f) and i["outline"] and not f.endswith("__init__.py")]
        if len(described) > len(facts["file_notes"]):
            lines.append(f"... and {len(described) - len(facts['file_notes'])} more Python files")
    else:
        lines.append("No Python code found. PatchCrew only explains Python files for now.")

    section("How to run it")
    step = 1
    for command in facts["install"]:
        lines.append(f"{step}. Install:  {command}")
        step += 1
    if facts["env_vars"]:
        lines.append(f"{step}. Settings the code reads (some may be optional):  {', '.join(facts['env_vars'])}")
        step += 1
    entries = facts["entry_points"]
    if entries:
        lines.append(f"{step}. Run:  {entries[0]['command']}")
        if len(entries) > 1:
            lines.append("\nOther files you can run:")
            lines += [f"   {e['command']}" for e in entries[1:7]]
            if len(entries) > 7:
                lines.append(f"   ... and {len(entries) - 7} more")
    elif facts["python"]:
        lines.append("No file to start was found. This is probably a library that other code imports.")
    else:
        lines.append("Nothing to run was found.")
    if facts["notebooks"]:
        lines.append(f"\nNotebooks to open in Jupyter:  {', '.join(facts['notebooks'][:5])}")
    if facts["docker"]:
        lines.append(f"\nDocker files:  {', '.join(facts['docker'])}")
    if facts["readme_commands"]:
        lines.append("\nCommands from the README:")
        lines += [f"   {c}" for c in facts["readme_commands"][:10]]
    return "\n".join(lines)
