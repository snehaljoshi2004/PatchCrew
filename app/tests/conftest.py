import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


class FakeModel:
    """Gives prepared answers and remembers what it was asked"""

    has_stronger = False
    saves_requests = False

    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts = []

    def generate(self, prompt, task, **options):
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else "BUG"


@pytest.fixture
def make_repo(tmp_path):
    """Create a small Git repository from file names and contents"""
    def make(files, links=None):
        folder = tmp_path / f"repo{len(list(tmp_path.iterdir()))}"
        folder.mkdir(mode=0o755)
        subprocess.run(["git", "init", "-q", folder], check=True)
        for name, content in files.items():
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content if isinstance(content, bytes) else content.encode())
        for name, target in (links or {}).items():
            try:
                (folder / name).symlink_to(target)
            except OSError:
                pytest.skip("This computer does not allow links")
        subprocess.run(["git", "-C", folder, "add", "-A", "-f"], check=True, capture_output=True)
        return str(folder)
    return make


@pytest.fixture
def docker():
    from tools.sandbox import Sandbox, SandboxError
    try:
        Sandbox.check()
    except SandboxError as e:
        pytest.skip(str(e))
