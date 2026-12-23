"""The web page of PatchCrew. Start it with: python server.py

Normally it is for one person on their own computer, and only answers to this computer. With PATCHCREW_ONLINE=1,
as in the Dockerfile, it serves many visitors: each has their own project, and none can run code or use the token."""

import io
import mimetypes
import os
import secrets
import sys
import threading
import time
import traceback
import webbrowser
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable, Dict, List, Optional

if sys.version_info < (3, 11):  # before the other imports, which need it
    sys.exit("PatchCrew needs Python 3.11 or newer")

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from agents.reviewer import serious_issues
from crew import CREW_ERRORS, NOT_FIXABLE, NotABug, PatchCrew
from tools.sandbox import SandboxError
from utils.github_helper import GitHubError
from utils.llm import ONLINE, LLMError
from utils.safe_text import for_display
from utils.web_view import fix_view, project_view

# Windows can have wrong types in its registry, and then the browser refuses to load the page
for ending, type_ in ((".js", "text/javascript"), (".css", "text/css"), (".woff2", "font/woff2")):
    mimetypes.add_type(type_, ending)

PORT = int(os.getenv("PORT", "8000"))
MAX_VISITORS = 10         # who can have a project open at the same time
FORGET_AFTER = 30 * 60    # seconds without a request
one_at_a_time = threading.Semaphore(1)  # a small server cannot check two projects at once
PAGE = Path(__file__).parent / "web" / "dist"


class Stopped(Exception):
    """Raised inside a job when the user stops it"""


class Refused(Exception):
    """A request that cannot be done now. The page shows the text in a pop-up."""

    def __init__(self, title: str, message: str):
        super().__init__(message)
        self.title = title


def explain(error: Exception) -> Dict:
    """An error as the page shows it: what kind, a title and what to do"""
    titles = [(NotABug, "not-a-bug", "This may not be a bug"), 
              (SandboxError, "docker", "Only on your own computer" if ONLINE else "Docker is not ready"),
              (LLMError, "ai", "The AI does not answer" if ONLINE else "The local AI is not ready"), (GitHubError, "github", "This did not work on GitHub")]
    if isinstance(error, Refused):
        return {"kind": "refused", "title": error.title, "message": str(error)}
    for type_, kind, title in titles:
        if isinstance(error, type_):
            return {"kind": kind, "title": title, "message": for_display(str(error))}
    if isinstance(error, CREW_ERRORS):
        return {"kind": "other", "title": "This did not work", "message": for_display(str(error))}
    traceback.print_exception(error)
    return {"kind": "unexpected", "title": "Something went wrong", "message": "This is a mistake in PatchCrew. "
            + ("Try another project." if ONLINE else "The black window where you started it shows the details.")}


