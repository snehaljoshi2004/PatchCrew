"""The web page: what the server answers, what it refuses, and the data behind the pictures"""

import io
import threading
import zipfile

import pytest
from conftest import FakeModel
from fastapi.testclient import TestClient

from crew import PatchCrew
from server import Desk, OnlyMe, create_app
from tools.repo_scanner import RepoScanner
from utils.llm import LLMError

HEADER = {"x-patchcrew": "1"}
MENU = {
    "main.py": 'print("1. Train it\\n2. Start the camera")\nchoice = input()\nif choice == "1":\n    import train\n'
               'elif choice == "2":\n    from camera import *\nelif choice == "3":\n    import other\n',
    "train.py": "from parts.jsn_helper import x\nprint(x)\n", "camera.py": "print('camera')\n", "other.py": "print('other')\n",
    "parts/json_helper.py": "x = 1\n", "alone.py": "def f():\n    return 1\n", "README.md": "# Menu\n",
}


@pytest.fixture
def web(make_repo, monkeypatch):
    """A page whose GitHub is a folder on this computer"""
    def make(files, *answers, can_push=False):
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        crew = PatchCrew()
        crew.llm = FakeModel(*answers or ["Does something."] * 20)
        crew.llm.check = lambda: None
        crew.github.get_repo_info = lambda owner, repo: {"name": f"{owner}/{repo}", "description": "", "clone_url": "", "can_push": can_push}
        crew.github.get_open_issues = lambda *_: [{"number": 7, "title": "Dark mode", "body": "Please", "state": "open"}]
        crew.github.clone_repo = lambda *_: make_repo(files)
        crew.github.delete_repo = lambda _: None
        crew.token = "x" if can_push else None
        crew.github.check_token = lambda: "me"
        desk = Desk(crew)
        client = TestClient(create_app(OnlyMe(desk)), base_url="http://localhost", headers=HEADER)

        def run(path, **body):
            answer = client.post(f"/api/{path}", json=body)
            if answer.status_code == 200 and desk.thread:
                desk.thread.join(timeout=120)
            return client.get("/api/state").json() if answer.status_code == 200 else answer.json()
        return client, desk, run
    return make


def test_menu_choices_become_labels(make_repo):
    scanner = RepoScanner(make_repo(MENU))
    assert scanner.python["main.py"]["uses_when"] == {
        "train.py": "Choose 1: Train it", "camera.py": "Choose 2: Start the camera", "other.py": "When choice is 3"}


def test_whole_way_from_link_to_files(web):
    client, _, run = web(MENU)
    state = run("open", url="github.com/me/menu")
    assert state["job"]["error"] is None and state["job"]["steps"]
    files = {f["path"]: f for f in state["project"]["files"]}
    assert state["project"]["start"] == "main.py"
    assert files["train.py"]["broken"] and files["train.py"]["uses"] == [{"path": "parts/json_helper.py", "missing": "parts.jsn_helper", "when": None}]
    assert files["alone.py"]["usedBy"] == [] and files["README.md"]["label"] == "Read this first"

    major = state["project"]["groups"][0]["items"]
    assert major[0]["id"] == "p0"
    state = run("fix", ids=["p0"])
    assert state["fix"]["fixed"] and state["fix"]["files"][0]["content"] == "from parts.json_helper import x\nprint(x)\n"
    assert [r["kind"] for r in state["fix"]["files"][0]["rows"]] == ["gap", "old", "new", "same"]
    archive = zipfile.ZipFile(io.BytesIO(client.get("/api/download").content))
    assert archive.namelist() == ["train.py"]


def test_errors_are_explained(web, monkeypatch):
    client, desk, run = web(MENU)
    assert run("open", url="hello")["job"]["error"]["message"].startswith("This is not a GitHub repository URL")
    run("open", url="github.com/me/menu")
    assert run("open", url="nonsense")["project"]["name"] == "me/menu"  # a typing mistake keeps the open project
    monkeypatch.setattr("crew.Sandbox.check", lambda: None)
    desk.crew.llm.answers = ["FEATURE"]
    assert run("fix", ids=["g7"])["job"]["error"]["kind"] == "not-a-bug"
    assert run("fix", ids=["p99"])["error"]["kind"] == "refused"
    assert client.get("/api/download").status_code == 409
    assert client.post("/api/fix", json={"ids": []}).status_code == 422

    def broken():
        raise LLMError("Ollama cannot be reached")
    desk.crew.check_setup = broken
    assert run("open", url="github.com/me/menu")["job"]["error"]["kind"] == "ai"


def test_only_one_job_and_it_can_be_stopped(web):
    client, desk, run = web(MENU)
    waiting, go_on = threading.Event(), threading.Event()

    def slow(*_, **__):
        waiting.set()
        go_on.wait(20)
        return "Text."
    desk.crew.llm.generate = slow
    client.post("/api/open", json={"url": "github.com/me/menu"})
    assert waiting.wait(20)
    assert client.post("/api/open", json={"url": "github.com/me/menu"}).status_code == 409
    client.post("/api/stop", json={})
    go_on.set()
    desk.thread.join(20)
    state = client.get("/api/state").json()
    assert state["job"]["stopped"] and state["job"]["error"] is None and state["project"] is None
    assert desk.crew.repo_path is None
    desk.crew.llm.generate = lambda *_, **__: "Text."
    assert run("open", url="github.com/me/menu")["project"]  # works again after stopping


def test_pull_request_needs_permission_and_opens_once(web):
    _, _, run = web(MENU)
    run("open", url="github.com/me/menu")
    run("fix", ids=["p0"])
    assert run("pull-request")["error"]["title"] == "No permission for this project"

    _, desk, run = web(MENU, can_push=True)
    desk.crew.open_pull_request = lambda _: "https://github.com/me/menu/pull/1"
    run("open", url="github.com/me/menu")
    assert run("pull-request")["error"]["title"] == "There is no patch yet"
    run("fix", ids=["p0"])
    assert run("pull-request")["fix"]["pullRequest"].endswith("/pull/1")
    assert run("pull-request")["error"]["title"] == "The pull request is already open"


def test_other_web_pages_cannot_use_it(web):
    client, _, _ = web(MENU)
    assert client.post("/api/open", json={"url": "github.com/me/menu"}, headers={"x-patchcrew": ""}).status_code == 403
    assert client.get("/api/state", headers={"host": "evil.example"}).status_code == 400
    assert "frame-ancestors 'none'" in client.get("/api/state").headers["content-security-policy"]


def test_secrets_and_hidden_characters_never_reach_the_page(web):
    token = "ghp_" + "aB3dE5gH7jK9mN1pQ3sT5vW7yZ9bC1dF3hJ5"
    client, _, run = web({"main.py": f'"""Shows \u202e{token} here"""\nKEY = "{token}"\nprint(KEY)\n', "README.md": "x"})
    run("open", url="github.com/me/menu")
    text = client.get("/api/state").text
    assert token not in text and "\u202e" not in text
