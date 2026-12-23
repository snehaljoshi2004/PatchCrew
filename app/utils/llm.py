import os
import re
import time
from collections import OrderedDict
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

# On a server there is no Ollama. Then the hosted model does all the work, or nobody when it is not set up.
ONLINE = os.getenv("PATCHCREW_ONLINE") == "1"
LONGEST_WAIT = 30  # seconds, when the hosted model asks to slow down
_answers: "OrderedDict[tuple, str]" = OrderedDict()  # explanations of the hosted model, because free requests are scarce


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

    @property
    def saves_requests(self) -> bool:
        """Hosted models limit the number of requests, so several questions go into one"""
        return ONLINE

    def model_for(self, task: str, last_try: bool = False) -> str:
        """Start with the local model and move up only when it has failed"""
        if ONLINE:
            return self.hosted_model
        return self.hosted_model if last_try and task in HARD_TASKS and self.has_stronger else self.models[task]

    def check(self) -> None:
        """Make sure Ollama is running and every model is installed"""
        if ONLINE:
            return  # explanations are left out when the hosted model does not answer
        installed = {m["name"] for m in self._call("get", f"{self.base_url}/api/tags", "Ollama", timeout=5).get("models", [])}
        missing: List[str] = sorted(set(self.models.values()) - installed)
        if missing:
            raise LLMError("Model not installed. Run: " + " and ".join(f"ollama pull {m}" for m in missing))

    def generate(self, prompt: str, task: str, temperature: float = 0.7, max_tokens: int = 4000, last_try: bool = False) -> str:
        """Generate text with the model chosen for this task. Raises LLMError if it fails."""
        prompt = hide_secrets(prompt)
        model = self.model_for(task, last_try)
        if ONLINE and not self.has_stronger:
            raise LLMError("No AI is set up for this page")
        known = (model, prompt) if ONLINE and task not in HARD_TASKS else None
        if known in _answers:
            return _answers[known]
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
        if known:
            _answers[known] = text
            if len(_answers) > 500:
                _answers.popitem(last=False)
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
            "temperature": temperature,
            # Reasoning models think first, and that counts as a part of the answer
            **({"max_tokens": max_tokens + 800, "reasoning_effort": "low"} if "gpt-oss" in model else {"max_tokens": max_tokens}),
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
            for _ in range(2):
                wait = response.headers.get("retry-after", "")
                if response.status_code != 429 or not re.fullmatch(r"\d+(\.\d+)?", wait) or float(wait) > LONGEST_WAIT:
                    break
                time.sleep(float(wait) + 0.5)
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
        if response.status_code == 429:
            raise LLMError(f"{who} has no requests left for now. Try again later.")
        if not response.ok:
            # The service says what went wrong, for example that there is not enough memory
            reason = result.get("error") or "no reason given"
            raise LLMError(f"{who} error {response.status_code}: {reason.get('message', reason) if isinstance(reason, dict) else reason}")
        return result
