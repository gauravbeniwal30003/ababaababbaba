"""
TraceXData Free Lookup Bot
- Force-join 4 channels
- 3 free lookups, then 1 referral = 1 extra lookup
- Smart phone-number parsing
- JSON responses with copy button
- Health endpoint for Render
"""

import os
import re
import json
import html
import logging
import sqlite3
import asyncio
from urllib.parse import quote

import aiohttp
from aiohttp import web
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# =========================== CONFIG ===========================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise SystemExit("BOT_TOKEN env variable is required")

WEBSITE_URL = "https://tracexdata.online"
API_URL     = "https://tracexdata.online/api/lookup.php"

CHANNELS = [
    "Gaurav_beni_0001",
    "beniwalmods",
    "gauravbeniwalhacker",
    "BeniwalzonYT",
]

FREE_LOOKUPS = 3
DB_PATH      = "tracexdata.db"
PORT         = os.environ.get("PORT")
MEMBERSHIP_CACHE_TTL = 300  # seconds

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("tracexdata-bot")


# =========================== DATABASE ===========================
def db_init() -> None:
    with sqlite3.connect(DB_PATH, timeout=10) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id      INTEGER PRIMARY KEY,
                username     TEXT,
                first_name   TEXT,
                lookups_used INTEGER NOT NULL DEFAULT 0,
                credits      INTEGER NOT NULL DEFAULT 0,
                referred_by  INTEGER,
                created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS referrals (
                new_user_id  INTEGER PRIMARY KEY,
                referrer_id  INTEGER NOT NULL,
                created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()


def db_get_user(user_id: int):
    with sqlite3.connect(DB_PATH, timeout=10) as conn:
        cur = conn.execute(
            "SELECT user_id, username, first_name, lookups_used, credits, referred_by "
            "FROM users WHERE user_id=?", (user_id,)
        )
        return cur.fetchone()


def db_ensure_user(user_id: int, username: str, first_name: str, referred_by=None) -> bool:
    """Insert user if new. Only new users trigger referral credit."""
    with sqlite3.connect(DB_PATH, timeout=10) as conn:
        cur = conn.execute("SELECT user_id FROM users WHERE user_id=?", (user_id,))
        if cur.fetchone():
            return False

        conn.execute(
            "INSERT INTO users (user_id, username, first_name, referred_by) VALUES (?, ?, ?, ?)",
            (user_id, username, first_name, referred_by),
        )

        if referred_by and referred_by != user_id:
            exists = conn.execute(
                "SELECT 1 FROM users WHERE user_id=?", (referred_by,)
            ).fetchone()
            if exists:
                conn.execute(
                    "INSERT OR IGNORE INTO referrals (new_user_id, referrer_id) VALUES (?, ?)",
                    (user_id, referred_by),
                )
                conn.execute(
                    "UPDATE users SET credits = credits + 1 WHERE user_id=?",
                    (referred_by,),
                )
                logger.info(f"Referral credited: {referred_by} <- new user {user_id}")
        conn.commit()
    return True


def db_consume_lookup(user_id: int) -> bool:
    """Returns True if a lookup is allowed (free or credit) and consumes it."""
    with sqlite3.connect(DB_PATH, timeout=10) as conn:
        cur = conn.execute(
            "SELECT lookups_used, credits FROM users WHERE user_id=?", (user_id,)
        )
        row = cur.fetchone()
        if not row:
            return False
        used, credits = row
        if used < FREE_LOOKUPS:
            conn.execute(
                "UPDATE users SET lookups_used = lookups_used + 1 WHERE user_id=?",
                (user_id,),
            )
            conn.commit()
            return True
        if credits > 0:
            conn.execute(
                "UPDATE users SET lookups_used = lookups_used + 1, credits = credits - 1 "
                "WHERE user_id=?", (user_id,),
            )
            conn.commit()
            return True
    return False


def db_refund_lookup(user_id: int) -> None:
    with sqlite3.connect(DB_PATH, timeout=10) as conn:
        conn.execute(
            "UPDATE users SET lookups_used = MAX(lookups_used - 1, 0) WHERE user_id=?",
            (user_id,),
        )
        conn.commit()


def db_stats(user_id: int):
    with sqlite3.connect(DB_PATH, timeout=10) as conn:
        cur = conn.execute(
            "SELECT lookups_used, credits FROM users WHERE user_id=?", (user_id,)
        )
        row = cur.fetchone()
    if not row:
        return 0, 0, FREE_LOOKUPS
    used, credits = row
    remaining = max((FREE_LOOKUPS + credits) - used, 0)
    return used, credits, remaining


# =========================== FORCE JOIN ===========================
_member_cache: dict[int, float] = {}


async def check_membership(context: ContextTypes.DEFAULT_TYPE, user_id: int):
    now = asyncio.get_event_loop().time()
    cached_at = _member_cache.get(user_id)
    if cached_at is not None and now - cached_at < MEMBERSHIP_CACHE_TTL:
        return True, []

    missing = []
    for ch in CHANNELS:
        try:
            m = await context.bot.get_chat_member(chat_id=f"@{ch}", user_id=user_id)
            if m.status in ("left", "kicked"):
                missing.append(ch)
        except BadRequest as e:
            logger.error(
                f"get_chat_member failed for @{ch}: {e} — "
                f"Make sure the bot is a member/admin of this channel."
            )
            missing.append(ch)
        except Exception as e:
            logger.exception(f"Unexpected error checking @{ch}: {e}")
            missing.append(ch)

    if not missing:
        _member_cache[user_id] = now
        return True, []
    return False, missing


def force_join_keyboard(missing):
    rows = []
    for ch in CHANNELS:
        mark = "❌" if ch in missing else "✅"
        rows.append([InlineKeyboardButton(f"{mark} Join @{ch}", url=f"https://t.me/{ch}")])
    rows.append([InlineKeyboardButton("🔄 I've Joined — Verify", callback_data="verify")])
    return InlineKeyboardMarkup(rows)


def force_join_text() -> str:
    return (
        "🚨 <b>Join Required</b>\n\n"
        "Bot use karne ke liye pehle in 4 channels ko join karo:\n\n"
        "1️⃣ https://t.me/Gaurav_beni_0001\n"
        "2️⃣ https://t.me/beniwalmods\n"
        "3️⃣ https://t.me/gauravbeniwalhacker\n"
        "4️⃣ https://t.me/BeniwalzonYT\n\n"
        "Join karne ke baad <b>Verify</b> button dabao.\n\n"
        f"🌐 {WEBSITE_URL}"
    )


# =========================== UI HELPERS ===========================
def main_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔍 Number Lookup", callback_data="lookup")],
        [InlineKeyboardButton("🌐 Visit Website", url=WEBSITE_URL)],
    ])


