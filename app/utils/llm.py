from typing import Dict

import requests

# Which model does which kind of work. Agents ask for a task, never for a model.
MODELS = {
    "explain": "qwen2.5-coder:7b",    # summaries: llama3.2:3b was faster but stated wrong facts
    "read_code": "qwen2.5-coder:7b",  # saying what a file does: must understand code
    "fix": "qwen2.5-coder:7b",        # changing code
    "test": "qwen2.5-coder:7b",       # writing tests
}


class LLMError(Exception):
    """Raised when the local LLM cannot give a usable answer"""


class LocalLLM:
    """Local LLM using Ollama"""

    def __init__(self, models: Dict[str, str] = MODELS, base_url: str = "http://localhost:11434"):
        self.models = models
        self.base_url = base_url

    def check(self) -> None:
        """Make sure Ollama is running and every model is installed"""
        installed = {m["name"] for m in self._call("get", "tags", timeout=5).get("models", [])}
        missing = sorted(set(self.models.values()) - installed)
        if missing:
            raise LLMError("Model not installed. Run: " + " and ".join(f"ollama pull {m}" for m in missing))

    def _call(self, method: str, path: str, **options) -> Dict:
        try:
            response = requests.request(method, f"{self.base_url}/api/{path}", **options)
        except requests.exceptions.ConnectionError as e:
            raise LLMError(f"Cannot reach Ollama at {self.base_url}. Is it running?") from e
        except requests.exceptions.Timeout as e:
            raise LLMError("Ollama took too long to answer") from e
        try:
            result = response.json()
        except ValueError:
            result = {"error": response.text[:300]}
        if not response.ok:
            # Ollama says what went wrong, for example that there is not enough memory
            raise LLMError(f"Ollama error {response.status_code}: {result.get('error') or 'no reason given'}")
        return result

    def generate(self, prompt: str, task: str, temperature: float = 0.7, max_tokens: int = 4000) -> str:
        """Generate text with the model chosen for this task. Raises LLMError if it fails."""
        payload = {
            "model": self.models[task],
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
                "num_ctx": 8192,  # prompt and answer share this space
            },
        }

        result = self._call("post", "generate", json=payload, timeout=300)

        # A cut-off answer would leave half a file, so never return it
        if result.get("done_reason") == "length":
            raise LLMError("The LLM answer was cut off because it was too long")

        text = result.get("response", "")
        if not text.strip():
            raise LLMError("The LLM returned an empty answer")
        return text
