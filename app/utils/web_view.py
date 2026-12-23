"""Turns results into plain data for the web page. All text is cleaned here, because it can come from any repository."""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from agents.reviewer import SMALL_PROBLEMS, count_small, serious_issues
from tools.repo_scanner import is_test_file
from utils.llm import ONLINE
from utils.safe_text import for_display

MAX_FILES = 5000

# What well-known files are for: name or ending, a few words, and a sentence
KNOWN_FILES = [
    (r"requirements.*\.(txt|in)|pipfile(\.lock)?|environment\.ya?ml", "Packages to install", "Lists the packages the project needs. Install them before you start it."),
    (r"pyproject\.toml|setup\.(py|cfg)", "Project settings", "Describes the project and the packages it needs, so that it can be installed."),
    (r"readme(\..*)?", "Read this first", "The author's own description of the project."),
    (r"licen[sc]e(\..*)?|copying", "Rules for using it", "Says what you may do with this code."),
    (r"dockerfile.*|(docker-)?compose\.ya?ml", "Docker setup", "Describes how to run the project inside Docker."),
    (r"\.gitignore|\.dockerignore|\.gitattributes", "Git and Docker settings", "Tells Git or Docker which files to leave out or how to treat them."),
    (r"\.env.*", "Settings", "Holds settings for the project. A real .env file with keys should not be on GitHub."),
    (r".*\.ipynb", "Notebook", "A notebook. Open it in Jupyter."),
    (r".*\.(png|jpe?g|gif|svg|webp|ico)", "Picture", "A picture."),
    (r".*\.(csv|tsv|parquet|xlsx?)", "Data", "A file with data."),
    (r".*\.(ya?ml|toml|ini|cfg|json)", "Settings or data", "Holds settings or data that the project can read."),
    (r".*\.(md|rst|txt)", "Text", "A text file."),
    (r".*\.(js|jsx|ts|tsx|html|css)", "Web page code", "Code for a web page. PatchCrew only explains Python files for now."),
]


