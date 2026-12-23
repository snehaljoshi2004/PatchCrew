import requests
import json
from typing import Optional, Dict, Any


class LocalLLM:
    """Local LLM using Ollama"""
    
    def __init__(self, model: str = "llama3.2:3b", base_url: str = "http://localhost:11434"):
        self.model = model
        self.base_url = base_url
        self.api_url = f"{base_url}/api/generate"
        
    def generate(self, prompt: str, temperature: float = 0.7, max_tokens: int = 1000) -> str:
        """Generate text using local LLM"""
        try:
            payload = {
                "model": self.model,
                "prompt": prompt,
                "temperature": temperature,
                "num_predict": max_tokens,
                "stream": False
            }
            
            response = requests.post(self.api_url, json=payload, timeout=60)
            
            if response.status_code == 200:
                result = response.json()
                return result.get("response", "")
            else:
                print(f"Error: LLM returned status {response.status_code}")
                return ""
                
        except requests.exceptions.ConnectionError:
            print(f"Error: Cannot connect to Ollama at {self.base_url}")
            return ""
        except Exception as e:
            print(f"Error generating text: {e}")
            return ""
    
    def generate_with_context(self, prompt: str, context: str, temperature: float = 0.7) -> str:
        """Generate with additional context"""
        full_prompt = f"Context: {context}\n\n{prompt}"
        return self.generate(full_prompt, temperature)


def test_ollama_connection():
    """Test if Ollama is available"""
    try:
        response = requests.get("http://localhost:11434/api/tags", timeout=5)
        if response.status_code == 200:
            models = response.json().get("models", [])
            if models:
                model_names = [m['name'] for m in models]
                print(f"✅ Ollama is running with models: {model_names}")
                return True
        return False
    except:
        return False


if __name__ == "__main__":
    test_ollama_connection()