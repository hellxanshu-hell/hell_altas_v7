"""
database.py
-----------
SQLite persistence layer for Atlas Bot V2.

A single Database instance wraps a sqlite3 connection (check_same_thread=False)
guarded by a threading.Lock, since python-telegram-bot's default executor can
call into this from more than one worker thread at a time. All access from
the rest of the codebase goes through this class - no other module should
touch sqlite3 directly.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator, Optional

logger = logging.getLogger("atlas_bot.database")


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id         INTEGER PRIMARY KEY,
    username        TEXT,
    first_name      TEXT,
    joined_at       INTEGER NOT NULL,
    is_banned       INTEGER NOT NULL DEFAULT 0,
    games_played    INTEGER NOT NULL DEFAULT 0,
    wins            INTEGER NOT NULL DEFAULT 0,
    losses          INTEGER NOT NULL DEFAULT 0,
    current_streak  INTEGER NOT NULL DEFAULT 0,
    longest_streak  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS games (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id         INTEGER NOT NULL,
    mode            TEXT NOT NULL,
    winner_id       INTEGER,
    players_count   INTEGER NOT NULL,
    started_at      INTEGER NOT NULL,
    ended_at        INTEGER
);

CREATE TABLE IF NOT EXISTS admin_settings (
    key             TEXT PRIMARY KEY,
    value           TEXT
);
"""


@dataclass
class UserStats:
    user_id: int
    username: Optional[str]
    first_name: Optional[str]
    games_played: int
    wins: int
    losses: int
    current_streak: int
    longest_streak: int

    @property
    def win_rate(self) -> float:
        if self.games_played == 0:
            return 0.0
        return round((self.wins / self.games_played) * 100, 1)


