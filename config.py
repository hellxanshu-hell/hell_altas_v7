"""
config.py
---------
Central configuration for Atlas Bot V2.

All environment-dependent values live here so the rest of the codebase
never touches `os.environ` directly. This keeps deployment (e.g. Railway)
simple: set the variables below in the environment and nothing else
needs to change.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path


# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"

COUNTRIES_FILE = DATA_DIR / "countries.json"
CITIES_FILE = DATA_DIR / "cities.json"

DB_PATH = os.environ.get("ATLAS_DB_PATH", str(BASE_DIR / "atlas_bot.db"))


# --------------------------------------------------------------------------
# Telegram / bot settings
# --------------------------------------------------------------------------
BOT_TOKEN = os.environ.get("ATLAS_BOT_TOKEN")

# Telegram user ID of the bot owner. Only this ID may use admin commands.
# Accepts ADMIN_ID or ADMIN_TELEGRAM_ID for convenience.
_admin_raw = os.environ.get("ADMIN_ID") or os.environ.get("ADMIN_TELEGRAM_ID")
try:
    ADMIN_ID: int | None = int(_admin_raw) if _admin_raw else None
except ValueError:
    ADMIN_ID = None


# --------------------------------------------------------------------------
# Gameplay settings
# --------------------------------------------------------------------------
TURN_TIMEOUT_SECONDS = int(os.environ.get("ATLAS_TURN_TIMEOUT", "30"))
LOBBY_COUNTDOWN_SECONDS = int(os.environ.get("ATLAS_LOBBY_TIMEOUT", "60"))
MIN_PLAYERS_TO_START = int(os.environ.get("ATLAS_MIN_PLAYERS", "2"))
MAX_PLAYERS_PER_GAME = int(os.environ.get("ATLAS_MAX_PLAYERS", "20"))


# --------------------------------------------------------------------------
# Logging
# --------------------------------------------------------------------------
def setup_logging() -> logging.Logger:
    """Configure application-wide logging and return the root bot logger."""
    log_level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    log_level = getattr(logging, log_level_name, logging.INFO)

    logging.basicConfig(
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        level=log_level,
        stream=sys.stdout,
    )

    # Quiet down noisy third-party loggers, keep our own at the chosen level.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.INFO)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)

    return logging.getLogger("atlas_bot")


def validate_config() -> None:
    """Fail fast with a clear error if required configuration is missing."""
    problems = []
    if not BOT_TOKEN:
        problems.append(
            "ATLAS_BOT_TOKEN environment variable is not set. "
            "Get a token from @BotFather and set it before starting the bot."
        )
    if ADMIN_ID is None:
        problems.append(
            "ADMIN_ID environment variable is not set. "
            "Set it to your personal Telegram user ID to unlock admin commands."
        )
    if not COUNTRIES_FILE.exists():
        problems.append(f"Missing data file: {COUNTRIES_FILE}")
    if not CITIES_FILE.exists():
        problems.append(f"Missing data file: {CITIES_FILE}")

    if problems:
        message = "Configuration error(s):\n- " + "\n- ".join(problems)
        raise RuntimeError(message)
