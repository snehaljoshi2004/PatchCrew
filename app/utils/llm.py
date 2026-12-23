from typing import Dict

import requests

# Which model does which kind of work. Agents ask for a task, never for a model.
MODELS = {
    "explain": "llama3.2:3b",         # summarizing text: speed matters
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

    def test_connection(self) -> bool:
        """Check that Ollama is running and every model is installed"""
        try:
            response = requests.get(f"{self.base_url}/api/tags", timeout=5)
            response.raise_for_status()
            installed = {m["name"] for m in response.json().get("models", [])}
        except requests.exceptions.RequestException as e:
            print(f"   Cannot reach Ollama at {self.base_url}: {e}")
            return False

        missing = sorted(set(self.models.values()) - installed)
        for model in missing:
            print(f"   Model not installed. Run: ollama pull {model}")
        return not missing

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

        try:
            response = requests.post(f"{self.base_url}/api/generate", json=payload, timeout=300)
            response.raise_for_status()
            result = response.json()
        except requests.exceptions.RequestException as e:
            raise LLMError(f"Ollama request failed: {e}") from e

        # A cut-off answer would leave half a file, so never return it
        if result.get("done_reason") == "length":
            raise LLMError("The LLM answer was cut off because it was too long")

        text = result.get("response", "")
        if not text.strip():
            raise LLMError("The LLM returned an empty answer")
        return text
