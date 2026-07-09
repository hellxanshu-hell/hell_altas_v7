"""
handlers.py
-----------
All user-facing Telegram handlers: onboarding, lobby management, the two
game modes, the turn/timeout loop, and player-facing stats commands.

Admin-only handlers live in admin.py.
"""

from __future__ import annotations

import html
import logging

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
    User,
)
from telegram.constants import ChatType, ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

import config
from database import Database
from game import AnswerResult, GameMode, GameStatus, game_manager
from geo import geo_db

logger = logging.getLogger("atlas_bot.handlers")


def _job_name(chat_id: int, suffix: str) -> str:
    return f"atlas:{chat_id}:{suffix}"


def _cancel_jobs(context: ContextTypes.DEFAULT_TYPE, chat_id: int, suffix: str) -> None:
    for job in context.job_queue.get_jobs_by_name(_job_name(chat_id, suffix)):
        job.schedule_removal()


def mention(user_id: int, name: str) -> str:
    safe_name = html.escape(name or "Player")
    return f'<a href="tg://user?id={user_id}">{safe_name}</a>'


def display_name(user: User) -> str:
    return user.full_name or user.username or f"user_{user.id}"


# ==========================================================================
# Onboarding
# ==========================================================================
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.bot_data["db"]
    user = update.effective_user
    if user is None:
        return

    is_new = db.upsert_user(user.id, user.username, user.first_name)

    if is_new and config.ADMIN_ID:
        info = (
            "🆕 <b>New Atlas Bot user</b>\n"
            f"Name: {html.escape(user.full_name or '-')}\n"
            f"Username: @{html.escape(user.username) if user.username else '-'}\n"
            f"Telegram ID: <code>{user.id}</code>"
        )
        try:
            await context.bot.send_message(
                chat_id=config.ADMIN_ID, text=info, parse_mode=ParseMode.HTML
            )
        except TelegramError:
            logger.exception("Failed to notify admin about new user %s", user.id)

    if db.is_banned(user.id):
        await update.effective_message.reply_text(
            "🚫 You have been banned from using this bot."
        )
        return

    welcome = (
        "🌍 <b>Welcome to Atlas Bot V2!</b>\n\n"
        "Play the classic geography word game with friends in a group chat.\n\n"
        "<b>Game modes</b>\n"
        "• /startatlas — Classic Atlas (chain the last letter)\n"
        "• /atlasfreestyle — Freestyle Atlas (any valid place, no chain)\n\n"
        "<b>Other commands</b>\n"
        "• /endgame — stop the current game (host or group admins)\n"
        "• /userscore — your personal stats\n"
        "• /top — leaderboard\n\n"
        "Add me to a group and start a game to play!"
    )
    await update.effective_message.reply_text(welcome, parse_mode=ParseMode.HTML)


# ==========================================================================
# Lobby creation
# ==========================================================================
def _lobby_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Join", callback_data="atlas:join"),
                InlineKeyboardButton("🚀 Force Start", callback_data="atlas:forcestart"),
            ]
        ]
    )


def _lobby_text(game, mode_label: str) -> str:
    names = "\n".join(f"  {i+1}. {html.escape(p.name)}" for i, p in enumerate(game.players))
    return (
        f"🌍 <b>{mode_label} Atlas — Lobby Open</b>\n\n"
        f"Host: {mention(game.host_id, next((p.name for p in game.players if p.user_id == game.host_id), 'Host'))}\n"
        f"Players ({game.player_count()}):\n{names}\n\n"
        f"Tap <b>Join</b> to play. The host can tap <b>Force Start</b> any time.\n"
        f"The lobby auto-starts in {config.LOBBY_COUNTDOWN_SECONDS}s if there are enough players."
    )


async def _create_lobby(update: Update, context: ContextTypes.DEFAULT_TYPE, mode: GameMode) -> None:
    chat = update.effective_chat
    user = update.effective_user
    db: Database = context.bot_data["db"]

    if chat.type == ChatType.PRIVATE:
        await update.effective_message.reply_text(
            "Atlas games are played in group chats. Add me to a group first!"
        )
        return

    if db.is_banned(user.id):
        await update.effective_message.reply_text("🚫 You are banned from playing.")
        return

    if game_manager.has_active_game(chat.id):
        await update.effective_message.reply_text(
            "A game is already in progress or lobby is open in this chat. "
            "Use /endgame to stop it first."
        )
        return

    game = game_manager.create(chat.id, user.id, display_name(user), mode)
    mode_label = "Classic" if mode == GameMode.CLASSIC else "Freestyle"

    message = await update.effective_message.reply_text(
        _lobby_text(game, mode_label),
        parse_mode=ParseMode.HTML,
        reply_markup=_lobby_keyboard(),
    )
    game.lobby_message_id = message.message_id

    context.job_queue.run_once(
        lobby_timeout_callback,
        when=config.LOBBY_COUNTDOWN_SECONDS,
        chat_id=chat.id,
        name=_job_name(chat.id, "lobby"),
    )


