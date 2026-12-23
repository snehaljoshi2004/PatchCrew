import sys

from agents.explainer import format_report
from agents.reviewer import format_issues, serious_issues
from crew import CREW_ERRORS, PatchCrew


def show(result: dict) -> None:
    if result["kind"] == "repo":
        print(format_report(result["name"], result["facts"]))
        print(format_issues(result["issues"]))
        if result["reported"]:
            print("\nOpen issues on GitHub:")
            for issue in result["reported"]:
                print(f"   #{issue['number']} {issue['title']}")
        return
    issue = result["issue"]
    print(f"\nIssue #{issue['number']} ({issue['state']}): {issue['title']}")
    print("\nMost likely files:")
    for item in result["relevant_files"][:5]:
        print(f"   {item['file']}")
    print(f"\n{result['analysis']}")


def show_fix(result: dict) -> None:
    if not result["fixed"]:
        print(f"\nNot fixed. {result['reason']}")
        return
    print("\n" + "=" * 60 + "\nProposed change\n" + "=" * 60)
    print(result["diff"])
    print("\nChecked:")
    for line in result["proof"]:
        print(f"   - {line}")
    if result["unproven"]:
        print("Not checked:")
        for line in result["unproven"]:
            print(f"   - {line}")


def use_fix(crew: PatchCrew, problem: dict, result: dict) -> None:
    """Let the user decide what happens with a fix. Nothing happens without an answer."""
    if not result["fixed"]:
        return
    print("\nWhat do you want to do with this fix?")
    print("   1. Save the fixed files, so you can copy them into your project")
    if crew.can_open_pull_request():
        print("   2. Open a pull request, which you can check and merge on GitHub")
    print("   Enter. Nothing")
    answer = input("Your choice: ").strip()
    if answer == "1":
        print(f"Saved in {crew.save_fix(problem, result)}")
        for path in result["files"]:
            print(f"   {path}")
    elif answer == "2" and crew.can_open_pull_request():
        print(f"Pull request: {crew.open_pull_request(problem, result)}")
    else:
        print("Nothing was saved or changed.")


def choose(result: dict) -> list:
    """The problems that can be fixed, with the text the user types to choose them"""
    if result["kind"] == "issue":
        return [(f"#{result['issue']['number']}", result["issue"])]
    found = [(str(n), issue) for n, issue in enumerate(serious_issues(result["issues"]), 1)]
    return found + [(f"#{issue['number']}", issue) for issue in result["reported"]]


def fix_problems(crew: PatchCrew, result: dict) -> None:
    problems = dict(choose(result))
    if not problems:
        return
    example = next(iter(problems))
    while True:
        answer = input(f"\nWhich problem should be fixed? (for example {example}, or Enter to go back): ").strip()
        if not answer:
            return
        if f"#{answer}" in problems and answer not in problems:
            answer = f"#{answer}"
        if answer not in problems:
            print("There is no problem with that number")
            continue
        try:
            fix = crew.fix(problems[answer])
            show_fix(fix)
            use_fix(crew, problems[answer], fix)
        except CREW_ERRORS as e:
            print(f"Error: {e}")


def main():
    if sys.version_info < (3, 10):
        sys.exit("PatchCrew needs Python 3.10 or newer")
    crew = PatchCrew()
    try:
        crew.check_setup()
    except CREW_ERRORS as e:
        sys.exit(f"Error: {e}")

    print("Paste a GitHub repository URL to get it explained and checked, or an issue URL to find its cause.")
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
                print(f"Error: {e}")
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        crew.close()
    print("\nGoodbye!")


if __name__ == "__main__":
    main()
