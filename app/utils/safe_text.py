"""Makes text from repositories and models safe to show and to send to a model."""

import re

SECRETS = {
    "GitHub token": r"gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,}",
    "OpenAI or similar API key": r"\bsk-[A-Za-z0-9_-]{32,}",
    "Groq API key": r"\bgsk_[A-Za-z0-9]{40,}",
    "Hugging Face token": r"\bhf_[A-Za-z0-9]{30,}",
    "Google API key": r"\bAIza[0-9A-Za-z_-]{35}",
    "AWS access key": r"\bAKIA[0-9A-Z]{16}\b",
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----\s+[A-Za-z0-9+/=]{40,}",
}


def hide_secrets(text: str) -> str:
    for kind, pattern in SECRETS.items():
        text = re.sub(pattern, f"[hidden {kind}]", text)
    return text


def for_display(text: str) -> str:
    """Remove secrets, and control codes that could change the terminal or hide text"""
    text = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "", text)
    return hide_secrets(text)
