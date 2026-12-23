"""Explaining a repository and finding its problems, also when the repository is hostile"""

import sys

import pytest

from tools.issue_scanner import IssueScanner
from tools.repo_scanner import RepoScanner
from tools.sandbox import packages_of
from utils.github_helper import GitHubHelper
from utils.llm import LLMError, ModelRouter
from utils.safe_text import for_display

TOKEN = "ghp_" + "aB3dE6gH9jK2mN5pQ8sT1vW4yZ7bC0eF3hJ6"
SHELL = "import subprocess, sys\nsubprocess.run(sys.argv[1], shell=True)\n"


def study(folder):
    scanner = RepoScanner(folder)
    facts = scanner.scan()
    return scanner, facts, IssueScanner(scanner).find(facts)


def rules(issues):
    return {i["rule"] for i in issues if i["severity"] != "low"}


@pytest.mark.parametrize("files, command", [
    ({"ui/home.py": "import streamlit as st\nst.title('a')\n"}, "streamlit run ui/home.py"),
    ({"back/api.py": "from fastapi import FastAPI\nimport db\napp = FastAPI()\n", "back/db.py": "x = 1\n"}, "uvicorn api:app --app-dir back"),
    ({"web/app.py": "import flask\napp = flask.Flask(__name__)\n"}, "flask --app web/app.py run"),
    ({"app/main.py": "from app.core import x\nif __name__ == '__main__':\n    print(x)\n", "app/core.py": "x = 1\n"}, "python -m app.main"),
    ({"my app/run.py": "print(1)\n"}, 'python "my app/run.py"'),
])
def test_finds_how_to_run(make_repo, files, command):
    assert study(make_repo(files))[1]["entry_points"][0]["command"] == command


def test_finds_broken_import_and_the_right_name(make_repo):
    _, _, issues = study(make_repo({"src/a/helper.py": "x = 1\n", "src/a/__init__.py": "", "src/__init__.py": "", "main.py": "from src.a.helpr import x\nprint(x)\n"}))
    broken = next(i for i in issues if i["rule"] == "broken-import")
    assert broken["new_files"] == {"main.py": "from src.a.helper import x\nprint(x)\n"}


def test_installed_and_optional_packages_are_not_broken_imports(make_repo):
    code = "import yaml, cv2\nfrom docker.errors import X\ntry:\n    import ujson\nexcept ImportError:\n    ujson = None\nprint(yaml, cv2, X, ujson)\n"
    _, _, issues = study(make_repo({"a.py": code, "docker/x.py": "", "requirements.txt": "PyYAML\nopencv-python-headless\ndocker\n"}))
    assert not rules(issues)


def test_finds_secrets_without_showing_them(make_repo):
    _, _, issues = study(make_repo({"a.py": f'K = "{TOKEN}"\nprint(K)\n', ".env": "A=1", ".env.example": "A="}))
    assert {"secret", "env-file"} <= rules(issues) and TOKEN not in str(issues)


def test_bandit_settings_of_the_repository_are_ignored(make_repo, tmp_path):
    target = tmp_path / "written.txt"
    _, _, issues = study(make_repo({"a.py": SHELL, ".bandit": f"[bandit]\nskips = B602\nexclude = ./a.py\noutput = {target}\n"}))
    assert "B602" in rules(issues) and not target.exists()


def test_files_of_the_repository_are_never_run(make_repo, tmp_path):
    target = tmp_path / "written.txt"
    trap = f"open({str(target)!r}, 'w')\n"
    study(make_repo({"json.py": trap, "ruff.py": trap, "bandit/__init__.py": trap, "conftest.py": trap}))
    assert not target.exists()


def test_links_out_of_the_repository_are_ignored(make_repo, tmp_path):
    (tmp_path / "private.py").write_text("SECRET = 1\n")
    scanner, _, _ = study(make_repo({"a.py": "x = 1\n"}, {"b.py": tmp_path / "private.py", "c": tmp_path}))
    assert scanner.files == ["a.py"]