def clean(value: Any) -> Any:
    """Remove secrets and hidden control characters from every text"""
    if isinstance(value, str):
        return for_display(value)
    if isinstance(value, dict):
        return {clean(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    return value


# ---------- The project ----------

def project_view(result: Dict, problems: Dict[str, Dict], not_fixable: Dict[str, str]) -> Dict:
    """Everything the page shows about one project. `problems` holds everything that can be chosen, by its ID."""
    facts, issues = result["facts"], result["issues"]
    return clean({
        "name": result["name"],
        "overview": facts.get("overview", ""),
        "issue": {"number": result["issue"]["number"], "title": result["issue"]["title"], "state": result["issue"]["state"],
                  "analysis": result["analysis"], "files": [f["file"] for f in result["relevant_files"][:5]]} if result["kind"] == "issue" else None,
        "files": _files(facts, issues),
        "hiddenFiles": max(0, len(facts["files"]) - MAX_FILES),
        "start": _start(facts),
        "canStart": bool(facts["entry_points"]),
        "howToRun": {"install": facts["install"], "settings": facts["env_vars"],
                     "run": facts["entry_points"][0]["command"] if facts["entry_points"] else None},
        "groups": _groups(issues, problems, not_fixable),
    })


def _files(facts: Dict, issues: List[Dict]) -> List[Dict]:
    commands = {e["file"]: e["command"] for e in facts["entry_points"]}
    notes, labels = facts.get("file_notes", {}), facts.get("file_labels", {})
    broken = {i["file"]: i for i in reversed(issues) if i["stops_file"]}
    bad_links: Dict[str, List[Dict]] = {}
    for issue in issues:
        if issue.get("wanted"):
            bad_links.setdefault(issue["file"], []).append(issue["wanted"])

    files = []
    for path in facts["files"][:MAX_FILES]:
        info = facts["python"].get(path)
        if info is None:
            label, note = _known(path)
            files.append({"path": path, "label": label, "note": note})
            continue
        if path in broken:
            label = "Stops here: cannot be loaded"
        elif is_test_file(path):
            label = "Tests"
        elif not info["outline"]:
            label = "Empty"
        else:
            label = labels.get(path) or _short(notes.get(path, ""))
        files.append({
            "path": path, "label": label, "python": True, "test": is_test_file(path), "empty": not info["outline"],
            "note": notes.get(path) or _outline_note(path, info),
            "broken": path in broken,
            "command": commands.get(path),
            "usedBy": info["imported_by"],
            "uses": [{"path": used, "when": info["uses_when"].get(used)} for used in info["uses"]]
                    + [{"path": link["file"], "missing": link["module"], "when": info["conditions"].get(link["module"])}
                       for link in bad_links.get(path, [])],
        })
    return files


def _known(path: str) -> tuple:
    name = Path(path).name.lower()
    return next(((label, note) for pattern, label, note in KNOWN_FILES if re.fullmatch(pattern, name)), ("", "PatchCrew only explains Python files for now."))


def _short(note: str) -> str:
    words = note.split()
    return " ".join(words[:6]).rstrip(".,;:") + ("..." if len(words) > 6 else "")


def _outline_note(path: str, info: Dict) -> str:
    if info["error"]:
        return f"Python cannot read this file: {info['error']}"
    if not info["outline"]:
        return "This file is empty. It tells Python that the folder is a package." if path.endswith("__init__.py") else "This file is empty."
    if is_test_file(path):
        return "Checks that the code still works."
    names = info["classes"] + info["functions"]
    return f"Contains {', '.join(names[:6])}{' and more' if len(names) > 6 else ''}." if names else "Contains code outside of functions."


def _start(facts: Dict) -> Optional[str]:
    """The file the picture begins with"""
    if facts["entry_points"]:
        return facts["entry_points"][0]["file"]
    # A library is not started: begin with what other programs import, or else with the file that uses the most
    code = {f: i for f, i in facts["python"].items() if not is_test_file(f) and i["uses"]}
    packages = [f for f in code if f.endswith("__init__.py")]
    return min(packages, key=lambda f: (f.count("/"), f)) if packages else max(code, key=lambda f: (len(code[f]["uses"]), f), default=None)


def _groups(issues: List[Dict], problems: Dict[str, Dict], not_fixable: Dict[str, str]) -> List[Dict]:
    ids = {id(problem): key for key, problem in problems.items()}
    groups = []
    for severity, name in (("high", "Major"), ("medium", "Medium")):
        items = [{
            "id": ids[id(i)], "title": i["title"], "file": i["file"] or "Whole project", "lines": i["lines"][:10], "detail": i["detail"],
            "whyNot": not_fixable.get(i["rule"]),
        } for i in serious_issues(issues) if i["severity"] == severity]
        groups.append({"name": name, "count": len(items), "items": items})

    small = count_small(issues)
    tidy = problems.get("tidy")
    solved = ("F401", "F541") if tidy else ()
    items = [{"id": "tidy", "title": tidy["title"], "detail": "They are loaded or marked, but never used. They can be cleaned up together.",
              "file": ", ".join(list(tidy["new_files"])[:3]) + (" and more" if len(tidy["new_files"]) > 3 else ""), "lines": []}] if tidy else []
    items += [{"id": None, "title": f"{SMALL_PROBLEMS[rule][0].upper()}{SMALL_PROBLEMS[rule][1:]}: {count}", "file": "", "lines": [], "detail": "",
               "whyNot": "For your information. There is no automatic fix."} for rule, count in small.most_common() if rule not in solved]
    groups.append({"name": "Minor", "count": sum(small.values()), "items": items})

    reported = [p for p in problems.values() if "number" in p]
    if reported:
        groups.append({"name": "Reported on GitHub", "count": len(reported), "items": [
            {"id": ids[id(p)], "title": p["title"], "file": f"Issue #{p['number']}", "lines": [], "detail": p["body"][:300],
             "whyNot": "This needs a test that shows the bug. Only PatchCrew on your own computer can run tests." if ONLINE else None} for p in reported]})
    return groups


# ---------- A fix ----------

def fix_view(result: Dict, diff_of, originals: List[str], overlaps: List[str], can_pull_request: bool) -> Dict:
    """The changed files, and what was and was not checked"""
    view = clean({
        "fixed": result["fixed"],
        "solved": [p["title"] for p in result["solved"]],
        "failed": [{"title": title, "reason": reason} for title, reason in result["failed"]],
        "proof": result["proof"], "unproven": result["unproven"], "warnings": result["warnings"],
        "overlaps": overlaps, "canPullRequest": can_pull_request, "pullRequest": None,
        "files": [{"path": path, "isNew": path not in originals, "rows": _rows(diff_of({path: text}))} for path, text in result["files"].items()],
    })
    # The code to copy has to be exact, so it is the one text that is not cleaned
    for file, text in zip(view["files"], result["files"].values()):
        file["content"] = text
    return view


def _rows(diff: str) -> List[Dict]:
    """The lines of one file's diff with their line numbers"""
    rows, old, new = [], 0, 0
    for line in diff.split("\n")[2:]:
        if place := re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line):
            old, new = int(place[1]), int(place[2])
            rows.append({"kind": "gap", "text": "", "old": old, "new": new})
            continue
        kind = {"-": "old", "+": "new"}.get(line[:1], "same")
        rows.append({"kind": kind, "text": line[1:], "old": old if kind != "new" else None, "new": new if kind != "old" else None})
        old += kind != "new"
        new += kind != "old"
    return rows
