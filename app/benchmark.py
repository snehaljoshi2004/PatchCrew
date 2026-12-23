"""Compares local models on small known bugs, so the table in utils/llm.py is based on results.

python app/benchmark.py qwen2.5-coder:7b qwen3.5:4b llama3.2:3b
"""

import sys
import tempfile
import time
from pathlib import Path
from typing import Dict, List

from agents.coder import CoderAgent, EditError
from tools.sandbox import Sandbox, SandboxError
from utils.llm import LLMError, ModelRouter

# name: (code with a bug, bug report, test that only passes when the bug is fixed)
BUGS = {
    "empty_list": (
        "def average(numbers):\n    return sum(numbers) / len(numbers)\n",
        "average([]) crashes with ZeroDivisionError. It should return 0.",
        "assert average([]) == 0\n    assert average([1, 3]) == 2"),
    "off_by_one": (
        "def last_items(items, count):\n    return items[len(items) - count + 1:]\n",
        "last_items([1, 2, 3, 4], 2) returns [4] instead of [3, 4].",
        "assert last_items([1, 2, 3, 4], 2) == [3, 4]\n    assert last_items([1, 2], 2) == [1, 2]"),
    "shared_default": (
        "def add_tag(tag, tags=[]):\n    tags.append(tag)\n    return tags\n",
        "Calling add_tag('a') and then add_tag('b') returns ['a', 'b'] the second time. It should return ['b'].",
        "assert add_tag('a') == ['a']\n    assert add_tag('b') == ['b']\n    assert add_tag('c', ['x']) == ['x', 'c']"),
    "wrong_comparison": (
        "def is_adult(age):\n    return age > 18\n",
        "is_adult(18) returns False. Someone who is 18 is an adult.",
        "assert is_adult(18) and is_adult(30)\n    assert not is_adult(17)"),
    "missing_key": (
        "def city_of(user):\n    return user['address']['city']\n",
        "city_of({'name': 'Asha'}) crashes with KeyError when a user has no address. It should return None.",
        "assert city_of({'name': 'Asha'}) is None\n    assert city_of({'address': {'city': 'Bhuj'}}) == 'Bhuj'"),
    "changed_while_looping": (
        "def remove_even(numbers):\n    for number in numbers:\n        if number % 2 == 0:\n            numbers.remove(number)\n    return numbers\n",
        "remove_even([2, 4, 6, 7]) returns [4, 7]. It should return [7].",
        "assert remove_even([2, 4, 6, 7]) == [7]\n    assert remove_even([1, 3]) == [1, 3]"),
    "rounding_down": (
        "def pages_needed(items, per_page):\n    return items // per_page\n",
        "pages_needed(11, 5) returns 2, but 11 items need 3 pages.",
        "assert pages_needed(11, 5) == 3\n    assert pages_needed(10, 5) == 2\n    assert pages_needed(0, 5) == 0"),
    "case_sensitive": (
        "def count_word(text, word):\n    return text.split().count(word)\n",
        "count_word('The cat saw the dog', 'the') returns 1. Upper and lower case should not matter, so it should return 2.",
        "assert count_word('The cat saw the dog', 'the') == 2\n    assert count_word('a b', 'c') == 0"),
    "late_binding": (
        "def multipliers():\n    return [lambda x: x * i for i in range(3)]\n",
        "[f(10) for f in multipliers()] gives [20, 20, 20]. It should give [0, 10, 20].",
        "assert [f(10) for f in multipliers()] == [0, 10, 20]"),
    "lost_error": (
        "def to_number(text):\n    try:\n        return int(text)\n    except ValueError:\n        return 0\n",
        "to_number('3.5') returns 0. Decimal numbers should work and return 3.5, and text such as 'abc' should still return 0.",
        "assert to_number('3.5') == 3.5\n    assert to_number('4') == 4\n    assert to_number('abc') == 0"),
}


def write_project(folder: Path, sources: Dict[str, str]) -> None:
    for name, source in sources.items():
        (folder / f"{name}.py").write_text(source, encoding="utf-8")
        (folder / f"test_{name}.py").write_text(f"from {name} import *\n\n\ndef test_{name}():\n    {BUGS[name][2]}\n", encoding="utf-8")


def solved_by(sources: Dict[str, str], sandbox: Sandbox) -> List[str]:
    with tempfile.TemporaryDirectory(prefix="patchcrew_") as folder:
        Path(folder).chmod(0o755)
        write_project(Path(folder), sources)
        failed = " ".join(sandbox.run_tests(folder, [], "")["failed"])
    return [name for name in sources if f"test_{name}.py" not in failed]


def try_model(model: str, sandbox: Sandbox) -> str:
    """Let one model fix every bug once, and return its line of the table"""
    router = ModelRouter({"fix": model})
    router.load("fix")  # so that loading is not measured
    sources, unusable, started = {}, 0, time.time()
    for name, (code, report, _) in BUGS.items():
        print(f"{model}: {name}")
        try:
            sources[name] = CoderAgent(router).write_fix(f"{name}.py", code, report, [], [], "")
        except (EditError, LLMError) as e:
            print(f"   no usable answer: {str(e).splitlines()[0]}")
            sources[name], unusable = code, unusable + 1
    seconds = (time.time() - started) / len(BUGS)
    return f"| {model} | {len(solved_by(sources, sandbox))} of {len(BUGS)} | {unusable} | {seconds:.1f} |"


def main(models: List[str]) -> None:
    sandbox = Sandbox([])
    rows = []
    try:
        # Everything that is needed is checked first, not after minutes of work
        ModelRouter({m: m for m in models}).check()
        sandbox.prepare()
        for model in models:
            try:
                rows.append(try_model(model, sandbox))
            except LLMError as e:  # one bad model must not lose the results of the others
                rows.append(f"| {model} | did not run: {e} | | |")
    except (SandboxError, LLMError) as e:
        sys.exit(f"Error: {e}")
    finally:
        sandbox.close()

    print("\n| Model | Fixed on the first try | Unusable answers | Seconds per bug |\n|---|---|---|---|")
    print("\n".join(rows))


if __name__ == "__main__":
    main(sys.argv[1:] or ["qwen2.5-coder:7b"])