class Desk:
    """Holds the project that is open and does one job at a time in the background"""

    def __init__(self, crew: Optional[PatchCrew] = None):
        self.crew = crew or PatchCrew()
        self.crew.log = self._log
        self.lock = threading.Lock()
        self.thread: Optional[threading.Thread] = None
        self.stop = threading.Event()
        self.job: Optional[Dict] = None
        self.number = 0
        self.last_used = time.monotonic()
        self._forget()

    def _forget(self) -> None:
        self.project: Optional[Dict] = None
        self.fix: Optional[Dict] = None
        self.result: Optional[Dict] = None        # the fix as the crew made it
        self.problems: Dict[str, Dict] = {}
        self.patched: Dict[str, str] = {}         # changed file: the fix that changed it

    def _log(self, text: str) -> None:
        if self.stop.is_set():  # every step starts with a message, so this is a safe moment to stop
            raise Stopped
        if self.job:
            self.job["steps"].append(for_display(text))

    def start(self, kind: str, work: Callable[[], None]) -> Dict:
        with self.lock:
            if self.job and self.job["running"]:
                raise Refused("PatchCrew is still busy", "Wait until the current work is done, or stop it first.")
            self.number += 1
            self.stop.clear()
            job = self.job = {"id": self.number, "kind": kind, "running": True, "stopped": False, "steps": [], "error": None}

            def run() -> None:
                turn = False
                try:
                    turn = self._wait_for_turn()
                    work()
                except Stopped:
                    job["stopped"] = True
                except Exception as error:
                    job["error"] = explain(error)
                finally:
                    if turn:
                        one_at_a_time.release()
                    job["running"] = False

            self.thread = threading.Thread(target=run, daemon=True)
            self.thread.start()
            return job

    def _wait_for_turn(self) -> bool:
        if not one_at_a_time.acquire(blocking=False):
            self._log("Waiting until the project of another visitor is done")
            while not one_at_a_time.acquire(timeout=1):
                if self.stop.is_set():
                    raise Stopped
        return True

    # ---------- Jobs ----------

    def open(self, url: str) -> None:
        self.crew.github.parse_repo_url(url)  # a typing mistake must not close the project that is open
        self._log("Checking the link" if ONLINE else "Checking the local AI and GitHub")
        self.crew.check_setup()
        self._forget()
        try:
            result = self.crew.open(url)
            problems = {f"p{n}": issue for n, issue in enumerate(serious_issues(result["issues"]))}
            if tidy := self.crew.tidy_problem():
                problems["tidy"] = tidy
            for issue in [result["issue"]] if result["kind"] == "issue" else result["reported"]:
                problems[f"g{issue['number']}"] = issue
            self.problems = problems
            self.project = project_view(result, problems, NOT_FIXABLE)
        except BaseException:
            self._forget()
            self._clean_up()
            raise

    def repair(self, ids: List[str], force: bool) -> None:
        self.fix = self.result = None
        problems = [self.problems[i] for i in ids]
        result = self.crew.fix(problems, force)
        name = ", ".join(p["title"] for p in problems)
        overlaps = [f for f in result["files"] if self.patched.get(f, name) != name]
        self.patched |= {f: name for f in result["files"]}
        self.result = result
        fixer = self.crew.fixer
        self.fix = fix_view(result, fixer.diff, fixer.scanner.files, overlaps, self.crew.can_open_pull_request())

    def pull_request(self) -> None:
        self.fix["pullRequest"] = self.crew.open_pull_request(self.result)

    # ---------- Everything else ----------

    def need_fix(self) -> Dict:
        if not self.result or not self.result["fixed"]:
            raise Refused("There is no patch yet", "Choose a problem and patch it first.")
        return self.result

    def _clean_up(self) -> None:
        try:
            self.crew.close()
        except OSError as error:
            print(f"Could not delete the downloaded project: {error}")

    def close(self) -> None:
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=10)
        self._clean_up()


class Visitors:
    """Online, everybody gets a desk of their own, which a cookie leads back to"""

    def __init__(self, make_desk: Callable[[], Desk] = Desk):
        self.make_desk = make_desk
        self.desks: Dict[str, Desk] = {}
        self.lock = threading.Lock()

    def find(self, visitor: str) -> Optional[Desk]:
        desk = self.desks.get(visitor)
        if desk:
            desk.last_used = time.monotonic()
        return desk

    def welcome(self, visitor: str) -> Desk:
        with self.lock:
            if desk := self.find(visitor):
                return desk
            free = sorted((k for k, d in self.desks.items() if not (d.job and d.job["running"])), key=lambda k: self.desks[k].last_used)
            for old in free:
                unused = time.monotonic() - self.desks[old].last_used > FORGET_AFTER
                if unused or (len(self.desks) >= MAX_VISITORS and old == free[0]):
                    self.desks.pop(old).close()
            if len(self.desks) >= MAX_VISITORS:
                raise Refused("PatchCrew is very busy", "Many people are using it right now. Try again in a few minutes.")
            self.desks[visitor] = self.make_desk()
            return self.desks[visitor]

    def close(self) -> None:
        for desk in self.desks.values():
            desk.close()


class OnlyMe(Visitors):
    """On your own computer there is one desk, also in another window or after a restart of the browser"""

    def __init__(self, desk: Desk):
        super().__init__()
        self.desks = {"me": desk}

    def find(self, visitor: str) -> Desk:
        return self.desks["me"]

    welcome = find


class OpenRequest(BaseModel):
    url: str = Field(max_length=500)


class FixRequest(BaseModel):
    ids: List[str] = Field(min_length=1, max_length=200)
    force: bool = False


