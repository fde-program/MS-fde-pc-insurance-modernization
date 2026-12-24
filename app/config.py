from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SESSION_COOKIE = "loss_desk_actor"
MAX_DRAFTS_VARIABLE = "LOSS_DESK_MAX_CONCURRENT_DRAFTS"
DEFAULT_MAX_DRAFTS = 4  # a cautious first value, to be tuned after load tests


@dataclass(frozen=True, slots=True)
class Settings:
    database_path: Path = PROJECT_ROOT / ".local" / "loss-desk.db"
    session_secret: str = "local-dev-session-secret"  # noqa: S105
    # Browsers share cookies between ports of one host, so an application that runs beside
    # the normal one needs its own name. Not configurable from the environment.
    session_cookie: str = SESSION_COOKIE
    environment_name: str = "local"
    seed_on_start: bool = True
    bridge_key: str = "local-dev-bridge-key"
    outbox_ledger_path: Path = PROJECT_ROOT / ".local" / "outbox-dispatch.log"
    # Claim Brief model provider. Non-secret values only; credentials stay in the
    # standard AWS environment chain and are never read here.
    model_provider: str = "none"
    bedrock_model_id: str = ""
    aws_region: str = ""
    # Optional on-demand prices for the configured model, in US dollars per 1,000 input
    # and output tokens. Used only to estimate cost; unset means "not estimated".
    bedrock_input_usd_per_1k: float | None = None
    bedrock_output_usd_per_1k: float | None = None
    # Folder of policy documents loaded by the T1 catalog (read-only).
    policy_documents_dir: Path = PROJECT_ROOT / "fixtures" / "policy_documents"
    # Optional FDE gateway base URL (https). When set, Bedrock clients use
    # <base>/bedrock as their endpoint. Not a secret; the API key stays in the AWS chain.
    fde_gateway_base_url: str = ""
    # Local vector cache for policy passage embeddings (T2), git-ignored.
    policy_vector_cache_path: Path = PROJECT_ROOT / ".local" / "policy-vectors.sqlite3"
    # Request lines of the synthetic demo (NR-11). None: this is not the demo. Set only by
    # scripts/synthetic_demo.py, never from the environment, and without effect on a database
    # that does not carry the demo mark.
    demo_lines: frozenset[str] | None = None
    # Next-request drafts that one server process prepares at the same time. Each holds a
    # request thread for up to 45 s.
    max_concurrent_drafts: int = DEFAULT_MAX_DRAFTS

    def __post_init__(self) -> None:
        if type(self.max_concurrent_drafts) is not int or self.max_concurrent_drafts < 1:
            raise ValueError(f"{MAX_DRAFTS_VARIABLE} must be a whole number of at least 1.")

    @classmethod
    def from_env(cls) -> Settings:
        database_path = Path(
            os.getenv("LOSS_DESK_DB", str(PROJECT_ROOT / ".local" / "loss-desk.db"))
        )
        return cls(
            database_path=database_path,
            session_secret=os.getenv("LOSS_DESK_SESSION_SECRET", "local-dev-session-secret"),
            environment_name=os.getenv("LOSS_DESK_ENV", "local"),
            seed_on_start=os.getenv("LOSS_DESK_SEED", "1") != "0",
            bridge_key=os.getenv("LOSS_DESK_BRIDGE_KEY", "local-dev-bridge-key"),
            outbox_ledger_path=Path(
                os.getenv(
                    "LOSS_DESK_OUTBOX_LEDGER",
                    str(PROJECT_ROOT / ".local" / "outbox-dispatch.log"),
                )
            ),
            model_provider=os.getenv("LOSS_DESK_MODEL_PROVIDER", "none"),
            bedrock_model_id=os.getenv("LOSS_DESK_BEDROCK_MODEL_ID", ""),
            aws_region=os.getenv("AWS_REGION", ""),
            bedrock_input_usd_per_1k=_price(os.getenv("LOSS_DESK_BEDROCK_INPUT_USD_PER_1K")),
            bedrock_output_usd_per_1k=_price(os.getenv("LOSS_DESK_BEDROCK_OUTPUT_USD_PER_1K")),
            policy_documents_dir=Path(
                os.getenv(
                    "LOSS_DESK_POLICY_DOCUMENTS_DIR",
                    str(PROJECT_ROOT / "fixtures" / "policy_documents"),
                )
            ),
            fde_gateway_base_url=os.getenv("FDE_GATEWAY_BASE_URL", "").strip(),
            # P10: an empty value (as in .env.example) means the default, not Path("").
            policy_vector_cache_path=Path(
                os.getenv("LOSS_DESK_POLICY_VECTOR_CACHE", "").strip()
                or str(PROJECT_ROOT / ".local" / "policy-vectors.sqlite3")
            ),
            max_concurrent_drafts=_count(os.getenv(MAX_DRAFTS_VARIABLE), DEFAULT_MAX_DRAFTS),
        )


def _price(raw: str | None) -> float | None:
    """A price from the environment, or None when it is unset, not a number or negative."""
    try:
        value = float((raw or "").strip())
    except ValueError:
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _count(raw: str | None, default: int) -> int:
    """A whole number from the environment, or the default when it is unset or empty.

    Anything else gives 0, which ``Settings`` refuses: a mistyped limit stops the start.
    """
    text = (raw or "").strip()
    if not text:
        return default
    return int(text) if text.isascii() and text.isdigit() else 0


TEMPLATES_DIR = PROJECT_ROOT / "app" / "templates"
STATIC_DIR = PROJECT_ROOT / "app" / "static"
FIXTURES_DIR = PROJECT_ROOT / "fixtures"
