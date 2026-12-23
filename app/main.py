"""PatchCrew in the terminal. For the web page run: streamlit run app/web_ui.py"""

import sys

from agents.explainer import format_report
from agents.reviewer import format_issues
from crew import CREW_ERRORS, PatchCrew


def show(result: dict) -> None:
    if result["kind"] == "repo":
        print(format_report(result["name"], result["facts"]))
        print(format_issues(result["issues"]))
        return
    issue = result["issue"]
    print(f"\nIssue #{issue['number']} ({issue['state']}): {issue['title']}")
    print("\nMost likely files:")
    for item in result["relevant_files"][:5]:
        print(f"   {item['file']}")
    print(f"\n{result['analysis']}")


def main():
    if sys.version_info < (3, 10):
        sys.exit("PatchCrew needs Python 3.10 or newer")
    crew = PatchCrew()
    try:
        crew.check_setup()
    except CREW_ERRORS as e:
        sys.exit(f"Error: {e}")

    print("Paste a GitHub repository URL to get it explained and checked, or an issue URL to find its cause.")
    while True:
        try:
            url = input("\nGitHub URL (or 'exit'): ").strip()
            if url.lower() == "exit":
                break
            if url:
                show(crew.process(url))
        except CREW_ERRORS as e:
            print(f"Error: {e}")
        except (KeyboardInterrupt, EOFError):
            break
    print("\nGoodbye!")


if __name__ == "__main__":
    main()
