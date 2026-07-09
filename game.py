"""
game.py
-------
Pure game-state logic for Atlas Bot V2, independent of Telegram.

`AtlasGame` models a single lobby/game inside one chat. `GameManager` keeps
track of at most one `AtlasGame` per chat_id at a time. None of this module
talks to the Telegram API or the database directly - handlers.py owns that
wiring, which keeps this module easy to test and reason about.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional

from geo import first_letter, geo_db, last_letter, normalize

logger = logging.getLogger("atlas_bot.game")


class GameMode(str, Enum):
    CLASSIC = "classic"
    FREESTYLE = "freestyle"


class GameStatus(str, Enum):
    LOBBY = "lobby"
    RUNNING = "running"
    ENDED = "ended"


class AnswerResult(str, Enum):
    OK = "ok"
    NOT_YOUR_TURN = "not_your_turn"
    INVALID_WORD = "invalid_word"
    DUPLICATE = "duplicate"
    WRONG_LETTER = "wrong_letter"
    GAME_NOT_RUNNING = "game_not_running"


@dataclass
class Player:
    user_id: int
    name: str
    eliminated: bool = False


@dataclass
class AtlasGame:
    chat_id: int
    host_id: int
    mode: GameMode
    players: list[Player] = field(default_factory=list)
    status: GameStatus = GameStatus.LOBBY
    turn_index: int = 0
    used_words: set[str] = field(default_factory=set)
    last_letter: Optional[str] = None
    game_log_id: Optional[int] = None
    lobby_message_id: Optional[int] = None

    # ------------------------------------------------------------------
    # Lobby management
    # ------------------------------------------------------------------
    def add_player(self, user_id: int, name: str) -> bool:
        """Returns False if the player is already in the lobby."""
        if self.has_player(user_id):
            return False
        self.players.append(Player(user_id=user_id, name=name))
        return True

    def has_player(self, user_id: int) -> bool:
        return any(p.user_id == user_id for p in self.players)

    def remove_player(self, user_id: int) -> Optional[int]:
        """
        Remove a player from the lobby (pre-game only). If they were the
        host, transfers host to the next-joined remaining player.
        Returns the new host_id, or None if the lobby is now empty.
        """
        self.players = [p for p in self.players if p.user_id != user_id]
        if not self.players:
            return None
        if self.host_id == user_id:
            self.host_id = self.players[0].user_id
        return self.host_id

    def player_count(self) -> int:
        return len(self.players)

    # ------------------------------------------------------------------
    # Turn / elimination management
    # ------------------------------------------------------------------
    def active_players(self) -> list[Player]:
        return [p for p in self.players if not p.eliminated]

    def current_player(self) -> Optional[Player]:
        if not self.players:
            return None
        return self.players[self.turn_index]

    def start(self) -> None:
        self.status = GameStatus.RUNNING
        self.turn_index = 0
        # Make sure the starting player isn't somehow already eliminated.
        while self.players and self.players[self.turn_index].eliminated:
            self.turn_index = (self.turn_index + 1) % len(self.players)

    def _advance_index(self) -> Optional[Player]:
        """Move turn_index to the next non-eliminated player and return them."""
        n = len(self.players)
        if n == 0:
            return None
        for _ in range(n):
            self.turn_index = (self.turn_index + 1) % n
            candidate = self.players[self.turn_index]
            if not candidate.eliminated:
                return candidate
        return None

    def submit_answer(self, user_id: int, raw_text: str) -> tuple[AnswerResult, Optional[Player]]:
        """
        Validate `raw_text` as the current player's answer.

        Returns (AnswerResult, next_player). `next_player` is only populated
        when the answer is accepted (AnswerResult.OK), and represents whose
        turn it is now.
        """
        if self.status != GameStatus.RUNNING:
            return AnswerResult.GAME_NOT_RUNNING, None

        current = self.current_player()
        if current is None or current.user_id != user_id:
            return AnswerResult.NOT_YOUR_TURN, None

        norm = normalize(raw_text)
        if not norm:
            return AnswerResult.INVALID_WORD, None

        if not geo_db.is_valid(raw_text):
            return AnswerResult.INVALID_WORD, None

        if norm in self.used_words:
            return AnswerResult.DUPLICATE, None

        if self.mode == GameMode.CLASSIC and self.last_letter is not None:
            answer_first = first_letter(raw_text)
            if answer_first != self.last_letter:
                return AnswerResult.WRONG_LETTER, None

        # Accepted.
        self.used_words.add(norm)
        self.last_letter = last_letter(raw_text)
        next_player = self._advance_index()
        return AnswerResult.OK, next_player

    def eliminate_current(self) -> tuple[Optional[Player], Optional[Player]]:
        """
        Eliminate whoever's turn it currently is (used on timeout).
        Returns (eliminated_player, next_player_or_None).
        """
        current = self.current_player()
        if current is None:
            return None, None
        current.eliminated = True
        next_player = self._advance_index()
        # If advancing looped back to the same (now eliminated) player,
        # there's nobody left.
        if next_player is not None and next_player.eliminated:
            next_player = None
        return current, next_player

    def is_over(self) -> bool:
        return len(self.active_players()) <= 1

    def winner(self) -> Optional[Player]:
        active = self.active_players()
        if len(active) == 1:
            return active[0]
        return None

    def end(self) -> None:
        self.status = GameStatus.ENDED


class GameManager:
    """Keeps at most one active AtlasGame per chat."""

    def __init__(self) -> None:
        self._games: dict[int, AtlasGame] = {}

    def get(self, chat_id: int) -> Optional[AtlasGame]:
        return self._games.get(chat_id)

    def create(self, chat_id: int, host_id: int, host_name: str, mode: GameMode) -> AtlasGame:
        game = AtlasGame(chat_id=chat_id, host_id=host_id, mode=mode)
        game.players.append(Player(user_id=host_id, name=host_name))
        self._games[chat_id] = game
        return game

    def remove(self, chat_id: int) -> None:
        self._games.pop(chat_id, None)

    def has_active_game(self, chat_id: int) -> bool:
        game = self._games.get(chat_id)
        return game is not None and game.status in (GameStatus.LOBBY, GameStatus.RUNNING)

    def active_game_count(self) -> int:
        return sum(
            1
            for g in self._games.values()
            if g.status in (GameStatus.LOBBY, GameStatus.RUNNING)
        )


# Module-level singleton shared across all handlers.
game_manager = GameManager()