async def send_welcome(message, user, context: ContextTypes.DEFAULT_TYPE):
    used, credits, remaining = db_stats(user.id)
    ref_link = f"https://t.me/{context.bot.username}?start={user.id}"
    text = (
        f"👋 <b>Welcome, {html.escape(user.first_name or 'User')}!</b>\n\n"
        f"🔎 <b>TraceXData Free Lookup Bot</b>\n"
        f"Fast & direct lookups — sirf yahan.\n\n"
        f"📊 <b>Aapka Account:</b>\n"
        f"• Free lookups used: <b>{used}/{FREE_LOOKUPS}</b>\n"
        f"• Bonus credits: <b>{credits}</b>\n"
        f"• Total remaining: <b>{remaining}</b>\n\n"
        f"🔗 <b>Aapka Referral Link:</b>\n"
        f"<code>{ref_link}</code>\n"
        f"<i>Har naye friend ke start karne par +1 lookup milega "
        f"(sirf naye users count honge).</i>\n\n"
        f"🌐 Website: {WEBSITE_URL}"
    )
    await message.reply_text(
        text,
        reply_markup=main_keyboard(),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


async def send_quota_message(message, user, context: ContextTypes.DEFAULT_TYPE):
    used, credits, remaining = db_stats(user.id)
    ref_link = f"https://t.me/{context.bot.username}?start={user.id}"
    text = (
        f"🚫 <b>Free lookups khatam!</b>\n\n"
        f"• Used: <b>{used}</b>\n"
        f"• Credits: <b>{credits}</b>\n"
        f"• Remaining: <b>{remaining}</b>\n\n"
        f"Ek naya lookup unlock karne ke liye ek <b>naye friend</b> ko apna link bhejo:\n\n"
        f"<code>{ref_link}</code>\n\n"
        f"<i>Jab wo aapke link se bot start karega, turant +1 lookup mil jayega. "
        f"Sirf naye users hi count honge.</i>\n\n"
        f"🌐 {WEBSITE_URL}"
    )
    await message.reply_text(
        text,
        reply_markup=main_keyboard(),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


# =========================== NUMBER PARSER ===========================
def parse_number(text: str):
    """
    Extract a phone number from arbitrary text.
    Accepts: 9729535354, +91 97295 35354, +91-97295-35354, 09729535354, 919729535354, etc.
    Returns digits-only 10-15 length string, or None.
    """
    if not text:
        return None

    matches = re.findall(r"\+?\d[\d\s\-\(\)]{6,}\d", text)
    if not matches:
        return None

    best = max(matches, key=lambda s: sum(ch.isdigit() for ch in s))
    digits = re.sub(r"\D", "", best)

    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]

    if not (10 <= len(digits) <= 15):
        return None
    return digits


# =========================== API + FORMATTER ===========================
async def call_api(number: str) -> str:
    url = f"{API_URL}?service=number&query={quote(number)}"
    timeout = aiohttp.ClientTimeout(total=30)
    headers = {"User-Agent": "TraceXDataBot/1.0"}
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url) as resp:
            return await resp.text()


def format_api_response(raw: str) -> str:
    try:
        data = json.loads(raw)
        pretty = json.dumps(data, indent=2, ensure_ascii=False)
    except Exception:
        pretty = raw or "(empty response)"

    escaped = html.escape(pretty)
    if len(escaped) > 3800:
        escaped = escaped[:3800] + "\n... (truncated)"

    return f'<pre><code class="language-json">{escaped}</code></pre>'


