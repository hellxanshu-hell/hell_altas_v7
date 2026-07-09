"""
bot.py
------
Entry point for Atlas Bot V2. Builds the python-telegram-bot Application,
registers every handler, and starts polling. Deploy this file on Railway
(or anywhere) with `python bot.py`; all configuration comes from
environment variables (see config.py / .env.example).
"""

from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import admin
import config
import handlers
from database import Database

logger = logging.getLogger("atlas_bot.bot")


def _is_admin_update(update: Update) -> bool:
    return update.effective_user is not None and update.effective_user.id == config.ADMIN_ID


async def _admin_gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Runs before every admin command. Non-admins get a rejection message and
    the update stops propagating to the real admin handler.
    """
    if not _is_admin_update(update):
        await update.effective_message.reply_text("This command is restricted to the bot admin.")
        raise ApplicationHandlerStop


async def _post_init(application: Application) -> None:
    bot_user = await application.bot.get_me()
    logger.info("Atlas Bot V2 started as @%s (id=%s)", bot_user.username, bot_user.id)
    if config.ADMIN_ID:
        try:
            await application.bot.send_message(
                chat_id=config.ADMIN_ID,
                text="✅ Atlas Bot V2 is online.",
            )
        except Exception:
            logger.exception("Could not send startup notification to admin.")


def build_application() -> Application:
    config.validate_config()
    application = Application.builder().token(config.BOT_TOKEN).post_init(_post_init).build()

    application.bot_data["db"] = Database(config.DB_PATH)

    # ---------------- Public commands ----------------
    application.add_handler(CommandHandler("start", handlers.start_command))
    application.add_handler(CommandHandler("startatlas", handlers.startatlas_command))
    application.add_handler(CommandHandler("atlasfreestyle", handlers.atlasfreestyle_command))
    application.add_handler(CommandHandler("endgame", handlers.endgame_command))
    application.add_handler(CommandHandler("userscore", handlers.userscore_command))
    application.add_handler(CommandHandler("top", handlers.top_command))

    # ---------------- Lobby buttons ----------------
    application.add_handler(CallbackQueryHandler(handlers.lobby_callback, pattern=r"^atlas:"))

    # ---------------- Gameplay text answers ----------------
    application.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND & (filters.ChatType.GROUPS),
            handlers.game_answer_handler,
        )
    )

    # ---------------- Host-leaves-lobby tracking ----------------
    application.add_handler(
        MessageHandler(filters.StatusUpdate.LEFT_CHAT_MEMBER, handlers.handle_leave_or_left)
    )

    # ---------------- Admin commands (gated) ----------------
    admin_command_names = ["admin", "users", "stats", "broadcast", "ban", "unban", "games"]
    admin_handler_map = {
        "admin": admin.admin_command,
        "users": admin.users_command,
        "stats": admin.stats_command,
        "broadcast": admin.broadcast_command,
        "ban": admin.ban_command,
        "unban": admin.unban_command,
        "games": admin.games_command,
    }
    for name in admin_command_names:
        application.add_handler(CommandHandler(name, _admin_gate), group=-1)
        application.add_handler(CommandHandler(name, admin_handler_map[name]))

    return application


def main() -> None:
    config.setup_logging()
    application = build_application()
    logger.info("Starting polling...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
