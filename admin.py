"""
admin.py
--------
Admin-only commands, restricted to the single Telegram user ID configured
as `config.ADMIN_ID`. Every handler in this file re-checks the caller's ID
independently (in addition to the filter applied in bot.py) so this module
is safe even if it's ever wired up differently.
"""

from __future__ import annotations

import html
import logging

from telegram import Update
from telegram.constants import ParseMode
from telegram.error import Forbidden, TelegramError
from telegram.ext import ContextTypes

import config
from database import Database
from game import game_manager
from geo import geo_db

logger = logging.getLogger("atlas_bot.admin")


def _is_admin(user_id: int) -> bool:
    return config.ADMIN_ID is not None and user_id == config.ADMIN_ID


async def _reject_if_not_admin(update: Update) -> bool:
    """Returns True (and replies) if the caller is NOT the admin."""
    user = update.effective_user
    if user is None or not _is_admin(user.id):
        await update.effective_message.reply_text("This command is restricted to the bot admin.")
        return True
    return False


async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_admin(update):
        return

    text = (
        "🛠 <b>Atlas Bot Admin Panel</b>\n\n"
        "/users — recent registered users\n"
        "/stats — global bot statistics\n"
        "/broadcast &lt;message&gt; — message every known user\n"
        "/ban &lt;user_id&gt; — ban a user\n"
        "/unban &lt;user_id&gt; — unban a user\n"
        "/games — recent games log\n"
    )
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)


async def users_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_admin(update):
        return

    db: Database = context.bot_data["db"]
    rows = db.list_users(limit=30)
    total = db.get_user_count()

    if not rows:
        await update.effective_message.reply_text("No users registered yet.")
        return

    lines = [f"👥 <b>Users</b> (showing {len(rows)} of {total})\n"]
    for row in rows:
        name = row["first_name"] or "-"
        username = f"@{row['username']}" if row["username"] else "-"
        banned = " 🚫" if row["is_banned"] else ""
        lines.append(f"<code>{row['user_id']}</code> — {html.escape(name)} ({username}){banned}")

    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_admin(update):
        return

    db: Database = context.bot_data["db"]
    total_users = db.get_user_count()
    banned_users = db.get_banned_count()
    total_games = db.get_games_played_count()

    text = (
        "📈 <b>Global Statistics</b>\n\n"
        f"Total users: {total_users}\n"
        f"Banned users: {banned_users}\n"
        f"Games played: {total_games}\n"
        f"Countries + cities loaded: {len(geo_db)}\n"
        f"Active games right now: {game_manager.active_game_count()}"
    )
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)


async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_admin(update):
        return

    if not context.args:
        await update.effective_message.reply_text("Usage: /broadcast <message>")
        return

    message_text = " ".join(context.args)
    db: Database = context.bot_data["db"]
    user_ids = db.get_all_user_ids()

    sent, failed = 0, 0
    for user_id in user_ids:
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=f"📢 <b>Announcement</b>\n\n{html.escape(message_text)}",
                parse_mode=ParseMode.HTML,
            )
            sent += 1
        except Forbidden:
            failed += 1
        except TelegramError:
            failed += 1

    await update.effective_message.reply_text(
        f"Broadcast complete. Sent: {sent}, failed: {failed}."
    )


async def ban_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_admin(update):
        return

    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("Usage: /ban <user_id>")
        return

    user_id = int(context.args[0])
    db: Database = context.bot_data["db"]
    if not db.user_exists(user_id):
        await update.effective_message.reply_text("That user has never started this bot.")
        return

    db.set_banned(user_id, True)
    await update.effective_message.reply_text(f"🚫 User {user_id} has been banned.")


async def unban_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_admin(update):
        return

    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("Usage: /unban <user_id>")
        return

    user_id = int(context.args[0])
    db: Database = context.bot_data["db"]
    if not db.user_exists(user_id):
        await update.effective_message.reply_text("That user has never started this bot.")
        return

    db.set_banned(user_id, False)
    await update.effective_message.reply_text(f"✅ User {user_id} has been unbanned.")


async def games_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_admin(update):
        return

    db: Database = context.bot_data["db"]
    rows = db.get_recent_games(limit=15)

    if not rows:
        await update.effective_message.reply_text("No games have been played yet.")
        return

    lines = ["🎮 <b>Recent games</b>\n"]
    for row in rows:
        status = "finished" if row["ended_at"] else "in progress"
        winner = f"winner {row['winner_id']}" if row["winner_id"] else "no winner yet"
        lines.append(
            f"#{row['id']} chat={row['chat_id']} mode={row['mode']} "
            f"players={row['players_count']} {status} ({winner})"
        )

    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