class Database:
    def __init__(self, db_path: str):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._init_schema()
        logger.info("Database initialized at %s", db_path)

    def _init_schema(self) -> None:
        with self._cursor() as cur:
            cur.executescript(SCHEMA)

    @contextmanager
    def _cursor(self) -> Iterator[sqlite3.Cursor]:
        with self._lock:
            cur = self._conn.cursor()
            try:
                yield cur
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            finally:
                cur.close()

    # ----------------------------------------------------------------
    # Users
    # ----------------------------------------------------------------
    def user_exists(self, user_id: int) -> bool:
        with self._cursor() as cur:
            cur.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,))
            return cur.fetchone() is not None

    def upsert_user(self, user_id: int, username: Optional[str], first_name: Optional[str]) -> bool:
        """
        Insert the user if new, otherwise refresh their username/first_name.
        Returns True if this was a brand-new user.
        """
        is_new = not self.user_exists(user_id)
        with self._cursor() as cur:
            if is_new:
                cur.execute(
                    """
                    INSERT INTO users (user_id, username, first_name, joined_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (user_id, username, first_name, int(time.time())),
                )
            else:
                cur.execute(
                    "UPDATE users SET username = ?, first_name = ? WHERE user_id = ?",
                    (username, first_name, user_id),
                )
        return is_new

    def is_banned(self, user_id: int) -> bool:
        with self._cursor() as cur:
            cur.execute("SELECT is_banned FROM users WHERE user_id = ?", (user_id,))
            row = cur.fetchone()
            return bool(row["is_banned"]) if row else False

    def set_banned(self, user_id: int, banned: bool) -> bool:
        with self._cursor() as cur:
            cur.execute(
                "UPDATE users SET is_banned = ? WHERE user_id = ?",
                (1 if banned else 0, user_id),
            )
            return cur.rowcount > 0

    def get_all_user_ids(self) -> list[int]:
        with self._cursor() as cur:
            cur.execute("SELECT user_id FROM users")
            return [row["user_id"] for row in cur.fetchall()]

    def get_user_count(self) -> int:
        with self._cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM users")
            return cur.fetchone()["c"]

    def get_banned_count(self) -> int:
        with self._cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM users WHERE is_banned = 1")
            return cur.fetchone()["c"]

    def list_users(self, limit: int = 50) -> list[sqlite3.Row]:
        with self._cursor() as cur:
            cur.execute(
                "SELECT * FROM users ORDER BY joined_at DESC LIMIT ?", (limit,)
            )
            return cur.fetchall()

    def get_user_stats(self, user_id: int) -> Optional[UserStats]:
        with self._cursor() as cur:
            cur.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
            row = cur.fetchone()
        if row is None:
            return None
        return UserStats(
            user_id=row["user_id"],
            username=row["username"],
            first_name=row["first_name"],
            games_played=row["games_played"],
            wins=row["wins"],
            losses=row["losses"],
            current_streak=row["current_streak"],
            longest_streak=row["longest_streak"],
        )

    # ----------------------------------------------------------------
    # Game results
    # ----------------------------------------------------------------
    def record_result(self, user_id: int, won: bool) -> None:
        """Update a single player's aggregate stats after a game ends."""
        with self._cursor() as cur:
            cur.execute("SELECT current_streak, longest_streak FROM users WHERE user_id = ?", (user_id,))
            row = cur.fetchone()
            if row is None:
                # Safety net: make sure the user row exists.
                cur.execute(
                    "INSERT INTO users (user_id, joined_at) VALUES (?, ?)",
                    (user_id, int(time.time())),
                )
                current_streak, longest_streak = 0, 0
            else:
                current_streak, longest_streak = row["current_streak"], row["longest_streak"]

            if won:
                new_streak = current_streak + 1
                new_longest = max(longest_streak, new_streak)
                cur.execute(
                    """
                    UPDATE users
                    SET games_played = games_played + 1,
                        wins = wins + 1,
                        current_streak = ?,
                        longest_streak = ?
                    WHERE user_id = ?
                    """,
                    (new_streak, new_longest, user_id),
                )
            else:
                cur.execute(
                    """
                    UPDATE users
                    SET games_played = games_played + 1,
                        losses = losses + 1,
                        current_streak = 0
                    WHERE user_id = ?
                    """,
                    (user_id,),
                )

    def start_game_log(self, chat_id: int, mode: str, players_count: int) -> int:
        with self._cursor() as cur:
            cur.execute(
                """
                INSERT INTO games (chat_id, mode, players_count, started_at)
                VALUES (?, ?, ?, ?)
                """,
                (chat_id, mode, players_count, int(time.time())),
            )
            return cur.lastrowid

    def finish_game_log(self, game_log_id: int, winner_id: Optional[int]) -> None:
        with self._cursor() as cur:
            cur.execute(
                "UPDATE games SET winner_id = ?, ended_at = ? WHERE id = ?",
                (winner_id, int(time.time()), game_log_id),
            )

    def get_games_played_count(self) -> int:
        with self._cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM games")
            return cur.fetchone()["c"]

    def get_recent_games(self, limit: int = 10) -> list[sqlite3.Row]:
        with self._cursor() as cur:
            cur.execute(
                "SELECT * FROM games ORDER BY id DESC LIMIT ?", (limit,)
            )
            return cur.fetchall()

    # ----------------------------------------------------------------
    # Leaderboard
    # ----------------------------------------------------------------
    def get_leaderboard(self, limit: int = 10) -> list[sqlite3.Row]:
        with self._cursor() as cur:
            cur.execute(
                """
                SELECT user_id, username, first_name, games_played, wins, losses,
                       longest_streak,
                       (CAST(wins AS FLOAT) / games_played) AS win_ratio
                FROM users
                WHERE games_played > 0
                ORDER BY wins DESC, win_ratio DESC
                LIMIT ?
                """,
                (limit,),
            )
            return cur.fetchall()

    # ----------------------------------------------------------------
    # Admin settings (generic key/value store)
    # ----------------------------------------------------------------
    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self._cursor() as cur:
            cur.execute("SELECT value FROM admin_settings WHERE key = ?", (key,))
            row = cur.fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._cursor() as cur:
            cur.execute(
                """
                INSERT INTO admin_settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def close(self) -> None:
        self._conn.close()
