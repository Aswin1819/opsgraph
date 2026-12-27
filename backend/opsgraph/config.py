"""Runtime settings, read from environment variables (or a .env file).

Everything that differs between laptop, Docker and CI lives here, so the rest
of the code never calls os.environ directly.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="", extra="ignore", populate_by_name=True)

    # Owner connection: runs migrations and pipelines (read/write).
    database_url: str = "postgresql://opsgraph:opsgraph@127.0.0.1:5502/opsgraph"
    # Reader connection: used ONLY by NL-to-SQL. Role has SELECT on analytics.* and nothing else.
    reader_database_url: str = "postgresql://opsgraph_reader:opsgraph_reader@127.0.0.1:5502/opsgraph"

    # LLM. Provider: claude_code (local CLI, user's subscription login) | anthropic (API key) | fake | auto.
    # auto = claude_code if the `claude` CLI is on PATH, else anthropic if a key is set, else fake.
    # LLM_MODE is the old env name and is still accepted.
    llm_provider: str = Field("auto", validation_alias=AliasChoices("llm_provider", "llm_mode"))
    claude_code_bin: str = "claude"
    claude_code_model: str = "opus"  # alias for the latest Opus (Claude Opus 5.6)
    claude_code_bulk_model: str = "sonnet"  # many small calls (ER tie-breaker)
    claude_code_timeout_s: float = 180.0
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-sonnet-5-6"
    anthropic_timeout_s: float = 60.0

    # Keyed sources (optional; adapters are skipped when missing)
    sam_api_key: str | None = None  # api.data.gov key for api.sam.gov
    opencorporates_api_token: str | None = None

    # Sign-in (OIDC, DECISIONS.md D27). Tokens come from Keycloak in docker compose, the dev identity
    # provider without Docker (backend/devidp), or the customer's Okta / Entra ID. The issuer is the
    # browser-facing URL the tokens name; the JWKS URL may differ when the API reaches the provider over
    # another network (compose sets it).
    oidc_issuer: str = "http://localhost:8302/realms/opsgraph"
    oidc_jwks_url: str = ""
    oidc_audience: str = "opsgraph-api"

    # Ingestion knobs
    usaspending_initial_days: int = 7  # first run looks back this many days
    usaspending_max_pages: int = 30  # 100 awards/page -> 3,000 awards per run max
    usaspending_lookback_days: int = 3  # re-read the last N finished days: late-loaded awards
    http_max_retries: int = 5

    # NL-to-SQL guardrails
    nlsql_max_rows: int = 200
    nlsql_statement_timeout_ms: int = 5000

    # Entity resolution thresholds (scores are 0-100)
    er_match_threshold: float = 90.0  # >= this: auto-match
    er_review_floor: float = 80.0  # [floor, threshold): ambiguous -> LLM tie-break if enabled
    er_use_llm_tiebreak: bool = False

    # Where the API reads eval results for the UI (the repo's evals/results by default; set in Docker).
    eval_results_dir: str = str(Path(__file__).resolve().parents[2] / "evals" / "results")


@lru_cache
def get_settings() -> Settings:
    return Settings()
