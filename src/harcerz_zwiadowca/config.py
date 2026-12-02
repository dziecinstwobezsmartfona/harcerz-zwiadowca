"""Settings read from .env. Import this module first so .env is loaded before anything else"""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]  # src/harcerz_zwiadowca/config.py -> project root
load_dotenv(PROJECT_ROOT / ".env")


def _path(name: str, default: str) -> Path:
    """Paths in .env are relative to the project root"""
    p = Path(os.getenv(name) or default).expanduser()
    return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()


HARCERZ_PROFILE_DIR = _path("HARCERZ_PROFILE_DIR", "data/browser-profile")
HARCERZ_MEMORY_DB = _path("HARCERZ_MEMORY_DB", "data/memory.db")
HARCERZ_DEBUG_DIR = _path("HARCERZ_DEBUG_DIR", "data/debug")
BROWSER_PATH = os.getenv("BROWSER_PATH") or None
HARCERZ_HEADLESS = os.getenv("HARCERZ_HEADLESS", "false").strip().lower() in ("1", "true", "yes")
LARGE_MODEL = os.getenv("LARGE_MODEL", "openai:gpt-6.2-sol")
SMALL_MODEL = os.getenv("SMALL_MODEL", "openai:gpt-6-luna")
MAX_SNAPSHOT_CHARS = int(os.getenv("MAX_SNAPSHOT_CHARS", "80000"))
HARCERZ_OUTBOX_DIR = _path("HARCERZ_OUTBOX_DIR", "data/outbox")  # digests waiting for Supabase
SUPABASE_DB_URL = os.getenv("SUPABASE_DB_URL") or None  # session pooler connection string
HARCERZ_MAX_ACCOUNTS = int(os.getenv("HARCERZ_MAX_ACCOUNTS", "50"))
HARCERZ_FOCUS_FILE = _path("HARCERZ_FOCUS_FILE", "config/focus.md")
HARCERZ_MIN_RELEVANCE = int(os.getenv("HARCERZ_MIN_RELEVANCE", "8"))  # posts below this score stay out of the digest

# Websites (platform "web", feeds.py): RSS/Atom feeds, no browser and no model
HARCERZ_WEB_MAX_ARTICLES = int(os.getenv("HARCERZ_WEB_MAX_ARTICLES", "10"))  # new articles per site per run, newest first
HARCERZ_WEB_MAX_AGE_DAYS = int(os.getenv("HARCERZ_WEB_MAX_AGE_DAYS", "14"))  # older feed entries are skipped
HARCERZ_WEB_MAX_CHARS = int(os.getenv("HARCERZ_WEB_MAX_CHARS", "1500"))  # article text kept per post
# sites without a feed: read their listing page, SMALL_MODEL picks the article links (one call per site per run)
HARCERZ_WEB_LISTING_FALLBACK = os.getenv("HARCERZ_WEB_LISTING_FALLBACK", "true").strip().lower() in ("1", "true", "yes")

# Research (platform "research", research.py): saved searches on PubMed and OpenAlex, no browser and no model
HARCERZ_RESEARCH_MAX_ITEMS = int(os.getenv("HARCERZ_RESEARCH_MAX_ITEMS", "20"))  # papers per search per run, newest first
HARCERZ_RESEARCH_MAX_AGE_DAYS = int(os.getenv("HARCERZ_RESEARCH_MAX_AGE_DAYS", "30"))  # how far back a search looks
HARCERZ_RESEARCH_MAX_CHARS = int(os.getenv("HARCERZ_RESEARCH_MAX_CHARS", "1500"))  # text kept per paper
NCBI_API_KEY = os.getenv("NCBI_API_KEY") or None  # optional: PubMed allows 10 requests/s with it instead of 3
OPENALEX_API_KEY = os.getenv("OPENALEX_API_KEY") or None  # required for OpenAlex searches (free: openalex.org/settings/api)

# Weekly account review (review.py): clean-up proposals and discovery of new accounts
HARCERZ_REVIEW_WINDOW_DAYS = int(os.getenv("HARCERZ_REVIEW_WINDOW_DAYS", "28"))  # how far back the review looks
HARCERZ_REVIEW_MIN_CHECKS = int(os.getenv("HARCERZ_REVIEW_MIN_CHECKS", "7"))  # checks needed before judging an account
HARCERZ_DISCOVERY_MAX_CANDIDATES = int(os.getenv("HARCERZ_DISCOVERY_MAX_CANDIDATES", "10"))  # browser visits per review
HARCERZ_DISCOVERY_MAX_WEB_CANDIDATES = int(os.getenv("HARCERZ_DISCOVERY_MAX_WEB_CANDIDATES", "10"))  # no browser: cheap
SERPER_API_KEY = os.getenv("SERPER_API_KEY") or None  # web search for discovery (serper.dev); without it: snowball only

# HTTP API (api.py), deployed separately
# Its own connection string (the restricted harcerz_api role, sql/api_role.sql); without it, SUPABASE_DB_URL
HARCERZ_API_DB_URL = os.getenv("HARCERZ_API_DB_URL") or SUPABASE_DB_URL
HARCERZ_API_TOKENS = os.getenv("HARCERZ_API_TOKENS", "")  # "client:scope:token,..." with scope ro or rw (parsed in api.py)
HARCERZ_API_POOL_MAX = int(os.getenv("HARCERZ_API_POOL_MAX", "4"))  # pooled DB connections (the pooler has a small limit)
