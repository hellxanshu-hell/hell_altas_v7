"""
geo.py
------
Loads the existing data/countries.json and data/cities.json datasets and
exposes normalization + validation helpers used by the game engine.

This module intentionally does NOT recreate or modify the JSON data
files - it only reads them. It is tolerant of a few common JSON shapes
so it works with whatever format the existing datasets are already in:

    ["Country One", "Country Two", ...]
    [{"name": "Country One"}, {"name": "Country Two"}, ...]
    {"countries": ["Country One", ...]}
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from config import CITIES_FILE, COUNTRIES_FILE

logger = logging.getLogger("atlas_bot.geo")


# --------------------------------------------------------------------------
# Normalization
# --------------------------------------------------------------------------
_WHITESPACE_RE = re.compile(r"\s+")
_NON_ALPHA_RE = re.compile(r"[^a-z\s]")


def strip_accents(text: str) -> str:
    """Remove diacritics, e.g. 'São Paulo' -> 'Sao Paulo'."""
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def normalize(text: str) -> str:
    """
    Canonical form used for comparisons/duplicate checks:
    lowercase, accents stripped, punctuation removed, whitespace collapsed.
    """
    text = strip_accents(text).lower().strip()
    text = _NON_ALPHA_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text


def last_letter(text: str) -> str | None:
    """
    Return the last alphabetic character of a normalized answer, used to
    determine the required starting letter for the next player in
    Classic Atlas. Returns None if the string has no letters.
    """
    norm = normalize(text)
    for ch in reversed(norm.replace(" ", "")):
        if ch.isalpha():
            return ch
    return None


def first_letter(text: str) -> str | None:
    """Return the first alphabetic character of a normalized answer."""
    norm = normalize(text)
    for ch in norm.replace(" ", ""):
        if ch.isalpha():
            return ch
    return None


# --------------------------------------------------------------------------
# Dataset loading
# --------------------------------------------------------------------------
_NAME_KEYS = ("name", "country", "city", "title")


def _extract_names(raw: object) -> list[str]:
    """Pull a flat list of display names out of a loosely-shaped JSON value."""
    if isinstance(raw, dict):
        for key in ("countries", "cities", "data", "items", "results"):
            if key in raw and isinstance(raw[key], list):
                raw = raw[key]
                break
        else:
            # Dict of name -> metadata
            raw = list(raw.keys())

    names: list[str] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                if item.strip():
                    names.append(item.strip())
            elif isinstance(item, dict):
                for key in _NAME_KEYS:
                    if key in item and isinstance(item[key], str):
                        names.append(item[key].strip())
                        break
    return names


def _load_names(path: Path) -> list[str]:
    if not path.exists():
        logger.warning("Data file not found: %s", path)
        return []
    with open(path, "r", encoding="utf-8") as fh:
        raw = json.load(fh)
    names = _extract_names(raw)
    logger.info("Loaded %d entries from %s", len(names), path.name)
    return names


@dataclass(frozen=True)
class GeoEntry:
    display_name: str
    normalized: str
    kind: str  # "country" or "city"


class GeoDatabase:
    """In-memory lookup of valid countries/cities for answer validation."""

    def __init__(self, countries_path: Path = COUNTRIES_FILE, cities_path: Path = CITIES_FILE):
        self._entries: dict[str, GeoEntry] = {}
        self._load(countries_path, "country")
        self._load(cities_path, "city")
        logger.info(
            "GeoDatabase ready with %d unique valid answers", len(self._entries)
        )

    def _load(self, path: Path, kind: str) -> None:
        for display_name in _load_names(path):
            norm = normalize(display_name)
            if not norm:
                continue
            # First occurrence wins if a name appears in both files.
            self._entries.setdefault(norm, GeoEntry(display_name, norm, kind))

    def is_valid(self, answer: str) -> bool:
        return normalize(answer) in self._entries

    def display_name(self, answer: str) -> str:
        entry = self._entries.get(normalize(answer))
        return entry.display_name if entry else answer

    def kind_of(self, answer: str) -> str | None:
        entry = self._entries.get(normalize(answer))
        return entry.kind if entry else None

    def words_starting_with(self, letter: str, limit: int = 5) -> list[str]:
        letter = letter.lower()
        matches = [
            e.display_name
            for e in self._entries.values()
            if e.normalized.startswith(letter)
        ]
        return matches[:limit]

    def __len__(self) -> int:
        return len(self._entries)


# Module-level singleton - loaded once at import time and reused everywhere.
geo_db = GeoDatabase()
