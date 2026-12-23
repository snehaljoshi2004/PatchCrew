import sys
from typing import Dict, List

if sys.version_info < (3, 11):  # before the other imports, which need it
    sys.exit("PatchCrew needs Python 3.11 or newer")

from agents.explainer import format_report
from agents.reviewer import format_issues, serious_issues
from crew import CREW_ERRORS, NOT_FIXABLE, NotABug, PatchCrew
from utils.safe_text import for_display


def say(text: str = "") -> None:
    """Print text. Everything passes here, because it can come from a repository that nobody checked."""
    print(for_display(text))


def show(result: Dict) -> None:
    if result["kind"] == "repo":
        say(format_report(result["name"], result["facts"]))
        say(format_issues(result["issues"]))
        if result["reported"]:
            say("\nOpen issues on GitHub:")
            for issue in result["reported"]:
                say(f"   #{issue['number']} {issue['title']}")
        return
    issue = result["issue"]
    say(f"\nIssue #{issue['number']} ({issue['state']}): {issue['title']}")
    say("\nMost likely files:")
    for item in result["relevant_files"][:5]:
        say(f"   {item['file']}")
    say(f"\n{result['analysis']}")


def show_fix(result: Dict) -> None:
    for title, reason in result["failed"]:
        say(f"\nNot fixed: {title}\n   {reason}")
    if not result["fixed"]:
        return
    say("\n" + "=" * 60 + "\nProposed change\n" + "=" * 60)
    say(result["diff"])
    for heading, lines in (("LOOK AT THIS FIRST:", result["warnings"]), ("Checked:", result["proof"]), ("Not checked:", result["unproven"])):
        if lines:
            say(f"\n{heading}")
            for line in lines:
                say(f"   - {line}")


def use_fix(crew: PatchCrew, result: Dict) -> None:
    """Let the user decide what happens with a fix. Nothing happens without an answer."""
    if not result["fixed"]:
        return
    say("\nWhat do you want to do with this fix?")
    say("   1. Save the fixed files, so you can copy them into your project")
    if crew.can_open_pull_request():
        say("   2. Open a pull request, which you can check and merge on GitHub")
    say("   Enter. Nothing")
    answer = input("Your choice: ").strip()
    if answer == "1":
        for path in crew.saved_elsewhere(result):
            say(f"Careful: {path} is also in a fix that you saved before. Copy only one of them, or fix both problems together.")
        say(f"Saved in {crew.save_fix(result)}")
        for path in result["files"]:
            say(f"   {path}")
    elif answer == "2" and crew.can_open_pull_request():
        say(f"Pull request: {crew.open_pull_request(result)}")
    else:
        say("Nothing was saved or changed.")


def choose(answer: str, found: Dict[str, Dict], crew: PatchCrew) -> List[Dict]:
    """Turn what the user typed into problems. Raises ValueError when it is not clear."""
    problems = []
    for part in dict.fromkeys(answer.lower().replace(",", " ").split()):
        if part == "all":
            fixable = [p for p in found.values() if "number" not in p and p["rule"] not in NOT_FIXABLE]
            if not fixable:
                raise ValueError("There is no numbered problem that PatchCrew can fix")
            problems += [p for p in fixable if p not in problems]
            continue
        if part == "small":
            tidy = crew.tidy_problem()
            if not tidy:
                raise ValueError("There are no small things that can be fixed safely")
            problems.append(tidy)
            continue
        problem = found.get(part) or found.get(f"#{part}")
        if not problem:
            raise ValueError(f"There is no problem {part}")
        if problem not in problems:
            problems.append(problem)
    return problems


def fix_problems(crew: PatchCrew, result: Dict) -> None:
    if result["kind"] == "issue":
        found = {f"#{result['issue']['number']}": result["issue"]}
        small = False
    else:
        found = {str(n): issue for n, issue in enumerate(serious_issues(result["issues"]), 1)}
        found |= {f"#{issue['number']}": issue for issue in result["reported"]}
        small = any(i["severity"] == "low" and i["rule"] in ("F401", "F541") for i in result["issues"])
    if not found and not small:
        return

    ways = [next(iter(found))] if found else []
    ways += ["1,2", "all"] if "2" in found else []
    ways += ["small"] if small else []
    ways += ["all small"] if small and "2" in found else []
    while True:
        answer = input(f"\nWhat should be fixed? ({', '.join(ways)}, or Enter to go back): ").strip()
        if not answer:
            return
        try:
            problems = choose(answer, found, crew)
            try:
                fix = crew.fix(problems)
            except NotABug as e:
                if input(f"{e}. PatchCrew is made for bugs. Try anyway? (y/n): ").strip().lower() != "y":
                    continue
                fix = crew.fix(problems, force=True)
            show_fix(fix)
            use_fix(crew, fix)
        except CREW_ERRORS as e:
            say(f"Error: {e}")


def main() -> None:
    sys.stdout.reconfigure(errors="replace")  # some Windows terminals cannot show every character
    crew = PatchCrew()
    try:
        crew.check_setup()
    except CREW_ERRORS as e:
        sys.exit(for_display(f"Error: {e}"))

    say("Paste a GitHub repository URL to get it explained and checked, or an issue URL to find its cause.")
    try:
        while True:
            url = input("\nGitHub URL (or 'exit'): ").strip()
            if url.lower() == "exit":
                break
            if not url:
                continue
            try:
                result = crew.open(url)
                show(result)
                fix_problems(crew, result)
            except CREW_ERRORS as e:
                say(f"Error: {e}")
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        crew.close()
    say("\nGoodbye!")


if __name__ == "__main__":
    main()
