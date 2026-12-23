import os
import re
from typing import Dict, List

import requests

from utils.safe_text import hide_secrets

# Which model does which kind of work. Agents ask for a task, never for a model.
# Run app/benchmark.py to compare models on this computer before changing this table.
MODELS = {
    "explain": "qwen2.5-coder:7b",    # summaries: llama3.2:3b was faster but stated wrong facts
    "read_code": "qwen2.5-coder:7b",  # saying what a file does
    "fix": "qwen3.5:4b",              # changing code: 10 of 10 in the benchmark
    "test": "qwen3.5:4b",             # writing tests
}
# Work that may go to the stronger hosted model when the local one keeps failing
HARD_TASKS = ("fix", "test")


class LLMError(Exception):
    """Raised when a model cannot give a usable answer"""


class ModelRouter:
    """Sends each task to the model that fits it"""

    def __init__(self, models: Dict[str, str] = MODELS):
        self.models = models
        self.base_url = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
        # Optional: any service with an OpenAI-compatible API. Code is only sent there when all three are set.
        self.hosted_url = os.getenv("HOSTED_LLM_URL", "").rstrip("/")
        self.hosted_key = os.getenv("HOSTED_LLM_KEY", "")
        self.hosted_model = os.getenv("HOSTED_LLM_MODEL", "")

    @property
    def has_stronger(self) -> bool:
        return bool(self.hosted_url and self.hosted_key and self.hosted_model)

    def model_for(self, task: str, last_try: bool = False) -> str:
        """Start with the local model and move up only when it has failed"""
        return self.hosted_model if last_try and task in HARD_TASKS and self.has_stronger else self.models[task]

    def check(self) -> None:
        """Make sure Ollama is running and every model is installed"""
        installed = {m["name"] for m in self._call("get", f"{self.base_url}/api/tags", "Ollama", timeout=5).get("models", [])}
        missing: List[str] = sorted(set(self.models.values()) - installed)
        if missing:
            raise LLMError("Model not installed. Run: " + " and ".join(f"ollama pull {m}" for m in missing))

    def generate(self, prompt: str, task: str, temperature: float = 0.7, max_tokens: int = 4000, last_try: bool = False) -> str:
        """Generate text with the model chosen for this task. Raises LLMError if it fails."""
        prompt = hide_secrets(prompt)
        model = self.model_for(task, last_try)
        if model == self.hosted_model:
            text, cut_off = self._ask_hosted(prompt, model, temperature, max_tokens)
        else:
            text, cut_off = self._ask_ollama(prompt, model, temperature, max_tokens)
        # A cut-off answer would leave half a file, so never return it
        if cut_off:
            raise LLMError("The model's answer was cut off because it was too long")
        text = re.sub(r"^\s*<think>.*?</think>\s*", "", text, flags=re.DOTALL)  # some models think out loud first
        if not text.strip():
            raise LLMError("The model returned an empty answer")
        return text

    def load(self, task: str) -> None:
        """Load the model of a task into memory, without asking it anything"""
        self._call("post", f"{self.base_url}/api/generate", "Ollama", timeout=300, json={"model": self.models[task]})

    def _ask_ollama(self, prompt: str, model: str, temperature: float, max_tokens: int):
        result = self._call("post", f"{self.base_url}/api/generate", "Ollama", timeout=300, json={
            "model": model, "prompt": prompt, "stream": False,
            "think": False,  # thinking models would use up the whole answer before writing any code
            # The prompt and the answer share num_ctx
            "options": {"temperature": temperature, "num_predict": max_tokens, "num_ctx": 8192},
        })
        return result.get("response") or "", result.get("done_reason") == "length"

    def _ask_hosted(self, prompt: str, model: str, temperature: float, max_tokens: int):
        result = self._call("post", f"{self.hosted_url}/chat/completions", "The hosted model", timeout=120,
                            headers={"Authorization": f"Bearer {self.hosted_key}"}, json={
            "model": model, "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature, "max_tokens": max_tokens,
        })
        try:
            choice = result["choices"][0]
            return choice["message"]["content"] or "", choice.get("finish_reason") == "length"
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError("The hosted model gave an answer that PatchCrew does not understand") from e

    @staticmethod
    def _call(method: str, url: str, who: str, **options) -> Dict:
        try:
            response = requests.request(method, url, **options)
        except requests.exceptions.Timeout as e:
            raise LLMError(f"{who} took too long to answer") from e
        except requests.exceptions.RequestException as e:
            raise LLMError(f"{who} cannot be reached at {url.split('/api/')[0]}. Is it running?") from e
        try:
            result = response.json()
        except ValueError:
            result = {"error": response.text[:300]}
        if not isinstance(result, dict):
            raise LLMError(f"{who} gave an answer that PatchCrew does not understand")
        if not response.ok:
            # The service says what went wrong, for example that there is not enough memory
            reason = result.get("error") or "no reason given"
            raise LLMError(f"{who} error {response.status_code}: {reason.get('message', reason) if isinstance(reason, dict) else reason}")
        return result
