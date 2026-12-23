import requests


class LLMError(Exception):
    """Raised when the local LLM cannot give a usable answer"""


class LocalLLM:
    """Local LLM using Ollama"""

    def __init__(self, model: str = "qwen2.5-coder:7b", base_url: str = "http://localhost:11434"):
        self.model = model
        self.base_url = base_url

    def test_connection(self) -> bool:
        """Check that Ollama is running and the model is installed"""
        try:
            response = requests.get(f"{self.base_url}/api/tags", timeout=5)
            response.raise_for_status()
            installed = [m["name"] for m in response.json().get("models", [])]
        except requests.exceptions.RequestException as e:
            print(f"   Cannot reach Ollama at {self.base_url}: {e}")
            return False

        if self.model not in installed:
            print(f"   Model not installed. Run: ollama pull {self.model}")
            return False
        return True

    def generate(self, prompt: str, temperature: float = 0.7, max_tokens: int = 4000) -> str:
        """Generate text using the local LLM. Raises LLMError if it fails."""
        payload = {
            "model": self.model,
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