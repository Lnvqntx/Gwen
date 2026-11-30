from dataclasses import dataclass, field

from dotenv import dotenv_values

from .brain.anthropic import DEFAULT_MODEL as ANTHROPIC_MODEL
from .brain.gemini import DEFAULT_MODEL as GEMINI_MODEL


@dataclass(frozen=True)
class Config:
    provider: str
    api_key: str = field(repr=False)
    model: str

    @classmethod
    def load(cls):
        values = dotenv_values(".env", interpolate=False)
        provider = (values.get("BRAIN_PROVIDER") or "gemini").strip().lower()
        if provider == "ollama":
            return cls(provider, "", "")
        defaults = {"gemini": GEMINI_MODEL, "anthropic": ANTHROPIC_MODEL}
        if provider not in defaults:
            raise ValueError("BRAIN_PROVIDER must be gemini, anthropic, or ollama.")
        key_name = f"{provider.upper()}_API_KEY"
        api_key = (values.get(key_name) or "").strip()
        if not api_key:
            raise ValueError(f"Set {key_name} in .env (see .env.example).")
        model = (values.get(f"{provider.upper()}_MODEL") or "").strip() or defaults[provider]
        return cls(provider, api_key, model)
