from dataclasses import dataclass

from dotenv import dotenv_values


@dataclass(frozen=True)
class Config:
    api_key: str
    model: str

    @classmethod
    def load(cls):
        values = dotenv_values(".env", interpolate=False)
        api_key = (values.get("ANTHROPIC_API_KEY") or "").strip()
        model = (values.get("ANTHROPIC_MODEL") or "").strip()
        if not api_key or not model:
            raise ValueError(
                "Set ANTHROPIC_API_KEY and ANTHROPIC_MODEL in .env "
                "(see .env.example)."
            )
        return cls(api_key, model)