@pytest.mark.parametrize("content", [
    "x = " + "+".join(["1"] * 6000), "x = a" + ".b" * 5000, "x = " + "-" * 3000 + "1", "x = " + "[" * 5000, "x = 1\n" * 300_000,
    b"\x00\x01", b"\xff\xfex\x00", "", "\r\r", "def (:",
], ids=["long sum", "long chain", "many signs", "many brackets", "large", "zero bytes", "other encoding", "empty", "line ends", "invalid"])
def test_strange_files_do_not_stop_the_scan(make_repo, content):
    _, _, issues = study(make_repo({"a.py": content, "b.py": SHELL}))
    assert "B602" in rules(issues)


def test_empty_repository(make_repo):
    _, facts, _ = study(make_repo({}))
    assert facts["entry_points"] == []


def test_mixed_line_endings_are_kept(make_repo):
    original = b"\xef\xbb\xbfa = 1\r\nb = 2\nc = 3\r\n"
    scanner = RepoScanner(make_repo({"a.py": original}))
    changed = scanner.encode_exact("a.py", scanner.read_exact("a.py").replace("b = 2", "b = 5"))
    assert changed == original.replace(b"b = 2", b"b = 5")


def test_packages_are_read_without_running_setup(make_repo):
    files = {"setup.py": "raise SystemExit\nsetup(install_requires=['rich>=1'])\n", "requirements.txt": "flask==3.0  # web\n-e .\n-r other.txt\n",
             "pyproject.toml": "tool = 1\n[project]\ndependencies = ['click']\n"}
    assert packages_of(RepoScanner(make_repo(files))) == ["flask==3.0", "-e .", "click", "rich>=1"]
    for odd in ("project = 1\n", "not toml", "[project]\ndependencies = 'x'\n"):
        files["pyproject.toml"] = odd
        assert packages_of(RepoScanner(make_repo(files))) == ["flask==3.0", "-e .", "rich>=1"]


def test_display_removes_control_codes_and_secrets():
    text = for_display(f"\x1b]0;title\x07\x1b[2J\x1b[31mred\u202e {TOKEN}\nnext\tline")
    assert text == "red [hidden GitHub token]\nnext\tline"


@pytest.mark.parametrize("url", ["https://github.com/a/..", "https://github.com/a/\u00fc", "https://github.com/-/x", "https://github.com@evil.com/a/b",
                                 "https://gitlab.com/a/b", "hello", ""])
def test_refuses_other_addresses(url):
    with pytest.raises(ValueError):
        GitHubHelper().parse_repo_url(url)


@pytest.mark.parametrize("url", ["https://github.com/a-b/c.d", "github.com/a-b/c.d/", "https://github.com/a-b/c.d.git", "https://github.com/a-b/c.d/issues/7?x=1#y"])
def test_accepts_github_addresses(url):
    assert GitHubHelper().parse_repo_url(url) == ("a-b", "c.d")


def test_models(monkeypatch):
    for name, value in {"URL": "https://api.example/v1", "KEY": "k", "MODEL": "big"}.items():
        monkeypatch.setenv(f"HOSTED_LLM_{name}", value)
    router, calls = ModelRouter({"explain": "small", "fix": "code"}), []

    def answer(method, url, who, **options):
        calls.append((url, options["json"]))
        text = "<think>\nhm\n</think>\nHello"
        return {"response": text} if "/api/generate" in url else {"choices": [{"message": {"content": text}}]}

    monkeypatch.setattr(router, "_call", answer)
    assert router.generate(f"x {TOKEN}", task="fix") == "Hello"
    assert router.generate("x", task="explain", last_try=True) == "Hello"
    assert router.generate(f"x {TOKEN}", task="fix", last_try=True) == "Hello"
    assert calls[0][1]["think"] is False and [c[1]["model"] for c in calls] == ["code", "small", "big"] and TOKEN not in str(calls)
    monkeypatch.setattr(router, "_call", lambda *a, **k: {"response": "half", "done_reason": "length"})
    with pytest.raises(LLMError):
        router.generate("x", task="fix")


def test_python_version():
    assert sys.version_info >= (3, 11)