# =========================== HANDLERS ===========================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    if context.args:
        try:
            rid = int(context.args[0])
            if rid != user.id:
                context.user_data["pending_referrer"] = rid
        except (ValueError, IndexError):
            pass

    ok, missing = await check_membership(context, user.id)
    if not ok:
        await update.message.reply_text(
            force_join_text(),
            reply_markup=force_join_keyboard(missing),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return

    pending = context.user_data.pop("pending_referrer", None)
    db_ensure_user(user.id, user.username, user.first_name, pending)
    await send_welcome(update.message, user, context)


async def verify_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    user = q.from_user
    _member_cache.pop(user.id, None)
    ok, missing = await check_membership(context, user.id)

    if not ok:
        await q.answer("Abhi bhi kuch channels join nahi kiye!", show_alert=True)
        await q.message.reply_text(
            force_join_text(),
            reply_markup=force_join_keyboard(missing),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return

    await q.answer("✅ Verified!")
    pending = context.user_data.pop("pending_referrer", None)
    db_ensure_user(user.id, user.username, user.first_name, pending)
    await send_welcome(q.message, user, context)


async def lookup_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    user = q.from_user
    await q.answer()

    ok, missing = await check_membership(context, user.id)
    if not ok:
        await q.message.reply_text(
            force_join_text(),
            reply_markup=force_join_keyboard(missing),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return

    if not db_get_user(user.id):
        db_ensure_user(user.id, user.username, user.first_name)

    used, credits, remaining = db_stats(user.id)
    if remaining <= 0:
        await send_quota_message(q.message, user, context)
        return

    await q.message.reply_text(
        "📱 <b>Number Lookup</b>\n\n"
        "Ab bas phone number bhejo — format kuch bhi ho chalega:\n"
        "• <code>9729535354</code>\n"
        "• <code>+91 97295 35354</code>\n"
        "• <code>+91-97295-35354</code>\n"
        "• <code>09729535354</code>\n\n"
        f"🌐 {WEBSITE_URL}",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = update.message.text or ""

    ok, missing = await check_membership(context, user.id)
    if not ok:
        await update.message.reply_text(
            force_join_text(),
            reply_markup=force_join_keyboard(missing),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return

    if not db_get_user(user.id):
        db_ensure_user(user.id, user.username, user.first_name)

    number = parse_number(text)
    if not number:
        await update.message.reply_text(
            "👋 Mujhe ek phone number bhejo lookup karne ke liye.\n\n"
            "Examples:\n"
            "• <code>9729535354</code>\n"
            "• <code>+91 97295 35354</code>\n\n"
            f"🌐 {WEBSITE_URL}",
            reply_markup=main_keyboard(),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return

    if not db_consume_lookup(user.id):
        await send_quota_message(update.message, user, context)
        return

    status_msg = await update.message.reply_text("⏳ Looking up...")

    try:
        api_result = await call_api(number)
    except Exception as e:
        logger.exception("API call failed")
        db_refund_lookup(user.id)
        await status_msg.edit_text(
            f"❌ Lookup failed: <code>{html.escape(str(e))}</code>\n\n"
            f"Try again in a few seconds.\n\n🌐 {WEBSITE_URL}",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        return

    formatted = format_api_response(api_result)
    used, credits, remaining = db_stats(user.id)
    footer = f"\n\n📊 <b>Remaining lookups:</b> {remaining}  |  🌐 {WEBSITE_URL}"

    try:
        await status_msg.edit_text(
            formatted + footer,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=main_keyboard(),
        )
    except Exception:
        logger.exception("Failed to send result")
        safe = html.escape((api_result or "")[:3000])
        await status_msg.edit_text(
            f"⚠️ Could not format response. Raw:\n<pre><code>{safe}</code></pre>\n\n"
            f"🌐 {WEBSITE_URL}",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not db_get_user(user.id):
        db_ensure_user(user.id, user.username, user.first_name)
    await send_welcome(update.message, user, context)


async def error_handler(update, context):
    logger.error("Exception while handling update:", exc_info=context.error)


# =========================== HEALTH SERVER (Render Web) ===========================
_health_runner = None


async def _health(request):
    return web.Response(text="TraceXData Bot ✅")


async def start_health_server():
    global _health_runner
    app = web.Application()
    app.router.add_get("/", _health)
    app.router.add_get("/health", _health)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(PORT) if PORT else 8080
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    _health_runner = runner
    logger.info(f"Health server listening on :{port}")


async def post_init(application: Application):
    if PORT:  # only on Render Web Services
        await start_health_server()


# =========================== MAIN ===========================
def main():
    db_init()
    logger.info("Database ready.")

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_cmd))
    application.add_handler(CallbackQueryHandler(verify_cb, pattern=r"^verify$"))
    application.add_handler(CallbackQueryHandler(lookup_cb, pattern=r"^lookup$"))
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text)
    )
    application.add_error_handler(error_handler)

    logger.info("Starting bot...")
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )


if __name__ == "__main__":
    main()
