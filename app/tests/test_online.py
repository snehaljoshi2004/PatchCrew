"""The online version: separate visitors, few requests to the AI, and nothing that a stranger may not do"""

import threading

import pytest
from fastapi.testclient import TestClient
from test_web import HEADER, MENU

import crew
import server
import tools.sandbox
import utils.github_helper
import utils.llm
import utils.web_view
from utils.github_helper import GitHubError, GitHubHelper
from utils.llm import LLMError, ModelRouter


class Answer:
    def __init__(self, text="", status=200, headers=None):
        self.status_code, self.ok, self.headers, self.text = status, status < 400, headers or {}, text
        self.json = lambda: {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]} if self.ok else {"error": {"message": text}}


@pytest.fixture
def ai(monkeypatch):
    """Online mode with a hosted model. `ai.reply` decides what it answers, `ai.asked` remembers the questions."""
    for module in (crew, server, tools.sandbox, utils.github_helper, utils.llm, utils.web_view):
        monkeypatch.setattr(module, "ONLINE", True)
    for name, value in (("URL", "https://ai.example/v1"), ("KEY", "k"), ("MODEL", "gpt-oss-120b")):
        monkeypatch.setenv(f"HOSTED_LLM_{name}", value)
    monkeypatch.setattr(utils.llm, "_answers", type(utils.llm._answers)())
    monkeypatch.setattr(utils.llm.time, "sleep", lambda _: None)

    class Service:
        asked = []

        @staticmethod
        def reply(prompt):
            return Answer("main.py | Shows a menu with three choices. | Shows a menu\n- `camera.py` | Prints the word camera. | Prints a word\nother.py | Prints the word other. | Load, Print\nnonsense")

    def request(method, url, **options):
        assert url == "https://ai.example/v1/chat/completions"  # Ollama is never asked
        Service.asked.append(options["json"]["messages"][0]["content"])
        return Service.reply(Service.asked[-1])
    Service.asked = []
    monkeypatch.setattr(utils.llm.requests, "request", request)
    return Service


@pytest.fixture
def site(ai, make_repo, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "the-owners-token")

    def make_desk():
        desk = server.Desk()
        hub = desk.crew.github
        hub.check_token = lambda: "owner"
        hub.get_repo_info = lambda owner, repo: {"name": f"{owner}/{repo}", "description": "A small menu", "clone_url": "", "can_push": True}
        hub.get_open_issues = lambda *_: [{"number": 7, "title": "It crashes", "body": "", "state": "open"}]
        hub.clone_repo = lambda *_: make_repo(MENU)
        hub.delete_repo = lambda _: None
        return desk
    visitors = server.Visitors(make_desk)
    app = server.create_app(visitors)

    def visitor():
        client = TestClient(app, base_url="http://patchcrew.example", headers=HEADER)

        def run(path, **body):
            answer = client.post(f"/api/{path}", json=body)
            for desk in list(visitors.desks.values()):
                if desk.thread:
                    desk.thread.join(60)
            return client.get("/api/state").json() if answer.status_code == 200 else answer.json()
        return client, run
    return visitors, visitor


def test_one_project_needs_few_requests(ai, site):
    _, visitor = site
    _, run = visitor()
    project = run("open", url="github.com/me/menu")["project"]
    files = {f["path"]: f for f in project["files"]}
    assert len(ai.asked) <= 3
    assert files["main.py"]["note"] == "Shows a menu with three choices." and files["camera.py"]["label"] == "Prints a word"
    assert files["other.py"]["label"] == "Prints the word other"  # a list of words says too little
    assert "No other file uses these files: alone.py." in ai.asked[-1]
    before = len(ai.asked)
    run("open", url="github.com/me/menu")
    assert len(ai.asked) == before  # the same questions are not asked twice


def test_works_when_the_ai_has_nothing_left(ai, site):
    ai.reply = lambda _: Answer("limit", 429, {"retry-after": "3600"})
    _, visitor = site
    _, run = visitor()
    state = run("open", url="github.com/me/menu")
    assert state["job"]["error"] is None and state["project"]["overview"] == "A small menu"
    assert state["project"]["groups"][0]["count"] == 1
    assert run("fix", ids=["p0"])["fix"]["fixed"]  # the exact fix is known without AI


def test_waits_shortly_when_the_ai_asks_for_it(ai):
    answers = [Answer("slow down", 429, {"retry-after": "2"}), Answer("Fine")]
    ai.reply = lambda _: answers.pop(0)
    assert ModelRouter().generate("Hi", task="explain") == "Fine"
    ai.reply = lambda _: Answer("limit", 429)
    with pytest.raises(LLMError, match="no requests left"):
        ModelRouter().generate("Hello", task="explain")


def test_visitors_do_not_see_each_other(site):
    visitors, visitor = site
    anna, anna_run = visitor()
    ben, _ = visitor()
    assert anna_run("open", url="github.com/me/menu")["project"]
    assert ben.get("/api/state").json()["project"] is None
    assert ben.post("/api/fix", json={"ids": ["p0"]}).status_code == 409
    assert ben.get("/api/download").status_code == 409
    ben.cookies.set("visitor", "x" * 43)
    assert ben.get("/api/state").json()["project"] is None
    assert "HttpOnly" in visitor()[0].post("/api/open", json={"url": "x"}).headers["set-cookie"]


def test_no_running_code_no_token_no_pull_request(site):
    _, visitor = site
    _, run = visitor()
    state = run("open", url="github.com/me/menu")
    reported = next(g for g in state["project"]["groups"] if g["name"] == "Reported on GitHub")
    assert "own computer" in reported["items"][0]["whyNot"]
    assert run("fix", ids=["g7"])["job"]["error"]["title"] == "Only on your own computer"
    assert run("fix", ids=["p0"])["fix"]["canPullRequest"] is False
    assert run("pull-request")["error"]["title"] == "No permission for this project"


def test_private_projects_stay_private(ai):
    hub = GitHubHelper("the-owners-token")

    class Private:
        full_name, description, clone_url, private, size, permissions, archived = "me/secret", "", "", True, 1, None, False
    hub.github.get_repo = lambda _: Private
    with pytest.raises(GitHubError, match="does not exist, or it is private"):
        hub.get_repo_info("me", "secret")


def test_only_a_few_visitors_and_one_check_at_a_time(site, monkeypatch):
    monkeypatch.setattr(server, "MAX_VISITORS", 2)
    visitors, visitor = site
    clients = [visitor()[0] for _ in range(3)]
    server.one_at_a_time.acquire()
    try:
        for client in clients[:2]:
            assert client.post("/api/open", json={"url": "github.com/me/menu"}).status_code == 200
        assert clients[2].post("/api/open", json={"url": "github.com/me/menu"}).json()["error"]["title"] == "PatchCrew is very busy"
        threading.Event().wait(0.3)
        assert "Waiting until" in clients[0].get("/api/state").json()["job"]["steps"][0]
        clients[1].post("/api/stop", json={})
        list(visitors.desks.values())[1].thread.join(5)
        assert clients[1].get("/api/state").json()["job"]["stopped"]
    finally:
        server.one_at_a_time.release()
    list(visitors.desks.values())[0].thread.join(60)
    assert clients[0].get("/api/state").json()["project"]
    assert clients[2].post("/api/open", json={"url": "github.com/me/menu"}).status_code == 200  # takes the oldest free place
    assert len(visitors.desks) == 2