async def startatlas_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _create_lobby(update, context, GameMode.CLASSIC)


async def atlasfreestyle_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _create_lobby(update, context, GameMode.FREESTYLE)


# ==========================================================================
# Lobby callbacks (Join / Force Start)
# ==========================================================================
async def lobby_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    chat = update.effective_chat
    user = update.effective_user
    db: Database = context.bot_data["db"]

    game = game_manager.get(chat.id)
    if game is None or game.status != GameStatus.LOBBY:
        await query.answer("This lobby is no longer active.", show_alert=True)
        return

    action = query.data.split(":", 1)[1]

    if action == "join":
        if db.is_banned(user.id):
            await query.answer("You are banned from playing.", show_alert=True)
            return
        if game.player_count() >= config.MAX_PLAYERS_PER_GAME:
            await query.answer("This lobby is full.", show_alert=True)
            return
        added = game.add_player(user.id, display_name(user))
        if not added:
            await query.answer("You already joined!", show_alert=False)
            return
        await query.answer("You joined the game!")
        mode_label = "Classic" if game.mode == GameMode.CLASSIC else "Freestyle"
        try:
            await context.bot.edit_message_text(
                chat_id=chat.id,
                message_id=game.lobby_message_id,
                text=_lobby_text(game, mode_label),
                parse_mode=ParseMode.HTML,
                reply_markup=_lobby_keyboard(),
            )
        except TelegramError:
            pass
        return

    if action == "forcestart":
        if user.id != game.host_id:
            await query.answer("Only the game host can force start.", show_alert=True)
            return
        await query.answer("Starting the game!")
        _cancel_jobs(context, chat.id, "lobby")
        await _begin_game(context, chat.id)
        return

    await query.answer()


async def lobby_timeout_callback(context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = context.job.chat_id
    game = game_manager.get(chat_id)
    if game is None or game.status != GameStatus.LOBBY:
        return
    await _begin_game(context, chat_id)


async def _begin_game(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    db: Database = context.bot_data["db"]
    game = game_manager.get(chat_id)
    if game is None or game.status != GameStatus.LOBBY:
        return

    if game.player_count() < config.MIN_PLAYERS_TO_START:
        game.end()
        game_manager.remove(chat_id)
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                f"Not enough players joined (need at least "
                f"{config.MIN_PLAYERS_TO_START}). Game cancelled."
            ),
        )
        return

    game.start()
    game.game_log_id = db.start_game_log(chat_id, game.mode.value, game.player_count())

    mode_label = "Classic" if game.mode == GameMode.CLASSIC else "Freestyle"
    rules = (
        "Answer with any valid country or city. No duplicates allowed."
        if game.mode == GameMode.FREESTYLE
        else "Each answer must start with the last letter of the previous answer. No duplicates."
    )
    order = ", ".join(p.name for p in game.players)
    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            f"🎮 <b>{mode_label} Atlas has started!</b>\n"
            f"{rules}\n\n"
            f"Turn order: {html.escape(order)}\n"
            f"You have {config.TURN_TIMEOUT_SECONDS}s per turn."
        ),
        parse_mode=ParseMode.HTML,
    )
    await _announce_turn(context, chat_id)


# ==========================================================================
# Turn loop
# ==========================================================================
async def _announce_turn(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    game = game_manager.get(chat_id)
    if game is None or game.status != GameStatus.RUNNING:
        return

    current = game.current_player()
    if current is None:
        return

    letter_hint = ""
    if game.mode == GameMode.CLASSIC and game.last_letter:
        letter_hint = f"\nMust start with the letter: <b>{game.last_letter.upper()}</b>"

    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            f"👉 {mention(current.user_id, current.name)}'s turn!"
            f"{letter_hint}\n"
            f"⏱ You have {config.TURN_TIMEOUT_SECONDS} seconds."
        ),
        parse_mode=ParseMode.HTML,
    )

    _cancel_jobs(context, chat_id, "turn")
    context.job_queue.run_once(
        turn_timeout_callback,
        when=config.TURN_TIMEOUT_SECONDS,
        chat_id=chat_id,
        name=_job_name(chat_id, "turn"),
    )


