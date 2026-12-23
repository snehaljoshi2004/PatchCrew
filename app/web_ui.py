"""PatchCrew in the browser. Start it with: streamlit run app/web_ui.py"""

import re

import streamlit as st

from agents.reviewer import SMALL_PROBLEMS, count_small
from crew import CREW_ERRORS, PatchCrew
from tools.issue_scanner import count_by_severity

COLORS = {"high": "red", "medium": "orange"}


def plain(text: str) -> str:
    """Show text exactly as it is. Text from a repository must not become links, pictures or headings."""
    parts = re.split(r"(`[^`\n]+`)", text)  # keep `code` as code
    return "".join(p if i % 2 else re.sub(r"([\\`*_{}\[\]()#+\-.!|<>$~:])", r"\\\1", p) for i, p in enumerate(parts))


def place(issue: dict) -> str:
    if not issue["file"]:
        return "Whole project"
    lines = ", ".join(map(str, issue["lines"][:10]))
    return issue["file"] + (f", line{'s' if len(issue['lines']) > 1 else ''} {lines}" if lines else "")


def show_problems(issues: list) -> None:
    serious = [i for i in issues if i["severity"] != "low"]
    small = count_small(issues)
    if not issues:
        st.success("These checks found no problems. That does not prove the code has no bugs.")
    elif not serious:
        st.success("No serious problems found.")
    for issue in serious:
        with st.container(border=True):
            st.markdown(f":{COLORS[issue['severity']]}[**{issue['severity'].upper()}**] &nbsp; **{plain(issue['title'])}**")
            st.caption(plain(place(issue)))
            if issue["detail"]:
                st.markdown(plain(issue["detail"]))
    if small:
        st.markdown("**Small things**")
        st.markdown("\n".join(f"- {count} {SMALL_PROBLEMS[rule]}" for rule, count in small.most_common()))


def show_files(facts: dict) -> None:
    if facts["file_notes"]:
        for path, note in facts["file_notes"].items():
            st.markdown(f"**{plain(path)}**  \n{plain(note)}")
    else:
        st.info("No Python code found. PatchCrew only explains Python files for now.")
    st.markdown("**Folder structure**")
    st.code(facts["tree"] or "(empty)", language=None)


def show_run(facts: dict) -> None:
    entries = facts["entry_points"]
    if facts["install"]:
        st.markdown("**Install**")
        st.code("\n".join(facts["install"]), language=None)
    if facts["env_vars"]:
        st.markdown("**Settings the code reads** (some may be optional)")
        st.code("\n".join(facts["env_vars"]), language=None)
    if entries:
        st.markdown("**Run**")
        st.code(entries[0]["command"], language=None)
    elif facts["python"]:
        st.info("No file to start was found. This is probably a library that other code imports.")
    else:
        st.info("Nothing to run was found.")
    if len(entries) > 1:
        with st.expander(f"Other files you can run ({len(entries) - 1})"):
            st.code("\n".join(e["command"] for e in entries[1:]), language=None)
    if facts["readme_commands"]:
        with st.expander(f"Commands from the README ({len(facts['readme_commands'])})"):
            st.code("\n".join(facts["readme_commands"]), language=None)
    if facts["notebooks"]:
        st.markdown("**Notebooks**")
        st.code("\n".join(facts["notebooks"]), language=None)
    if facts["docker"]:
        st.markdown("**Docker files**")
        st.code("\n".join(facts["docker"]), language=None)


def show_repo(result: dict) -> None:
    facts, issues = result["facts"], result["issues"]
    st.header(plain(result["name"]), anchor=False)
    st.markdown(plain(facts["overview"]))
    st.caption(f"{len(facts['files'])} files, {len(facts['python'])} of them Python. Problems: {count_by_severity(issues)}.")
    serious = sum(i["severity"] != "low" for i in issues)
    problems, files, run = st.tabs([f"Problems ({serious})", "Files", "How to run"])
    with problems:
        show_problems(issues)
    with files:
        show_files(facts)
    with run:
        show_run(facts)


def show_issue(result: dict) -> None:
    issue = result["issue"]
    st.header(plain(f"#{issue['number']} {issue['title']}"), anchor=False)
    st.caption(plain(f"{result['name']}, {issue['state']}"))
    st.markdown("**Most likely files**")
    st.code("\n".join(f["file"] for f in result["relevant_files"][:5]) or "None found", language=None)
    st.markdown("**What needs to be fixed**")
    st.markdown("  \n".join(plain(line) for line in result["analysis"].splitlines()))


def main() -> None:
    st.set_page_config(page_title="PatchCrew", layout="centered")
    st.title("PatchCrew", anchor=False)
    st.markdown("Paste a GitHub repository to see what it does, how to run it and what is wrong with it. "
                "Paste an issue to find the files behind it.")

    with st.form("url", border=False):
        url = st.text_input("GitHub URL", placeholder="https://github.com/owner/repo")
        started = st.form_submit_button("Analyze", type="primary")

    if started:
        st.session_state.pop("result", None)
        if not url.strip():
            st.warning("Paste a GitHub URL first.")
            return
        with st.status("Working on it", expanded=True) as status:
            try:
                crew = PatchCrew(log=lambda text: status.write(plain(text)))
                crew.check_setup()
                st.session_state.result = crew.process(url)
                status.update(label="Done", state="complete", expanded=False)
            except CREW_ERRORS as e:
                status.update(label="Stopped", state="error", expanded=False)
                st.session_state.error = str(e)

    if error := st.session_state.pop("error", None):
        st.error(plain(error))
    elif result := st.session_state.get("result"):
        show_repo(result) if result["kind"] == "repo" else show_issue(result)


main()
