"""Settings, constants and environment loading.

Secrets come from environment variables (GitHub Secrets in Actions, or a local
.env file). Nothing here is ever logged.
"""
from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass, fields
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

IST = ZoneInfo("Asia/Kolkata")
PACIFIC = ZoneInfo("America/Los_Angeles")  # Gemini free-tier daily quota resets at midnight Pacific
UTC = ZoneInfo("UTC")  # Cloudflare Workers AI free allocation resets at 00:00 UTC

# ---- Posting safety ---------------------------------------------------------
HARD_DAILY_CAP = 25          # never more than this per rolling 24h, whatever /limit says
IG_QUOTA_MARGIN = 5          # skip IG publish when usage is within this many of Meta's quota
DEFAULT_MAX_POSTS = 4
DEFAULT_SLOTS = "09:00,13:00,16:00,21:00"  # morning, afternoon, evening, night (IST)
SLOT_GRACE_MINUTES = 60      # a missed slot is still posted if a run happens within this window
DRAFT_LOOKAHEAD_HOURS = 24   # only draft for slots that fall inside this window
MAX_DRAFTS_PER_RUN = 1   # one image per run

# ---- Free-tier safety limits (well below the providers' free quotas) --------
DEFAULT_GEMINI_DAILY_LIMIT = 15   # lowest reported free Flash quota is ~20 requests/day
DEFAULT_IMAGE_DAILY_LIMIT = 20    # FLUX schnell at 8 steps is a small part of the 10,000 free neurons/day

IMAGE_SIZE = (1080, 1350)
JPEG_QUALITY = 90

# Appended to every image prompt so the feed looks consistent.
STYLE_SUFFIX = (
    "Candid, true-to-life photo taken with a good phone camera in a real Kerala home kitchen. "
    "Soft natural daylight from a side window, realistic colours (not oversaturated), real food textures, "
    "small natural imperfections like a few crumbs, uneven portions, a slightly worn steel or clay vessel, "
    "gentle steam if the dish is hot. Shallow depth of field, slightly off-centre composition. "
    "Not a studio shot, not glossy, not CGI, not a 3D render, not an illustration. "
    "No people, no hands, no text, no letters, no watermark, no logos."
)

REQUIRED_FOR = {
    "telegram": ["telegram_bot_token", "telegram_chat_id"],
    "sheets": ["google_service_account_json", "sheet_id"],
    "drafts": ["gemini_api_key", "cf_account_id", "cf_api_token", "github_token", "github_repository"],
    "posting": ["meta_page_token", "page_id", "ig_user_id"],
}


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on", "y"}


def _int(value: str | None, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


@dataclass
class Settings:
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    gemini_api_key: str = ""
    gemini_model: str = "gemini-flash-lite-latest"
    cf_account_id: str = ""
    cf_api_token: str = ""
    cf_kv_namespace_id: str = ""   # instant replies: Worker inbox (optional)
    cf_kv_api_token: str = ""      # defaults to cf_api_token
    trigger_source: str = ""       # "telegram" when the Worker started this run
    google_service_account_json: str = ""
    sheet_id: str = ""
    meta_page_token: str = ""
    page_id: str = ""
    ig_user_id: str = ""
    graph_api_version: str = "v25.0"
    github_token: str = ""
    github_repository: str = ""   # "owner/repo"
    github_branch: str = "main"
    page_name: str = ""
    ig_handle: str = ""
    watermark: bool = True
    flux_steps: int = 8
    gemini_daily_limit: int = DEFAULT_GEMINI_DAILY_LIMIT
    image_daily_limit: int = DEFAULT_IMAGE_DAILY_LIMIT

    @classmethod
    def from_env(cls, env_file: str | None = ".env") -> "Settings":
        if env_file and os.path.exists(env_file):
            load_dotenv(env_file, override=False)
        e = os.environ.get
        handle = (e("IG_HANDLE") or "").strip()
        if handle and not handle.startswith("@"):
            handle = "@" + handle
        return cls(
            telegram_bot_token=e("TELEGRAM_BOT_TOKEN", ""),
            telegram_chat_id=str(e("TELEGRAM_CHAT_ID", "")).strip(),
            gemini_api_key=e("GEMINI_API_KEY", ""),
            gemini_model=e("GEMINI_MODEL") or cls.gemini_model,
            cf_account_id=e("CF_ACCOUNT_ID", ""),
            cf_api_token=e("CF_API_TOKEN", ""),
            cf_kv_namespace_id=e("CF_KV_NAMESPACE_ID", "").strip(),
            cf_kv_api_token=e("CF_KV_API_TOKEN", "") or e("CF_API_TOKEN", ""),
            trigger_source=e("TRIGGER_SOURCE", "").strip().lower(),
            google_service_account_json=e("GOOGLE_SERVICE_ACCOUNT_JSON", ""),
            sheet_id=e("SHEET_ID", ""),
            meta_page_token=e("META_PAGE_ACCESS_TOKEN", ""),
            page_id=e("PAGE_ID", ""),
            ig_user_id=e("IG_USER_ID", ""),
            graph_api_version=e("GRAPH_API_VERSION") or cls.graph_api_version,
            github_token=e("GITHUB_TOKEN", ""),
            github_repository=e("GITHUB_REPOSITORY", ""),
            github_branch=e("GITHUB_BRANCH") or e("GITHUB_REF_NAME") or "main",
            page_name=e("PAGE_NAME", ""),
            ig_handle=handle,
            watermark=_bool(e("WATERMARK"), True),
            flux_steps=max(1, min(8, _int(e("FLUX_STEPS"), 8))),
            gemini_daily_limit=_int(e("GEMINI_DAILY_LIMIT"), DEFAULT_GEMINI_DAILY_LIMIT),
            image_daily_limit=_int(e("IMAGE_DAILY_LIMIT"), DEFAULT_IMAGE_DAILY_LIMIT),
        )

    def missing(self, group: str) -> list[str]:
        return [name.upper() for name in REQUIRED_FOR[group] if not getattr(self, name)]

    def service_account_info(self) -> dict:
        """Accepts the service-account JSON as raw JSON or base64."""
        raw = self.google_service_account_json.strip()
        if not raw.startswith("{"):
            raw = base64.b64decode(raw).decode("utf-8")
        return json.loads(raw)

    def __repr__(self) -> str:  # never print secrets
        safe = {"gemini_model", "graph_api_version", "github_repository", "github_branch",
                "page_name", "ig_handle", "watermark", "flux_steps"}
        parts = [f"{f.name}={getattr(self, f.name)!r}" if f.name in safe else f"{f.name}=***"
                 for f in fields(self)]
        return "Settings(" + ", ".join(parts) + ")"