async def turn_timeout_callback(context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = context.job.chat_id
    game = game_manager.get(chat_id)
    if game is None or game.status != GameStatus.RUNNING:
        return

    eliminated, _next_player = game.eliminate_current()
    if eliminated is None:
        return

    await context.bot.send_message(
        chat_id=chat_id,
        text=f"⏰ {mention(eliminated.user_id, eliminated.name)} ran out of time and is eliminated!",
        parse_mode=ParseMode.HTML,
    )

    if game.is_over():
        await _finish_game(context, chat_id)
        return

    await _announce_turn(context, chat_id)


async def game_answer_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handles plain-text messages in group chats as potential game answers."""
    chat = update.effective_chat
    user = update.effective_user
    message = update.effective_message
    if chat is None or user is None or message is None or not message.text:
        return

    game = game_manager.get(chat.id)
    if game is None or game.status != GameStatus.RUNNING:
        return

    current = game.current_player()
    if current is None or current.user_id != user.id:
        # Not this player's turn - ignore silently so normal chat isn't disrupted.
        return

    result, next_player = game.submit_answer(user.id, message.text)

    if result == AnswerResult.INVALID_WORD:
        await message.reply_text("❌ Not a recognized country or city. Try again.")
        return
    if result == AnswerResult.DUPLICATE:
        await message.reply_text("❌ That answer has already been used. Try again.")
        return
    if result == AnswerResult.WRONG_LETTER:
        await message.reply_text(
            f"❌ Your answer must start with '{game.last_letter.upper()}'. Try again."
        )
        return
    if result != AnswerResult.OK:
        return

    display = geo_db.display_name(message.text)
    await message.reply_text(f"✅ {html.escape(display)} accepted!")

    if game.is_over():
        await _finish_game(context, chat.id)
        return

    await _announce_turn(context, chat.id)


# ==========================================================================
# Ending a game
# ==========================================================================
async def _finish_game(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    db: Database = context.bot_data["db"]
    game = game_manager.get(chat_id)
    if game is None:
        return

    _cancel_jobs(context, chat_id, "turn")
    _cancel_jobs(context, chat_id, "lobby")

    winner = game.winner()
    for player in game.players:
        db.record_result(player.user_id, won=(winner is not None and player.user_id == winner.user_id))

    if game.game_log_id is not None:
        db.finish_game_log(game.game_log_id, winner.user_id if winner else None)

    if winner:
        text = f"🏆 {mention(winner.user_id, winner.name)} wins the game!"
    else:
        text = "Game over — no winner."

    game.end()
    game_manager.remove(chat_id)
    await context.bot.send_message(chat_id=chat_id, text=text, parse_mode=ParseMode.HTML)


async def endgame_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    user = update.effective_user

    game = game_manager.get(chat.id)
    if game is None or game.status == GameStatus.ENDED:
        await update.effective_message.reply_text("There is no active game in this chat.")
        return

    is_host = user.id == game.host_id
    is_group_admin = False
    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        try:
            member = await context.bot.get_chat_member(chat.id, user.id)
            is_group_admin = member.status in ("administrator", "creator")
        except TelegramError:
            is_group_admin = False

    if not (is_host or is_group_admin):
        await update.effective_message.reply_text(
            "Only the game host or a group admin can end the game."
        )
        return

    _cancel_jobs(context, chat.id, "turn")
    _cancel_jobs(context, chat.id, "lobby")
    game.end()
    game_manager.remove(chat.id)
    await update.effective_message.reply_text("🛑 The game has been stopped.")


async def handle_leave_or_left(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Tracks players leaving the group chat. If the host leaves before the
    game starts, host is transferred to the next joined player.
    """
    chat = update.effective_chat
    left_member = update.effective_message.left_chat_member if update.effective_message else None
    if chat is None or left_member is None:
        return

    game = game_manager.get(chat.id)
    if game is None or game.status != GameStatus.LOBBY:
        return

    if not game.has_player(left_member.id):
        return

    old_host = game.host_id
    new_host = game.remove_player(left_member.id)

    if new_host is None:
        game.end()
        game_manager.remove(chat.id)
        await context.bot.send_message(chat_id=chat.id, text="Lobby closed — all players left.")
        return

    if old_host == left_member.id and new_host != old_host:
        new_host_player = next(p for p in game.players if p.user_id == new_host)
        await context.bot.send_message(
            chat_id=chat.id,
            text=f"👑 The host left. {mention(new_host, new_host_player.name)} is now the host.",
            parse_mode=ParseMode.HTML,
        )


# ==========================================================================
# Stats commands
# ==========================================================================
async def userscore_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.bot_data["db"]
    user = update.effective_user
    stats = db.get_user_stats(user.id)

    if stats is None or stats.games_played == 0:
        await update.effective_message.reply_text(
            "You haven't played any games yet. Start one with /startatlas!"
        )
        return

    text = (
        f"📊 <b>Stats for {html.escape(display_name(user))}</b>\n\n"
        f"Games played: {stats.games_played}\n"
        f"Wins: {stats.wins}\n"
        f"Losses: {stats.losses}\n"
        f"Win rate: {stats.win_rate}%\n"
        f"Current streak: {stats.current_streak}\n"
        f"Longest streak: {stats.longest_streak}"
    )
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)


async def top_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.bot_data["db"]
    rows = db.get_leaderboard(limit=10)

    if not rows:
        await update.effective_message.reply_text("No games have been played yet.")
        return

    lines = ["🏆 <b>Atlas Bot Leaderboard</b>\n"]
    for i, row in enumerate(rows, start=1):
        name = row["first_name"] or row["username"] or f"user_{row['user_id']}"
        games = row["games_played"]
        wins = row["wins"]
        win_rate = round((wins / games) * 100, 1) if games else 0.0
        lines.append(f"{i}. {html.escape(name)} — {wins}W / {games}G ({win_rate}%)")

    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
