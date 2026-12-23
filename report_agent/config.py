"""Runtime settings. Secrets and service endpoints are read from environment variables only."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:  # optional: load a local .env file if python-dotenv is installed
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # pragma: no cover
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ROLES_FILE = PROJECT_ROOT / "config" / "roles.yaml"

# Failure modes that can be injected for test scenario 3 ("error or missing result").
SUPPORTED_FAILURES = {"web_search", "fetch_page", "data"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return default


def _real_key(value: str | None) -> str | None:
    """Ignore empty values and the placeholders from .env.example (e.g. 'tvly-...')."""
    if not value or "..." in value or value.strip().lower() in ("tvly-", "sk-", "none", "changeme"):
        return None
    return value.strip()


@dataclass
class Settings:
    # --- LLM (DeepSeek through its OpenAI-compatible endpoint by default) ---
    llm_api_key: str | None = None
    llm_base_url: str = "https://api.deepseek.com"
    llm_model: str = "deepseek-flash"
    llm_temperature: float = 0.2
    # DeepSeek "thinking" switch sent as extra_body={"thinking": {"type": ...}}.
    # "disabled" is the safest choice for tool calling; "" sends nothing.
    llm_thinking: str = "disabled"
    llm_timeout: int = 120
    llm_max_tokens: int | None = None  # max output tokens per reply; None = provider default

    # --- Web search ---
    search_provider: str = "auto"  # auto | tavily | ddg
    tavily_api_key: str | None = None

    # --- Limits (Part 1, item 4) ---
    main_max_steps: int = 24
    sub_max_steps: int = 18
    max_delegations: int = 8
    max_attempts_per_executor: int = 2  # consecutive failed attempts per subagent
    max_report_saves: int = 3
    max_llm_retries: int = 2

    # --- Test-only failure injection ---
    simulate_failures: set[str] = field(default_factory=set)

    @classmethod
    def from_env(cls) -> "Settings":
        fails = {
            f.strip()
            for f in os.getenv("SIMULATE_FAILURE", "").split(",")
            if f.strip()
        }
        return cls(
            llm_api_key=_real_key(os.getenv("LLM_API_KEY")) or _real_key(os.getenv("DEEPSEEK_API_KEY")),
            llm_base_url=os.getenv("LLM_BASE_URL", cls.llm_base_url),
            llm_model=os.getenv("LLM_MODEL", cls.llm_model),
            llm_temperature=_env_float("LLM_TEMPERATURE", cls.llm_temperature),
            llm_thinking=os.getenv("LLM_THINKING", cls.llm_thinking).strip().lower(),
            llm_timeout=_env_int("LLM_TIMEOUT", cls.llm_timeout),
            llm_max_tokens=_env_int("LLM_MAX_TOKENS", 0) or (
                32000 if "deepseek" in os.getenv("LLM_BASE_URL", cls.llm_base_url) else None),
            search_provider=os.getenv("SEARCH_PROVIDER", cls.search_provider).lower(),
            tavily_api_key=_real_key(os.getenv("TAVILY_API_KEY")),
            main_max_steps=_env_int("MAIN_MAX_STEPS", cls.main_max_steps),
            sub_max_steps=_env_int("SUB_MAX_STEPS", cls.sub_max_steps),
            max_delegations=_env_int("MAX_DELEGATIONS", cls.max_delegations),
            max_attempts_per_executor=_env_int(
                "MAX_ATTEMPTS_PER_EXECUTOR", cls.max_attempts_per_executor
            ),
            max_report_saves=_env_int("MAX_REPORT_SAVES", cls.max_report_saves),
            simulate_failures=fails & SUPPORTED_FAILURES,
        )

    def public_dict(self) -> dict:
        """Settings without secrets, for the log."""
        d = {k: v for k, v in self.__dict__.items() if "key" not in k}
        d["simulate_failures"] = sorted(self.simulate_failures)
        d["llm_api_key_set"] = bool(self.llm_api_key)
        d["tavily_api_key_set"] = bool(self.tavily_api_key)
        return d
