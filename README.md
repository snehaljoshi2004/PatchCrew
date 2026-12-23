# PatchCrew

[![CI](https://github.com/snehaljoshi2004/PatchCrew/actions/workflows/ci.yml/badge.svg)](https://github.com/snehaljoshi2004/PatchCrew/actions/workflows/ci.yml)

Paste the link of a Python project on GitHub. PatchCrew explains how it fits together, points out what is wrong with it, and writes the fix.

**Try it: [patchcrew.onrender.com](https://patchcrew.onrender.com)** (it sleeps when nobody uses it, so the first visit can take a minute)

![The files of a project and what happens when you start it](app/docs/structure.png)

## What it does

**Explains.** It draws what happens when you start the project, shows which files are never used, and says what each file does and how to run it.

**Finds problems.** They are sorted from major to minor: imports that do not exist, likely bugs, security risks, keys in the code, paths that only exist on one computer, and missing packages.

![Problems sorted into major, medium and minor](app/docs/problems.png)

**Fixes them.** You see the old and the new code, and what was and was not checked. Then you copy the code, download the files or open a pull request. Your project never changes until you decide it.

![A finished fix](app/docs/fix.png)

## How it works

Facts come from reading the code, not from AI. The AI only explains and writes code, and its code has to pass checks before you see it.

```mermaid
flowchart LR
    A[GitHub link] --> B[Read the code]
    B --> C[Reviewer<br>finds problems]
    B --> D[Explainer<br>describes the files]
    C --> E{You choose}
    E --> F[Tester<br>writes a test that fails]
    F --> G[Coder<br>writes a fix]
    G --> H[Check the code and<br>run tests in Docker]
    H -- failed, up to 3 tries --> G
    H -- passed --> I[Copy, download<br>or pull request]
```

| Agent | Job |
|---|---|
| Explainer | Describes the project and its files |
| Reviewer | Collects the results of Ruff, Bandit and PatchCrew's own checks, and explains them |
| Analyzer | Finds the files behind an issue that someone reported on GitHub |
| Tester | Writes a test that shows a reported bug, and proves that it fails before the fix |
| Coder | Writes the fix |

When the exact fix is already known, such as a misspelled import, no AI is needed. A fix that only hides the problem, deletes code or causes a new problem is refused.

## Choosing the model

Each kind of work gets the model that does it best. For writing fixes, I compared three local models on 10 small bugs, and tested every answer:

| Model | Fixed | Average time |
|---|---|---|
| **qwen3.5:4b** | **10 of 10** | **4.0 s** |
| qwen2.5-coder:7b | 8 of 10 | 4.6 s |
| llama3.2:3b | 0 of 10 | 6.4 s |

The smaller Qwen model beat the larger one. Run it yourself with `python benchmark.py qwen3.5:4b qwen2.5-coder:7b`.

## Online and on your own computer

| | Your computer | Online |
|---|---|---|
| AI | Ollama, so your code stays with you | Hosted model |
| Explain and find problems | Yes | Yes |
| Fixes | Tested in Docker | Checked, but tests are not run |
| Pull requests and private projects | Yes | No |

The online version never runs the code of a project.

## Run it on your computer

You need Python 3.11 or newer, Node.js 22.12 or newer, Git, [ripgrep](https://github.com/BurntSushi/ripgrep), [Ollama](https://ollama.com) and, for tested fixes, Docker.

```bash
ollama pull qwen3.5:4b
ollama pull qwen2.5-coder:7b

git clone https://github.com/snehaljoshi2004/PatchCrew
cd PatchCrew/app
pip install -r requirements.txt

cd web
npm install
npm run build
cd ..

python server.py
```

The page opens at `http://localhost:8000`. If you prefer the terminal, run `python main.py`.

For private projects and pull requests, create a file `app/.env` with a GitHub token:

```
GITHUB_TOKEN=your_token
```

For pull requests, the token needs read and write access to Contents and Pull requests of that one project.

Run the tests with `python -m pytest tests`.

## Updates

After every push, GitHub Actions runs the tests, builds the Docker image and checks that the page opens. Only when all of that works does Render put the new version online.

## Safety

PatchCrew opens projects that nobody has checked, so it treats them as unsafe:

- Tests run in Docker without internet, without root and with limited memory.
- Links that point outside a project are never followed.
- Keys and passwords that it recognises are hidden before anything is shown or sent to a model.
- A fix that newly runs programs, deletes files or uses the internet comes with a warning.

## Limits

- It only understands Python.
- The checks cannot find every bug, and explanations by AI can be wrong.
- Fixes by AI are small changes in one file. Read them before you use them.

## Built with

Python, LangGraph, FastAPI, React, Ollama, Docker, GitHub Actions, Ruff and Bandit
