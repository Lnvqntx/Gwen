import httpx

from .base import BrainError


class OllamaBrain:
    def __init__(self, client):
        self.client = client

    def generate(self, messages, tools, system, on_text):
        try:
            self.client.get("http://localhost:11434/api/version", timeout=2).raise_for_status()
        except httpx.HTTPError:
            raise BrainError("Ollama is a placeholder and no local server responded on port 11434.") from None
        raise BrainError("Ollama is reachable. Gwen's local chat adapter is still a placeholder.")
