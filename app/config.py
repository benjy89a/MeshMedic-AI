"""Central configuration and threshold constants for MeshMedic AI.

All geometry thresholds (repair-rules.md T) and safety/loop caps (meshmedic-safety S3)
are defined exclusively in this module.
"""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
STORAGE_DIR = BASE_DIR / "storage"
ORIGINALS_DIR = STORAGE_DIR / "originals"
REPAIRED_DIR = STORAGE_DIR / "repaired"
LOGS_DIR = BASE_DIR / "logs"
STATIC_DIR = BASE_DIR / "static"
SCHEMA_DIR = BASE_DIR / ".claude" / "skills" / "meshmedic-contract" / "references"

# ---------------------------------------------------------------------------
# Geometry Thresholds (repair-rules.md Section T — EXACT names & defaults)
# ---------------------------------------------------------------------------
MAX_FILE_BYTES: int = 10 * 1024 * 1024  # 10 MB
DUP_DECIMALS: int = 6
SCALE_MIN: float = 0.01
SCALE_MAX: float = 100.0
ORIGIN_RATIO: float = 0.5
TARGET_EXTENT: float = 1.0

# ---------------------------------------------------------------------------
# Safety & Loop Caps (meshmedic-safety Section S3 — EXACT names & defaults)
# ---------------------------------------------------------------------------
MAX_ITERATIONS: int = 5
MAX_SUPPLEMENT_ROUNDS: int = 1
MAX_TOOL_RETRIES: int = 1
MAX_REPEAT_CALLS: int = 2
COST_CAP_USD: float = float(os.getenv("COST_CAP_USD", "0.50"))
RUN_TIMEOUT_S: int = 180

# ---------------------------------------------------------------------------
# Repair Operation Standard Order (repair-rules.md Section R)
# ---------------------------------------------------------------------------
STANDARD_OPERATION_ORDER: tuple[str, ...] = (
    "remove_degenerate_faces",
    "merge_vertices",
    "remove_duplicate_faces",
    "fill_holes",
    "fix_normals",
    "center_origin",
    "normalize_scale",
)

ALLOWED_OPERATIONS: frozenset[str] = frozenset(STANDARD_OPERATION_ORDER)

# ---------------------------------------------------------------------------
# LLM Configuration
# ---------------------------------------------------------------------------
LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "auto").strip().lower()
OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "").strip()
ANTHROPIC_MODEL: str = os.getenv("ANTHROPIC_MODEL", "claude-3-5-haiku-latest").strip()
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
# Gemini OpenAI-compatible endpoint
GEMINI_CHAT_URL: str = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"

# Non-retryable error codes (meshmedic-safety S3)
NON_RETRYABLE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "FILE_NOT_FOUND",
        "FILE_TOO_LARGE",
        "PARSE_ERROR",
        "EMPTY_MESH",
        "NOT_APPROVED",
        "APPROVAL_MISMATCH",
        "UNKNOWN_OPERATION",
        "ORIGINAL_WRITE_FORBIDDEN",
        "LIMIT_EXCEEDED",
    }
)


def ensure_runtime_dirs() -> None:
    """Create runtime directories if they do not exist."""
    ORIGINALS_DIR.mkdir(parents=True, exist_ok=True)
    REPAIRED_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