def create_app(visitors: Visitors) -> FastAPI:
    @asynccontextmanager
    async def life(_: FastAPI):
        yield
        visitors.close()

    app = FastAPI(lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def protect(request: Request, answer):
        # Another web page in the same browser cannot send this header, so it cannot start anything here
        if request.method != "GET" and request.headers.get("x-patchcrew") != "1":
            return JSONResponse({"error": {"kind": "refused", "title": "Not allowed", "message": "Use the PatchCrew page."}}, 403)
        known = request.cookies.get("visitor", "")
        request.state.visitor = known if len(known) == 43 else secrets.token_urlsafe(32)
        response = await answer(request)
        if ONLINE and known != request.state.visitor and request.method == "POST":
            response.set_cookie("visitor", request.state.visitor, httponly=True, samesite="strict",
                                secure=request.headers.get("x-forwarded-proto") == "https")
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    # Added last, so it is asked first: on your own computer, other names for it are refused
    if not ONLINE:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    def desk_of(request: Request) -> Desk:
        desk = visitors.find(request.state.visitor)
        if not desk:
            raise Refused("Your project is no longer open", "It is closed after a while without use. Check it again.")
        return desk

    @app.exception_handler(Refused)
    async def refused(_: Request, error: Refused):
        return JSONResponse({"error": explain(error)}, 409)

    @app.exception_handler(RequestValidationError)
    async def not_valid(_: Request, __: RequestValidationError):
        return JSONResponse({"error": {"kind": "refused", "title": "This did not work", "message": "The page sent something unexpected. Reload it."}}, 422)

    @app.get("/api/job")
    def job(request: Request):
        return {"job": desk_of(request).job}

    @app.get("/api/state")
    def state(request: Request):
        desk = visitors.find(request.state.visitor)
        return {"online": ONLINE, "job": desk and desk.job, "project": desk and desk.project, "fix": desk and desk.fix}

    @app.post("/api/open")
    def open_project(body: OpenRequest, request: Request):
        desk = visitors.welcome(request.state.visitor)
        return {"job": desk.start("open", lambda: desk.open(body.url))}

    @app.post("/api/fix")
    def fix(body: FixRequest, request: Request):
        desk = desk_of(request)
        ids = list(dict.fromkeys(body.ids))
        if not desk.project or any(i not in desk.problems for i in ids):
            raise Refused("This problem is not known", "Check the project again and choose from the list.")
        return {"job": desk.start("fix", lambda: desk.repair(ids, body.force))}

    @app.post("/api/pull-request")
    def pull_request(request: Request):
        desk = desk_of(request)
        desk.need_fix()
        if desk.fix["pullRequest"]:
            raise Refused("The pull request is already open", "You can find it on GitHub.")
        if not desk.crew.can_open_pull_request():
            raise Refused("No permission for this project", "Your GitHub token may not write to this project. Copy or download the files instead.")
        return {"job": desk.start("pull-request", desk.pull_request)}

    @app.post("/api/stop")
    def stop(request: Request):
        desk = desk_of(request)
        desk.stop.set()
        return {"job": desk.job}

    @app.get("/api/download")
    def download(request: Request):
        desk = desk_of(request)
        files = desk.crew.fixed_files(desk.need_fix())
        memory = io.BytesIO()
        with zipfile.ZipFile(memory, "w", zipfile.ZIP_DEFLATED) as archive:
            for path, content in files.items():
                archive.writestr(path, content)
        return Response(memory.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="patchcrew-fixed-files.zip"'})

    if PAGE.is_dir():
        app.mount("/", StaticFiles(directory=PAGE, html=True))
    return app


def main() -> None:
    if not (PAGE / "index.html").is_file():
        sys.exit("The web page is not built yet. Run these once:\n  cd web\n  npm install\n  npm run build")
    if ONLINE:
        # The host in front of it handles https and tells it with headers
        uvicorn.run(create_app(Visitors()), host="0.0.0.0", port=PORT, log_level="warning")  # nosec B104: only online
        return
    address = f"http://localhost:{PORT}"
    print(f"PatchCrew is running at {address}\nPress Ctrl+C to stop it.")
    threading.Timer(1.5, webbrowser.open, [address]).start()
    uvicorn.run(create_app(OnlyMe(Desk())), host="127.0.0.1", port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
