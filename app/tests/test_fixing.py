"""Fixing problems, testing the fixes, and handing them to the user"""

import base64
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import github
import pytest
from conftest import FakeModel

import benchmark
import crew as crew_module
import main
import utils.github_helper as github_helper
from agents.coder import CoderAgent, EditError
from crew import PatchCrew
from graph.fix_graph import ChangedCopy, Fixer
from tools.issue_scanner import IssueScanner
from tools.repo_scanner import RepoScanner
from tools.sandbox import Sandbox, SandboxError

SHELL = "import subprocess\n\n\ndef run(command):\n" + "".join(f"    print({n})\n" for n in range(8)) + "    return subprocess.run(command, shell=True)\n"


def edit(old, new):
    return f"<<<<<<< SEARCH\n{old}\n=======\n{new}\n>>>>>>> REPLACE"


GOOD = edit("    return subprocess.run(command, shell=True)", "    return subprocess.run(command)")


def make_crew(folder, *answers, reported=()):
    """A crew that has already opened a repository"""
    crew = PatchCrew(log=lambda text: None)
    crew.llm = FakeModel(*answers)
    scanner = RepoScanner(folder)
    issues = IssueScanner(scanner).find(scanner.scan())
    crew.info = {"name": "me/project", "can_push": True}
    crew.repo_path = folder
    crew.fixer = Fixer(crew.llm, scanner, issues, Sandbox([]), crew.log)
    return crew, [i for i in issues if i["severity"] != "low"]


# ---------- Applying answers ----------

def test_edit_restores_lost_indentation():
    assert CoderAgent.apply("def f():\n    if x:\n        y = 1\n", edit("if x:\n    y = 1", "if x:\n    y = 2")) == "def f():\n    if x:\n        y = 2\n"


@pytest.mark.parametrize("answer", ["no block", edit("not there", "x"), edit("a = 1", "x"), edit("", "x")])
def test_bad_edits_are_refused(answer):
    with pytest.raises(EditError):
        CoderAgent.apply("a = 1\na = 1\n", answer)


# ---------- Accepting and refusing fixes ----------

@pytest.mark.parametrize("bad", [
    edit("    return subprocess.run(command, shell=True)", "    return subprocess.run(command, shell=True)  # nosec"),
    edit(SHELL.split("command):\n")[1].rstrip(), "    return None"),
    edit("def run(command):", "def other(command):"),
    edit("    return subprocess.run(command, shell=True)", "    return ("),
    edit("    return subprocess.run(command, shell=True)", "    return undefined_name"),
])
def test_fake_fixes_are_refused_and_tried_again(make_repo, bad):
    crew, issues = make_crew(make_repo({"a.py": SHELL}), bad, GOOD)
    result = crew.fix([issues[0]])
    assert result["fixed"] and "shell=True" not in result["files"]["a.py"] and "not accepted" in crew.llm.prompts[1]


def test_gives_up_after_three_tries(make_repo):
    crew, issues = make_crew(make_repo({"a.py": SHELL}), "a", "b", "c")
    result = crew.fix([issues[0]])
    assert not result["fixed"] and result["files"] == {} and len(crew.llm.prompts) == 3


def test_new_powerful_code_is_reported(make_repo):
    answer = edit("    return subprocess.run(command, shell=True)", "    exec('print(1)')\n    return subprocess.run(command)")
    crew, issues = make_crew(make_repo({"a.py": SHELL}), *[answer] * 3)
    result = crew.fix([issues[0]])
    assert not result["fixed"] or any("exec" in w for w in result["warnings"])


