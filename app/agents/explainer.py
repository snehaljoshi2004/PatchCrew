import re
from typing import Callable, Dict, List

from tools.repo_scanner import is_test_file
from utils.llm import LLMError, ModelRouter

# Larger projects have too many files to describe one by one
MAX_FILES = 25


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
        facts["file_notes"] = self._describe_files(facts, broken)
        facts["overview"] = self._overview(facts, description)
        return facts

    def _describe_files(self, facts: Dict, broken: Dict[str, str]) -> Dict[str, str]:
        """One line about each important file"""
        python = facts["python"]
        starts = [e["file"] for e in facts["entry_points"]]
        first = starts[0] if starts else None
        files = [
            f for f, info in python.items()
            if not is_test_file(f) and info["outline"] and not f.endswith("__init__.py")
        ]
        files.sort(key=lambda f: (f != first, -len(python[f]["imported_by"]), f not in starts, f))

        files = files[:MAX_FILES]

        notes: Dict[str, str] = {}
        visiting = set()

        def describe(path: str) -> None:
            if path in notes or path in visiting or path not in files:
                return
            visiting.add(path)
            info = python[path]
            if path in broken:
                notes[path] = broken[path]
            elif info["error"]:
                notes[path] = f"Python cannot read this file: {info['error']}"
            elif info["doc"]:
                notes[path] = self._first_sentence(info["doc"])  # the author already explained it
            else:
                # A file is easier to understand when we know what the files it uses do
                for used in info["uses"]:
                    describe(used)
                self.log(f"Explaining {path}")
                notes[path] = self._describe_file(path, info, {u: notes[u] for u in info["uses"] if u in notes})

        for path in files:
            describe(path)
        return {path: notes[path] for path in files}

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

    def _overview(self, facts: Dict, description: str) -> str:
        """A short summary of the whole project"""
        notes = "\n".join(f"- {path}: {note}" for path, note in facts["file_notes"].items())
        # Badges, pictures and HTML say nothing about the project
        readme = re.sub(r"!\[[^\]]*\]\([^)]*\)|<[^>]+>|```.*?```", "", facts["readme"], flags=re.DOTALL)
        readme = re.sub(r"\n\s*\n+", "\n\n", readme).strip()
        prompt = f"""Explain this software project to a developer who has never seen it.

Description: {description or 'none'}

README:
{readme[:5000] or 'This project has no README.'}

Main files:
{notes[:4000] or 'none'}

Write 3 to 5 plain sentences: what the project does and how its main parts work together.
Every statement must come from the text above. Do not say who the project is for unless the README says it. Do not explain how to install or run it. Do not use headings or lists."""
        self.log("Writing the overview")
        try:
            return self.llm.generate(prompt, task="explain", temperature=0.2, max_tokens=400).strip()
        except LLMError as e:
            return f"(no overview: {e})"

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