def test_writing_never_follows_links(make_repo, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    scanner = RepoScanner(make_repo({"a.py": "x = 1\n"}, {"tests": outside}))
    with ChangedCopy(scanner, {"tests/test_issue_1.py": "x"}):
        assert not list(outside.iterdir())
    with pytest.raises(ValueError), ChangedCopy(scanner, {"../evil.py": "x"}):
        pass


def test_several_fixes_in_one_file_are_combined(make_repo):
    files = {"models.py": "class A:\n    pass\n\n\nclass B:\n    pass\n\n\nclass C:\n    pass\n", "m.py": "from models import C\nprint(C, A, B)\n"}
    crew, issues = make_crew(make_repo(files))
    result = crew.fix(issues)
    assert result["files"]["m.py"].count("import") == 3 and len(result["solved"]) == 2 and crew.llm.prompts == []


def test_small_things_keep_imports_that_others_need(make_repo):
    files = {"a.py": "import os\nimport sys\nprint(1)\n", "b.py": "import json\nX = 1\n", "c.py": "from b import json, X\nprint(json, X)\n",
             "d.py": "import re\nY = 1\n", "e.py": "from d import *\nprint(Y)\n"}
    crew, _ = make_crew(make_repo(files))
    assert list(crew.tidy_problem()["new_files"]) == ["a.py"]
    result = crew.fix([crew.tidy_problem()])
    assert result["files"] == {"a.py": "print(1)\n"}


def test_small_things_do_not_undo_other_fixes(make_repo):
    crew, issues = make_crew(make_repo({"a.py": "import os\n" + SHELL}), GOOD)
    result = crew.fix(main.choose("all small", {"1": issues[0]}, crew))
    assert "shell=True" not in result["files"]["a.py"] and "import os" not in result["files"]["a.py"] and len(result["solved"]) == 2


def test_choosing_problems(make_repo):
    crew, _ = make_crew(make_repo({"a.py": "print(1)\n"}))
    first, second, bug = {"rule": "x"}, {"rule": "secret"}, {"number": 7}
    found = {"1": first, "2": second, "#7": bug}
    assert main.choose("1, #7", found, crew) == [first, bug] and main.choose("7", found, crew) == [bug] and main.choose("all", found, crew) == [first]
    for answer in ("9", "1 9", "small", "1;2"):
        with pytest.raises(ValueError):
            main.choose(answer, found, crew)


def test_questions_are_not_treated_as_bugs(make_repo, docker):
    crew, _ = make_crew(make_repo({"a.py": "x = 1\n"}), "QUESTION")
    with pytest.raises(crew_module.NotABug):
        crew.fix([{"number": 3, "title": "How do I use this?", "body": ""}])


# ---------- Docker ----------

def test_reported_bug_from_test_to_fix(make_repo, docker):
    test = "```python\nfrom calc import average\n\n\ndef test_empty():\n    assert average([]) == {}\n```"
    answers = ["BUG", "```python\nimport calc\n\n\ndef test_a():\n    assert calc.average([2]) == 2\n```", test.format(0),
               edit("    return sum(x) / len(x)", "    return 0"), edit("    return sum(x) / len(x)", "    return sum(x) / len(x) if x else 0")]
    folder = make_repo({"calc.py": "def average(x):\n    return sum(x) / len(x)\n", "test_calc.py": "from calc import average\n\n\ndef test_average():\n    assert average([1, 3]) == 2\n"})
    crew, _ = make_crew(folder, *answers)
    result = crew.fix([{"number": 7, "title": "average([]) crashes", "body": "average should return 0"}])
    crew.fixer.sandbox.close()
    assert result["fixed"], result
    assert set(result["files"]) == {"calc.py", "test_issue_7.py"} and "if x else 0" in result["files"]["calc.py"] and len(result["proof"]) == 4
    assert "test_average" in crew.llm.prompts[-1]  # the project's own test refused the first fix
    assert not (Path(folder) / "test_issue_7.py").exists()


MEDIAN = {"calc.py": "def middle(x):\n    return sorted(x)[len(x) // 2]\n"}
MEDIAN_ISSUE = {"number": 9, "title": "middle([]) raises IndexError", "body": "Expected a clear error (like ValueError) or a documented result."}
RAISES = "import pytest\nfrom calc import middle\n\n\ndef test_error():\n    with pytest.raises(ValueError):\n        middle([])\n"
RETURNS = "\n\n@pytest.mark.parametrize('x', [[], ()])\ndef test_result(x):\n    assert middle(x) is None\n"
KEEPS = "\n\ndef test_normal():\n    assert middle([1, 2, 3]) == 2\n"
FIX = edit("    return sorted(x)", "    if not x:\n        raise ValueError('empty')\n    return sorted(x)").replace("sorted(x)\n=", "sorted(x)[len(x) // 2]\n=").replace("sorted(x)\n>", "sorted(x)[len(x) // 2]\n>")


def test_tests_that_contradict_each_other(make_repo, docker):
    crew, _ = make_crew(make_repo(MEDIAN), "BUG", RAISES + RETURNS + KEEPS, FIX)
    result = crew.fix([MEDIAN_ISSUE])
    crew.fixer.sandbox.close()
    assert result["fixed"], result
    test = result["files"]["test_issue_9.py" if "test_issue_9.py" in result["files"] else "tests/test_issue_9.py"]
    assert "test_error" in test and "test_normal" in test and "test_result" not in test and "parametrize" not in test


@pytest.mark.parametrize("second_test, fixed", [(RAISES, True), (RAISES.replace("ValueError", "KeyError"), False)])
def test_a_wrong_test_is_replaced_once(make_repo, docker, second_test, fixed):
    wrong = "from calc import middle\n\n\ndef test_wrong():\n    assert middle([]) == 'x'\n"
    crew, _ = make_crew(make_repo(MEDIAN), "BUG", wrong, FIX, FIX, FIX, second_test, FIX, FIX, FIX)
    result = crew.fix([MEDIAN_ISSUE])
    crew.fixer.sandbox.close()
    assert result["fixed"] is fixed and "asks for the wrong result" in crew.llm.prompts[5]
    assert len(crew.llm.prompts) == (7 if fixed else 9)


def test_tests_are_locked_in(make_repo, docker, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "private-value")
    code = '''import os, socket, pytest


def test_internet():
    with pytest.raises(OSError):
        socket.create_connection(("1.1.1.1", 80), 2)


@pytest.mark.parametrize("path", ["/src/x", "/deps/x", "/etc/x"])
def test_write(path):
    with pytest.raises(OSError):
        open(path, "w")


def test_user():
    assert os.getuid() == 1000 and "GITHUB_TOKEN" not in os.environ and "private-value" not in str(os.environ)
'''
    sandbox = Sandbox(["-e .", "https://evil.example/x.zip", "--index-url=x"])
    assert sandbox.packages == [] and len(sandbox.skipped) == 3
    result = sandbox.run_tests(make_repo({"test_a.py": code}), [], "")
    sandbox.close()
    assert result["passed"], result["output"]


def test_endless_tests_are_stopped(make_repo, docker, monkeypatch):
    monkeypatch.setattr("tools.sandbox.TEST_MINUTES", 0.05)
    sandbox = Sandbox([])
    result = sandbox.run_tests(make_repo({"test_a.py": "def test_a():\n    while True:\n        pass\n"}), [], "")
    sandbox.close()
    assert result["timed_out"]


def test_failed_preparation_is_not_repeated(monkeypatch):
    runs = []
    monkeypatch.setattr(Sandbox, "check", staticmethod(lambda: None))
    monkeypatch.setattr(Sandbox, "_run", staticmethod(lambda *a: runs.append(1) or {"code": 1, "output": "x"}))
    sandbox = Sandbox([])
    for _ in range(3):
        with pytest.raises(SandboxError):
            sandbox.prepare()
    assert len(runs) == 1


def test_benchmark_bugs_are_real(docker):
    sandbox = Sandbox([])
    solved = benchmark.solved_by({name: bug[0] for name, bug in benchmark.BUGS.items()}, sandbox)
    sandbox.close()
    assert solved == []


def test_benchmark_keeps_results_when_a_model_fails(docker, monkeypatch, capsys):
    def load(router, task):
        if router.models[task] == "broken":
            raise benchmark.LLMError("not enough memory")

    monkeypatch.setattr(benchmark.ModelRouter, "check", lambda self: None)
    monkeypatch.setattr(benchmark.ModelRouter, "load", load)
    monkeypatch.setattr(benchmark.ModelRouter, "generate", lambda self, prompt, **o: edit("    return age > 18", "    return age >= 18"))
    benchmark.main(["broken", "good"])
    table = capsys.readouterr().out
    assert "| broken | did not run: not enough memory" in table and "| good | 1 of 10 | 9 |" in table


# ---------- Saving and pull requests ----------

class FakeGitHub(BaseHTTPRequestHandler):
    """The parts of GitHub's API that a pull request needs"""
    calls, branches, refuse = [], set(), None

    def log_message(self, *_):
        pass

    def reply(self, status, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = f"http://127.0.0.1:{self.server.server_port}{self.path}"
        if "/git/commits/" in self.path:
            return self.reply(200, {"sha": "start", "url": url, "tree": {"sha": "tree", "url": url}})
        self.reply(200, {"full_name": "me/project", "default_branch": "main", "url": url})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        kind = self.path.rsplit("/", 1)[1]
        self.calls.append((kind, body))
        url = f"http://127.0.0.1:{self.server.server_port}{self.path}/x"
        if self.refuse == kind:
            return self.reply(403, {"message": "Resource not accessible by personal access token"})
        if kind == "refs":
            if body["ref"] in self.branches:
                return self.reply(422, {"message": "Reference already exists"})
            self.branches.add(body["ref"])
        self.reply(201, {"sha": "new", "url": url, "ref": body.get("ref", ""), "tree": [], "html_url": "https://github.com/me/project/pull/1"})

    def do_DELETE(self):
        self.branches.clear()
        self.reply(204)


@pytest.fixture
def fake_github(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGitHub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    FakeGitHub.calls, FakeGitHub.branches, FakeGitHub.refuse = [], set(), None
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    real = github.Github
    monkeypatch.setattr(github_helper, "Github", lambda **o: real(base_url=f"http://127.0.0.1:{server.server_port}", **o))
    yield FakeGitHub
    server.shutdown()


@pytest.fixture
def fixed(make_repo, fake_github):
    folder = make_repo({"a/helper.py": "x = 1\n", "a/__init__.py": "", "m.py": b"from a.helpr import x\r\nprint(x)\r\n"})
    os.system(f'git -C "{folder}" -c user.name=a -c user.email=a@b.c commit -qm "start"')
    crew, issues = make_crew(folder)
    issues[0]["detail"] = "ask @someone about #12"
    return crew, crew.fix([issues[0]])


def test_pull_request(fixed, fake_github):
    crew, result = fixed
    assert crew.open_pull_request(result).endswith("/pull/1")
    kinds = dict(fake_github.calls)
    assert base64.b64decode(kinds["blobs"]["content"]) == b"from a.helper import x\r\nprint(x)\r\n"
    assert kinds["refs"]["ref"].startswith("refs/heads/patchcrew/") and kinds["pulls"]["base"] == "main"
    assert "@someone" not in kinds["pulls"]["body"] and "#12" not in kinds["pulls"]["body"]
    with pytest.raises(github_helper.GitHubError, match="already exists"):
        crew.open_pull_request(result)


@pytest.mark.parametrize("step", ["blobs", "refs", "pulls"])
def test_pull_request_without_permission_leaves_nothing_behind(fixed, fake_github, step):
    fake_github.refuse = step
    with pytest.raises(github_helper.GitHubError, match="token may not change"):
        fixed[0].open_pull_request(fixed[1])
    assert not fake_github.branches


def test_saving(fixed, tmp_path, monkeypatch):
    crew, result = fixed
    monkeypatch.setattr(crew_module, "SAVED_FIXES", tmp_path / "fixes")
    folder = Path(crew.save_fix(result))
    assert (folder / "m.py").read_bytes() == b"from a.helper import x\r\nprint(x)\r\n"
    result["files"] = {"../../evil.py": "x"}
    with pytest.raises(ValueError):
        crew.save_fix(result)


def test_offline_gives_a_clear_message():
    helper = github_helper.GitHubHelper()
    helper.github = github.Github(base_url="http://127.0.0.1:1", retry=0)
    with pytest.raises(github_helper.GitHubError, match="internet"):
        helper.get_repo_info("a", "b")
