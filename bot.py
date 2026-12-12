import asyncio
import io
import logging
import re
import aiosqlite
from datetime import date
from zoneinfo import ZoneInfo
from typing import Any, Awaitable, Callable, Dict
from aiogram import Bot, Dispatcher, F, Router, BaseMiddleware
from aiogram.types import (Message, CallbackQuery, InlineKeyboardMarkup,
                            InlineKeyboardButton, TelegramObject, BufferedInputFile)
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage

BOT_TOKEN        = "8966602990:AAG0NpXjiwfyHsLm_8WrzgWjJ1NbEVoY2fg"
ADMIN_IDS        = [8734322507]
DB_PATH          = "bot.db"

# Telegram Premium sticker file_ids used by the bot UI.
STICKER_IDS = {
    "lightning": "5348235470461483629",
    "down": "5231102735817918643",
    "diamond": "5426923828284532582",
    "fire": "5309888005283013801",
    "dollar": "5116648080787112958",
    "add_user": "5427026327679051702",
    "catalog": "4927352014305756514",
    "card": "4924998397997352581",
    "back": "5213343424006100318",
    "profile": "5213043033993421435",
    "attention": "5116275208906343429",
    "send_user": "5427202047676028278",
    "search": "5426981458155707501",
    "minus": "5427193629540128339",
    "wallet": "5426879920833863274",
    "plus": "5429528137539035543",
    "max": "5449407131675558756",
    "token": "5449407131675558756",
}

def ui_button(text, *, icon=None, **kwargs):
    if icon:
        kwargs["icon_custom_emoji_id"] = STICKER_IDS[icon]
    return InlineKeyboardButton(text=text, **kwargs)

def premium_icon(name, fallback="✦"):
    return f'<tg-emoji emoji-id="{STICKER_IDS[name]}">{fallback}</tg-emoji>'

logging.basicConfig(level=logging.INFO)
bot    = Bot(token=BOT_TOKEN)
router = Router()

import time as _time
import random
from html import escape

bot_enabled         = True
_queue_pick_counter = 0
_presence_tracker: dict[int, dict] = {}
_paused_sellers: set[int] = set()


class BotEnabledMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        user = None
        if isinstance(event, Message):
            user = event.from_user
        elif isinstance(event, CallbackQuery):
            user = event.from_user
        if user and not is_admin(user.id) and await is_blocked(user.id):
            if isinstance(event, Message):
                await event.answer("Вы заблокированы.")
            return None
        if not bot_enabled:
            if isinstance(event, Message):
                if user and is_admin(user.id):
                    return await handler(event, data)
                if event.text and event.text.strip().startswith("/start"):
                    await event.answer("Конец рабочего дня.")
                return None
            if isinstance(event, CallbackQuery):
                if user and is_admin(user.id):
                    return await handler(event, data)
                return None
        if user and not is_admin(user.id):
            if not (isinstance(event, CallbackQuery) and event.data == "subscription_check"):
                if not await is_user_subscribed(user.id):
                    await send_subscription_prompt(event)
                    return None
        return await handler(event, data)


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id    INTEGER PRIMARY KEY,
                username   TEXT,
                full_name  TEXT,
                balance    REAL    DEFAULT 0,
                total_sold INTEGER DEFAULT 0,
                is_buyer   INTEGER DEFAULT 0,
                priority   INTEGER DEFAULT 0,
                created_at TEXT    DEFAULT (date('now'))
            )""")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS queue (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                phone               TEXT UNIQUE,
                seller_id           INTEGER,
                buyer_id            INTEGER,
                status              TEXT DEFAULT 'waiting',
                seller_queue_msg_id INTEGER,
                room                TEXT DEFAULT 'sms',
                source_type         TEXT,
                source_file_id      TEXT,
                source_caption      TEXT,
                token_mode          TEXT,
                added_at            TEXT DEFAULT (datetime('now'))
            )""")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS transactions (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                seller_id  INTEGER,
                buyer_id   INTEGER,
                phone      TEXT,
                amount     REAL,
                quantity   INTEGER DEFAULT 1,
                status     TEXT DEFAULT 'pending',
                created_at TEXT DEFAULT (datetime('now'))
            )""")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key   TEXT PRIMARY KEY,
                value TEXT
            )""")
        await db.execute("INSERT OR IGNORE INTO settings VALUES ('price_per_number','3')")
        await db.execute("INSERT OR IGNORE INTO settings VALUES ('min_withdraw','3')")
        for room in ("qr", "sms", "token"):
            await db.execute(
                "INSERT OR IGNORE INTO settings (key, value) "
                "SELECT ?, value FROM settings WHERE key='price_per_number'",
                (f"price_{room}",)
            )
        for mode, default in (("web_2fa", "3"), ("android_2fa", "3.5"), ("web", "3"), ("android", "3.5")):
            await db.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (f"price_token_{mode}", default)
            )
        await db.execute("""
            CREATE TABLE IF NOT EXISTS user_prices (
                user_id INTEGER PRIMARY KEY,
                buyer_price REAL
            )""")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS room_members (
                user_id   INTEGER PRIMARY KEY,
                room      TEXT NOT NULL,
                joined_at TEXT DEFAULT (datetime('now'))
            )""")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS buyer_access (
                user_id INTEGER PRIMARY KEY,
                room    TEXT NOT NULL
            )""")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS required_channels (
                channel_id INTEGER PRIMARY KEY,
                title      TEXT NOT NULL,
                username   TEXT NOT NULL,
                invite_url TEXT NOT NULL,
                added_at   TEXT DEFAULT (datetime('now'))
            )""")
        async with db.execute(
            "SELECT value FROM settings WHERE key='buyer_access_migrated'"
        ) as cursor:
            access_migrated = await cursor.fetchone()
        if not access_migrated:
            await db.execute(
                "INSERT OR IGNORE INTO buyer_access (user_id, room) "
                "SELECT user_id, 'sms' FROM users WHERE is_buyer=1"
            )
            await db.execute(
                "INSERT INTO settings (key, value) VALUES ('buyer_access_migrated', '1')"
            )
        for stmt in [
            "ALTER TABLE users ADD COLUMN priority INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN blocked INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN notifications_enabled INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE users ADD COLUMN total_withdrawn REAL NOT NULL DEFAULT 0",
            "ALTER TABLE transactions ADD COLUMN buyer_amount REAL DEFAULT 0",
            "ALTER TABLE transactions ADD COLUMN quantity INTEGER DEFAULT 1",
            "ALTER TABLE queue ADD COLUMN room TEXT DEFAULT 'sms'",
            "ALTER TABLE queue ADD COLUMN source_type TEXT",
            "ALTER TABLE queue ADD COLUMN source_file_id TEXT",
            "ALTER TABLE queue ADD COLUMN source_caption TEXT",
            "ALTER TABLE queue ADD COLUMN token_mode TEXT",
        ]:
            try:
                await db.execute(stmt)
            except Exception:
                pass
        # Buyer access is global. Keep the legacy table populated for old
        # installations, while users.is_buyer remains the source of truth.
        await db.execute(
            "INSERT OR IGNORE INTO buyer_access (user_id, room) "
            "SELECT user_id, 'qr' FROM users WHERE is_buyer=1"
        )
        await db.execute(
            "INSERT OR IGNORE INTO buyer_access (user_id, room) "
            "SELECT user_id, 'sms' FROM users WHERE is_buyer=1"
        )
        await db.execute(
            "INSERT OR IGNORE INTO buyer_access (user_id, room) "
            "SELECT user_id, 'token' FROM users WHERE is_buyer=1"
        )
        await db.commit()

async def join_room(user_id, room):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO room_members (user_id, room) VALUES (?, ?)",
            (user_id, room)
        )
        await db.commit()

async def leave_room(user_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM room_members WHERE user_id=?", (user_id,))
        await db.commit()

async def create_room_request(buyer_id, room):
    """Create a request for an available QR/token-room worker."""
    if room not in {"qr", "token"}:
        return None
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT rm.user_id AS seller_id
            FROM room_members rm
            WHERE rm.room=? AND rm.user_id != ?
              AND NOT EXISTS (
                  SELECT 1 FROM queue q
                  WHERE q.seller_id=rm.user_id AND q.room=?
                    AND q.status IN ('waiting','in_progress')
              )
            ORDER BY rm.joined_at ASC
            LIMIT 1
        """, (room, buyer_id, room)) as c:
            row = await c.fetchone()
        if not row:
            return None
        marker = f"{room}_request:{row['seller_id']}:{int(_time.time() * 1000)}"
        cur = await db.execute(
            "INSERT INTO queue (phone, seller_id, room) VALUES (?, ?, ?)",
            (marker, row["seller_id"], room)
        )
        await db.commit()
        return {"id": cur.lastrowid, "phone": marker, "seller_id": row["seller_id"], "room": room, "status": "waiting"}


async def get_setting(key):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT value FROM settings WHERE key=?", (key,)) as c:
            r = await c.fetchone()
            return r[0] if r else None

async def set_setting(key, value):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, value))
        await db.commit()

async def get_required_channels():
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT channel_id, title, username, invite_url FROM required_channels ORDER BY rowid"
        ) as c:
            return [dict(row) for row in await c.fetchall()]

async def add_required_channel(channel_id, title, username, invite_url):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO required_channels (channel_id, title, username, invite_url) VALUES (?, ?, ?, ?)",
            (channel_id, title, username, invite_url),
        )
        await db.commit()

async def remove_required_channel(channel_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM required_channels WHERE channel_id=?", (channel_id,))
        await db.commit()

async def get_room_price(room, token_mode=None):
    price_key = f"price_{room}"
    if room == "token" and token_mode:
        price_key = f"price_token_{token_mode}"
    value = await get_setting(price_key)
    if value is None:
        value = await get_setting("price_per_number")
    return float(value or 0)

async def get_or_create_user(user_id, username, full_name):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id FROM users WHERE user_id=?", (user_id,)) as c:
            r = await c.fetchone()
        if not r:
            await db.execute("INSERT INTO users (user_id,username,full_name) VALUES (?,?,?)",
                             (user_id, username, full_name))
        else:
            await db.execute("UPDATE users SET username=?,full_name=? WHERE user_id=?",
                             (username, full_name, user_id))
        await db.commit()

async def get_user(user_id):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM users WHERE user_id=?", (user_id,)) as c:
            r = await c.fetchone()
            return dict(r) if r else None

async def set_user_notifications(user_id, enabled):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET notifications_enabled=? WHERE user_id=?", (int(enabled), user_id))
        await db.commit()

async def get_seller_profile_stats(user_id):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT
              (SELECT COUNT(*) FROM queue WHERE seller_id=? AND room='token') AS submitted,
              (SELECT COALESCE(SUM(CASE WHEN quantity > 0 THEN quantity ELSE 1 END), 0) FROM transactions WHERE seller_id=? AND status='paid') AS accepted,
              (SELECT COUNT(*) FROM queue WHERE seller_id=? AND room='token' AND status='rejected') AS rejected,
              (SELECT COUNT(*) FROM queue WHERE seller_id=? AND room='token' AND status IN ('waiting','requested','in_progress')) AS pending
        """, (user_id, user_id, user_id, user_id)) as c:
            row = await c.fetchone()
            return dict(row) if row else {"submitted": 0, "accepted": 0, "rejected": 0, "pending": 0}

async def get_admin_history_items():
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM queue WHERE room='token' AND status='waiting' ORDER BY id"
        ) as c:
            return [dict(row) for row in await c.fetchall()]

async def get_admin_history_stats():
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("""
            SELECT
              COUNT(*) AS total,
              SUM(CASE WHEN status='waiting' THEN 1 ELSE 0 END) AS waiting,
              SUM(CASE WHEN status='in_progress' THEN 1 ELSE 0 END) AS accepted,
              SUM(CASE WHEN status='rejected' THEN 1 ELSE 0 END) AS rejected,
              SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) AS completed
            FROM queue WHERE room='token'
        """) as c:
            row = await c.fetchone()
            return tuple(int(value or 0) for value in row) if row else (0, 0, 0, 0, 0)

async def db_sum_paid(user_id):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COALESCE(SUM(amount),0) FROM transactions WHERE seller_id=? AND status='paid'", (user_id,)) as c:
            row = await c.fetchone()
            return float(row[0] or 0)

async def send_user_notice(user_id, text, **kwargs):
    kwargs.setdefault("disable_web_page_preview", True)
    user = await get_user(user_id)
    if user and user.get("notifications_enabled", 1):
        return await bot.send_message(user_id, text, **kwargs)
    return None

async def get_all_users():
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM users") as c:
            rows = await c.fetchall()
            return [dict(r) for r in rows]

async def get_buyer_users():
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM users WHERE is_buyer=1 AND COALESCE(blocked,0)=0"
        ) as c:
            return [dict(r) for r in await c.fetchall()]

async def get_all_users_sold_today():
    today = date.today().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT u.user_id, u.username, u.full_name,
                   COUNT(t.id) AS sold_today,
                   GROUP_CONCAT(t.phone, ', ') AS phones
            FROM users u
            INNER JOIN transactions t ON t.seller_id = u.user_id
                AND t.status='paid' AND date(t.created_at)=?
            GROUP BY u.user_id
            ORDER BY sold_today DESC
        """, (today,)) as c:
            rows = await c.fetchall()
            return [dict(r) for r in rows]

async def get_user_transactions(user_id):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM transactions WHERE seller_id=? AND status='paid' ORDER BY created_at DESC",
            (user_id,)
        ) as c:
            rows = await c.fetchall()
            return [dict(r) for r in rows]

async def get_buyer_transactions(buyer_id):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM transactions WHERE buyer_id=? AND status='paid' ORDER BY created_at DESC",
            (buyer_id,)
        ) as c:
            rows = await c.fetchall()
            return [dict(r) for r in rows]

async def get_all_transactions():
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT t.*, u.username, u.full_name
            FROM transactions t
            LEFT JOIN users u ON t.seller_id = u.user_id
            ORDER BY t.created_at DESC
        """) as c:
            rows = await c.fetchall()
            return [dict(r) for r in rows]

async def is_buyer(user_id):
    user = await get_user(user_id)
    return bool(user and user.get("is_buyer"))

async def set_buyer(user_id, status):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET is_buyer=? WHERE user_id=?", (int(status), user_id))
        if not status:
            await db.execute("DELETE FROM buyer_access WHERE user_id=?", (user_id,))
        else:
            # The legacy buyer_access table has one row per user. Keep a
            # representative room there for old admin screens; access checks
            # use users.is_buyer and therefore cover every room.
            await db.execute(
                "INSERT OR REPLACE INTO buyer_access (user_id, room) VALUES (?, 'all')",
                (user_id,)
            )
        await db.commit()

async def get_buyer_room(user_id):
    return "all" if await is_buyer(user_id) else None

async def set_buyer_room(user_id, room):
    if room not in {"qr", "sms", "token", "all"}:
        raise ValueError("Unknown buyer room")
    await set_buyer(user_id, True)

async def set_priority(user_id, status):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET priority=? WHERE user_id=?", (int(status), user_id))
        await db.commit()

async def set_user_balance(user_id, amount):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET balance=? WHERE user_id=?", (amount, user_id))
        await db.commit()

async def is_blocked(user_id):
    u = await get_user(user_id)
    return bool(u and u.get("blocked"))

async def set_blocked(user_id, status):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET blocked=? WHERE user_id=?", (int(status), user_id))
        await db.commit()

async def resolve_user_input(text):
    text = text.strip()
    if text.startswith("@"):
        username = text[1:]
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM users WHERE username=? COLLATE NOCASE", (username,)) as c:
                r = await c.fetchone()
                return dict(r) if r else None
    try:
        uid = int(text)
        return await get_user(uid)
    except ValueError:
        return None

async def get_buyer_bought_today(buyer_id):
    today = date.today().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM transactions WHERE buyer_id=? AND status='paid' AND date(created_at)=?",
            (buyer_id, today)
        ) as c:
            r = await c.fetchone()
            return r[0] if r else 0

async def get_buyer_bought_total(buyer_id):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM transactions WHERE buyer_id=? AND status='paid'",
            (buyer_id,)
        ) as c:
            r = await c.fetchone()
            return r[0] if r else 0

async def cancel_queue_item(queue_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE queue SET status='cancelled' WHERE id=?", (queue_id,))
        await db.commit()

async def add_to_queue(phone, seller_id, room="sms", token_mode=None):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT id FROM queue WHERE phone=?", (phone,)) as c:
            if await c.fetchone():
                return "duplicate"
        await db.execute(
            "INSERT INTO queue (phone,seller_id,room,token_mode) VALUES (?,?,?,?)",
            (phone, seller_id, room, token_mode)
        )
        await db.commit()
        return "added"

def extract_media(message):
    """Return a reusable Telegram file id and its media type for a message."""
    if message.photo:
        return "photo", message.photo[-1].file_id
    if message.document:
        return "document", message.document.file_id
    if message.video:
        return "video", message.video.file_id
    if message.animation:
        return "animation", message.animation.file_id
    return None, None

def queue_item_label(item):
    phone = str(item.get("phone") or "")
    room = item.get("room") or "sms"
    if phone.startswith("qr_request:"):
        return "QR-запрос"
    if phone.startswith("token_request:"):
        return "запрос токена"
    if phone.startswith("sms_file:"):
        return "SMS-файл"
    if phone.startswith("token_file:"):
        return "файл токена"
    return phone

async def add_media_to_queue(message, seller_id, room, token_mode=None):
    media_type, file_id = extract_media(message)
    if not media_type or room not in {"sms", "token"}:
        return None
    marker = f"{room}_file:{seller_id}:{int(_time.time() * 1000)}:{random.randint(0, 99999)}"
    caption = (message.caption or "").strip()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "INSERT INTO queue "
            "(phone, seller_id, room, source_type, source_file_id, source_caption, token_mode) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (marker, seller_id, room, media_type, file_id, caption, token_mode)
        )
        await db.commit()
        return {"id": cur.lastrowid, "phone": marker, "room": room,
                "seller_id": seller_id,
                "source_type": media_type, "source_file_id": file_id,
                "source_caption": caption, "token_mode": token_mode}

async def notify_token_buyers(item):
    buyers = await get_buyer_users()
    mode_label = TOKEN_MODES.get(item.get("token_mode"), "Токены")
    sent = 0
    for buyer in buyers:
        if buyer["user_id"] == item.get("seller_id"):
            continue
        try:
            await bot.send_message(
                buyer["user_id"],
                "<b>Новая заявка на токены</b>\n\n"
                f"Выбрано: <b>{escape(mode_label)}</b>\n"
                "Примите заявку, чтобы получить файл с токенами, "
                "или отклоните её.",
                parse_mode="HTML", reply_markup=kb_token_offer(item["id"])
            )
            sent += 1
        except Exception:
            logging.exception("[token_offer] failed to notify buyer %s", buyer.get("user_id"))
    return sent

async def send_media_with_caption(chat_id, media_type, file_id, caption, reply_markup=None):
    """Send stored/incoming media with its description in the same Telegram message."""
    caption = (caption[:1024] if caption else None)
    kwargs = {"chat_id": chat_id, "caption": caption, "parse_mode": "HTML"}
    if reply_markup is not None:
        kwargs["reply_markup"] = reply_markup
    method = {
        "photo": bot.send_photo,
        "document": bot.send_document,
        "video": bot.send_video,
        "animation": bot.send_animation,
    }.get(media_type)
    if not method:
        raise ValueError(f"Unsupported media type: {media_type}")
    kwargs[media_type if media_type != "animation" else "animation"] = file_id
    return await method(**kwargs)

async def send_queue_media(item, chat_id, caption=None, reply_markup=None):
    if not item.get("source_file_id") or not item.get("source_type"):
        return False
    base_caption = item.get("source_caption") or ""
    if caption:
        base_caption = f"{caption}\n\n{base_caption}" if base_caption else caption
    await send_media_with_caption(
        chat_id, item["source_type"], item["source_file_id"],
        escape(base_caption), reply_markup=reply_markup
    )
    return True

async def set_queue_msg_id(phone, msg_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE queue SET seller_queue_msg_id=? WHERE phone=?", (msg_id, phone))
        await db.commit()

async def get_next_in_queue(prefer_priority=False, room=None):
    paused = _paused_sellers
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        if prefer_priority:
            async with db.execute("""
                SELECT q.* FROM queue q
                JOIN users u ON q.seller_id = u.user_id
                WHERE q.status='waiting' AND u.priority=1
                  AND (? IS NULL OR q.room=?)
            """, (room, room)) as c:
                rows = [dict(r) for r in await c.fetchall()]
                rows = [r for r in rows if r["seller_id"] not in paused]
                if rows:
                    return random.choice(rows)
        async with db.execute(
            "SELECT * FROM queue WHERE status='waiting' AND (? IS NULL OR room=?)",
            (room, room)
        ) as c:
            rows = [dict(r) for r in await c.fetchall()]
            rows = [r for r in rows if r["seller_id"] not in paused]
            return random.choice(rows) if rows else None

async def create_buyer_request(buyer_id, room, token_mode=None):
    """Reserve one matching waiting item and ask its seller to approve the buyer."""
    if room not in ROOM_NAMES:
        return None
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT q.* FROM queue q
            LEFT JOIN users u ON u.user_id=q.seller_id
            WHERE q.status='waiting' AND q.room=?
              AND (? IS NULL OR q.token_mode=? OR q.token_mode IS NULL)
              AND q.seller_id != ?
              AND (u.blocked IS NULL OR u.blocked=0)
            ORDER BY CASE WHEN u.priority=1 THEN 0 ELSE 1 END, q.id
            LIMIT 1
        """, (room, token_mode, token_mode, buyer_id)) as c:
            row = await c.fetchone()
        if row:
            updated = await db.execute(
                "UPDATE queue SET status='requested', buyer_id=?, token_mode=COALESCE(token_mode, ?) "
                "WHERE id=? AND status='waiting'",
                (buyer_id, token_mode, row["id"])
            )
            if updated.rowcount != 1:
                await db.rollback()
                return None
            await db.commit()
            async with db.execute("SELECT * FROM queue WHERE id=?", (row["id"],)) as c:
                fresh = await c.fetchone()
            return dict(fresh) if fresh else None

    return None

async def claim_token_offer(queue_id, buyer_id, token_mode=None):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        updated = await db.execute(
            "UPDATE queue SET status='in_progress', buyer_id=? "
            "WHERE id=? AND status='waiting' AND room='token' "
            "AND (? IS NULL OR token_mode=? OR token_mode IS NULL)",
            (buyer_id, queue_id, token_mode, token_mode)
        )
        if updated.rowcount != 1:
            await db.rollback()
            return None
        await db.commit()
        async with db.execute("SELECT * FROM queue WHERE id=?", (queue_id,)) as c:
            row = await c.fetchone()
            return dict(row) if row else None

async def assign_queue_item(queue_id, buyer_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE queue SET status='in_progress',buyer_id=? WHERE id=?", (buyer_id, queue_id))
        await db.commit()

async def complete_queue_item(queue_id):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE queue SET status='done' WHERE id=?", (queue_id,))
        await db.commit()

async def get_queue_item_by_id(queue_id):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM queue WHERE id=?", (queue_id,)) as c:
            r = await c.fetchone()
            return dict(r) if r else None

async def get_queue_item_for_buyer(buyer_id):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM queue WHERE buyer_id=? AND status='in_progress' ORDER BY id DESC LIMIT 1",
            (buyer_id,)
        ) as c:
            r = await c.fetchone()
            return dict(r) if r else None

async def get_waiting_count():
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM queue WHERE status='waiting'") as c:
            r = await c.fetchone()
            return r[0] if r else 0

async def get_room_participants(room):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM room_members WHERE room=?",
            (room,)
        ) as c:
            row = await c.fetchone()
            return row[0] if row else 0

async def get_user_queue_count(seller_id, room=None):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM queue WHERE seller_id=? AND status='waiting' AND (? IS NULL OR room=?)",
            (seller_id, room, room)
        ) as c:
            r = await c.fetchone()
            return r[0] if r else 0

async def get_user_sold_today(seller_id):
    today = date.today().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM transactions WHERE seller_id=? AND status='paid' AND date(created_at)=?",
            (seller_id, today)
        ) as c:
            r = await c.fetchone()
            return r[0] if r else 0

async def get_user_earned_today(seller_id):
    today = date.today().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COALESCE(SUM(amount),0) FROM transactions WHERE seller_id=? AND status='paid' AND date(created_at)=?", (seller_id, today)) as c:
            r = await c.fetchone()
            return float(r[0] or 0)

async def create_transaction(seller_id, buyer_id, phone, amount, buyer_amount=0, quantity=1):
    async with aiosqlite.connect(DB_PATH) as db:
        c = await db.execute(
            "INSERT INTO transactions (seller_id,buyer_id,phone,amount,buyer_amount,quantity) VALUES (?,?,?,?,?,?)",
            (seller_id, buyer_id, phone, amount, buyer_amount, quantity))
        await db.commit()
        return c.lastrowid

async def get_transaction(tx_id):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM transactions WHERE id=?", (tx_id,)) as c:
            r = await c.fetchone()
            return dict(r) if r else None

async def pay_transaction(tx_id):
    async with aiosqlite.connect(DB_PATH) as db:
        tx = await get_transaction(tx_id)
        if tx:
            await db.execute("UPDATE transactions SET status='paid' WHERE id=?", (tx_id,))
            await db.execute(
                "UPDATE users SET balance=balance+?,total_sold=total_sold+? WHERE user_id=?",
                (tx["amount"], tx.get("quantity", 1) or 1, tx["seller_id"]))
            await db.commit()

async def withdraw_amount(user_id, amount):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE users SET balance=balance-? WHERE user_id=? AND balance>=?",
            (amount, user_id, amount)
        )
        await db.commit()
        return cursor.rowcount == 1

async def restore_withdraw_amount(user_id, amount):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (amount, user_id))
        await db.commit()

async def get_sellers_with_waiting():
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT DISTINCT seller_id FROM queue WHERE status='waiting'"
        ) as c:
            rows = await c.fetchall()
            return [r[0] for r in rows]

async def clear_waiting_queue():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM queue WHERE status='waiting'")
        await db.commit()


def kb_main(buyer=False):
    room_callback = "menu_buy" if buyer else "menu_sell"
    action_label = "Купить аккаунты" if buyer else "Сдать аккаунты"
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button(action_label, icon="diamond", callback_data=room_callback, style="success")],
        [ui_button("Профиль", icon="profile", callback_data="menu_profile", style="primary")],
        [ui_button("Обновить", icon="lightning", callback_data="back_main", style="primary")],
    ])

async def build_dashboard_text(user_id: int) -> str:
    user = await get_user(user_id)
    if not user:
        return "Личный кабинет\n\nВыберите нужный раздел ниже."
    mode_prices = [(mode, await get_room_price("token", mode)) for mode in TOKEN_MODES]
    price_lines = "\n".join(
        f"{premium_icon('diamond', '💎')} {escape(label)}: <b>${price:.2f}</b>"
        for (mode, price), label in zip(mode_prices, TOKEN_MODES.values())
    )
    return (
        f"{premium_icon('add_user', '👤')} Привет, {escape(user.get('full_name') or 'пользователь')}\n\n"
        f"{premium_icon('plus', '➕')} Приёмка {'открыта' if bot_enabled else 'закрыта'}\n"
        f"{price_lines}\n\n"
        f"Вопросы — <a href=\"https://t.me/RoslerX\">@RoslerX</a>"
    )

def kb_profile(buyer=False, notifications_enabled=True):
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button("Уведомления · ВЫКЛ" if not notifications_enabled else "Уведомления · ВКЛ", icon="attention", callback_data="profile_notifications")],
        [ui_button("Назад", icon="back", callback_data="back_main")],
    ])

def kb_user_stats():
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button("Скачать .TXT", icon="catalog", callback_data="profile_stats_txt", style="primary")],
        [ui_button("Профиль", icon="profile", callback_data="menu_profile", style="primary")],
    ])

def kb_back():
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button("Назад", icon="back", callback_data="back_main", style="primary")],
    ])

def kb_required_subscription(channels):
    rows = []
    for channel in channels:
        title = str(channel["title"]).strip()[:48] or f"@{channel['username']}"
        rows.append([InlineKeyboardButton(text=f"Подписаться: {title}", url=channel["invite_url"])])
    rows.append([ui_button("Проверить подписку", icon="plus", callback_data="subscription_check", style="success")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_withdraw(balance):
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button(f"Вывести всё ({balance:.2f}$)", icon="dollar", callback_data="withdraw_all", style="success")],
        [ui_button("Отмена", icon="back", callback_data="withdraw_cancel", style="danger")],
    ])

def kb_admin(enabled=True):
    toggle = "Выключить бота" if enabled else "Включить бота"
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button("Цены комнат", icon="dollar", callback_data="admin_room_prices", style="primary"),
         ui_button("Мин. вывод", icon="wallet", callback_data="admin_set_min_wd", style="primary")],
        [ui_button("Названия сдач", icon="catalog", callback_data="admin_token_names", style="primary")],
        [ui_button("История заявок", icon="catalog", callback_data="admin_history", style="primary")],
        [ui_button("Статистика", icon="catalog", callback_data="admin_stats", style="primary")],
        [ui_button("Добавить покупателя", icon="add_user", callback_data="admin_add_buyer", style="success"),
         ui_button("Убрать покупателя", icon="minus", callback_data="admin_remove_buyer", style="danger")],
        [ui_button("Изменить баланс", icon="card", callback_data="admin_set_balance", style="primary")],
        [ui_button("Заблокировать", icon="attention", callback_data="admin_block", style="danger"),
         ui_button("Разблокировать", icon="plus", callback_data="admin_unblock", style="success")],
        [ui_button("Обязательная подписка", icon="attention", callback_data="admin_required_channels", style="primary")],
        [ui_button("Рассылка", icon="send_user", callback_data="admin_broadcast", style="primary"),
         ui_button(toggle, icon="lightning", callback_data="admin_toggle_bot",
                   style="danger" if enabled else "success")],
    ])

def kb_admin_back():
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button("Назад в панель", icon="back", callback_data="admin_back", style="primary")],
    ])

def kb_admin_rooms(prefix):
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button(TOKEN_MODES.get("web_2fa", "WEB 2FA / Без"), icon="token", callback_data=f"{prefix}:token:web_2fa"),
         ui_button(TOKEN_MODES.get("android_2fa", "ANDROID 2FA / Без"), icon="token", callback_data=f"{prefix}:token:android_2fa")],
        [ui_button(TOKEN_MODES.get("web", "WEB 2FA"), icon="token", callback_data=f"{prefix}:token:web"),
         ui_button(TOKEN_MODES.get("android", "ANDROID 2FA"), icon="token", callback_data=f"{prefix}:token:android")],
        [ui_button("Назад в панель", icon="back", callback_data="admin_back")],
    ])

def kb_admin_token_names():
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button("Переименовать WEB", icon="token", callback_data="admin_rename_mode:web_2fa"),
         ui_button("Переименовать ANDROID", icon="token", callback_data="admin_rename_mode:android_2fa")],
        [ui_button("Переименовать WEB 2FA", icon="token", callback_data="admin_rename_mode:web"),
         ui_button("Переименовать ANDROID 2FA", icon="token", callback_data="admin_rename_mode:android")],
        [ui_button("Назад в панель", icon="back", callback_data="admin_back")],
    ])

def kb_admin_stats():
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button(".TXT", icon="catalog", callback_data="admin_stats_txt", style="primary")],
        [ui_button("Назад в панель", icon="back", callback_data="admin_back", style="primary")],
    ])

def kb_get_code(queue_id):
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button("Получить код", icon="lightning", callback_data=f"get_code:{queue_id}", style="success")],
        [ui_button("Отменить номер", icon="minus", callback_data=f"cancel_number:{queue_id}", style="danger")],
    ])

def kb_delivery_received(queue_id):
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button("Получено / вход выполнен", icon="plus", callback_data=f"login_done:{queue_id}", style="success")],
        [ui_button("Отменить заявку", icon="minus", callback_data=f"cancel_number:{queue_id}", style="danger")],
    ])

def kb_request_delivery(queue_id, room="sms"):
    label = "Запросить токен" if room == "token" else "Получить код"
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button(label, icon="lightning", callback_data=f"get_code:{queue_id}", style="success")],
        [ui_button("Отменить заявку", icon="minus", callback_data=f"cancel_number:{queue_id}", style="danger")],
    ])

def kb_code_received(queue_id):
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button("Получить код", icon="lightning", callback_data=f"get_code:{queue_id}", style="primary")],
        [ui_button("Вход выполнен", icon="plus", callback_data=f"login_done:{queue_id}", style="success")],
        [ui_button("Отменить номер", icon="minus", callback_data=f"cancel_number:{queue_id}", style="danger")],
    ])

def kb_seller_request(queue_id):
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button("Принять", icon="plus", callback_data=f"request_accept:{queue_id}", style="success"),
         ui_button("Отклонить", icon="minus", callback_data=f"request_reject:{queue_id}", style="danger")],
    ])

def kb_token_offer(queue_id):
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button("Принять", icon="plus", callback_data=f"token_offer_accept:{queue_id}", style="success"),
         ui_button("Отклонить", icon="minus", callback_data=f"token_offer_reject:{queue_id}", style="danger")],
    ])

def kb_token_settle(queue_id):
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button("Отстояло...", icon="plus", callback_data=f"token_settle:{queue_id}", style="success")],
    ])

class SellStates(StatesGroup):
    choose_room = State()
    waiting_phone = State()
    waiting_batch = State()

class WithdrawStates(StatesGroup):
    enter_amount = State()

class AdminStates(StatesGroup):
    set_min_wd      = State()
    add_buyer       = State()
    remove_buyer    = State()
    add_priority    = State()
    remove_priority = State()
    set_balance_uid = State()
    set_balance_amt = State()
    broadcast       = State()
    block_user      = State()
    unblock_user    = State()
    set_room_price  = State()
    rename_token_mode = State()
    add_required_channel = State()

class BuyerStates(StatesGroup):
    waiting_qr = State()

class TokenStates(StatesGroup):
    enter_count = State()


pending_code_requests: dict[int, int] = {}
pending_qr_requests: dict[int, list[int]] = {}

def is_admin(uid):
    return int(uid) in [int(x) for x in ADMIN_IDS]

def is_active_chat_member(member):
    status = getattr(member.status, "value", member.status)
    if status == "restricted":
        return bool(getattr(member, "is_member", False))
    return status not in {"left", "kicked"}

async def is_user_subscribed(user_id):
    channels = await get_required_channels()
    for channel in channels:
        try:
            member = await bot.get_chat_member(channel["channel_id"], user_id)
        except Exception as exc:
            logging.warning("[subscription] Cannot check %s for %s: %s", channel["channel_id"], user_id, exc)
            return False
        if not is_active_chat_member(member):
            return False
    return True

async def send_subscription_prompt(target):
    channels = await get_required_channels()
    if not channels:
        return
    text = "<b>Требуется подписка</b>\n\nПодпишитесь на все каналы ниже, затем нажмите «Проверить подписку»."
    markup = kb_required_subscription(channels)
    if isinstance(target, CallbackQuery):
        try:
            await target.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
        except Exception:
            await target.message.answer(text, parse_mode="HTML", reply_markup=markup)
        await target.answer()
    else:
        await target.answer(text, parse_mode="HTML", reply_markup=markup)

async def show_main_menu(target, user_id, text="Главное меню"):
    buyer = await is_buyer(user_id)
    if text in ("Главное меню", "Добро пожаловать!"):
        text = await build_dashboard_text(user_id)
    if isinstance(target, CallbackQuery):
        try:
            await target.message.edit_text(text, parse_mode="HTML", reply_markup=kb_main(buyer), link_preview_options={"is_disabled": True})
        except Exception:
            await target.message.answer(text, parse_mode="HTML", reply_markup=kb_main(buyer), disable_web_page_preview=True)
        await target.answer()
    else:
        await target.answer(text, parse_mode="HTML", reply_markup=kb_main(buyer), disable_web_page_preview=True)

async def show_admin_panel(target):
    mode_prices = [(label, await get_room_price("token", mode)) for mode, label in TOKEN_MODES.items()]
    required_channels = await get_required_channels()
    min_wd       = await get_setting("min_withdraw")
    waiting      = await get_waiting_count()
    status       = "работает" if bot_enabled else "выключен"
    text = (
        f"<b>Панель администратора</b>\n\n"
        + "".join(f"{escape(label)}: <b>{price:.2f}$</b>\n" for label, price in mode_prices)
        + f"Мин. вывод: <b>{min_wd}$</b>\n"
        f"В очереди: <b>{waiting}</b>\n"
        f"Обязательная подписка: <b>{len(required_channels)} канал(ов)</b>\n"
        f"Статус бота: <b>{status}</b>"
    )
    if isinstance(target, CallbackQuery):
        try:
            await target.message.edit_text(text, parse_mode="HTML", reply_markup=kb_admin(bot_enabled))
        except Exception:
            await target.message.answer(text, parse_mode="HTML", reply_markup=kb_admin(bot_enabled))
        await target.answer()
    else:
        await target.answer(text, parse_mode="HTML", reply_markup=kb_admin(bot_enabled))

@router.callback_query(F.data == "admin_history")
async def cb_admin_history(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return
    items = await get_admin_history_items()
    await callback.answer(f"Найдено заявок: {len(items)}")
    if not items:
        await callback.message.answer("Необработанных заявок нет.", reply_markup=kb_admin(bot_enabled))
    else:
        for item in items:
            seller = await get_user(item.get("seller_id")) or {}
            seller_name = escape(seller.get("full_name") or str(item.get("seller_id")))
            if seller.get("username"):
                seller_name += f" (@{escape(seller['username'])})"
            caption = (
                f"Заявка #{item['id']}\n"
                f"Продавец: {seller_name}\n"
                f"Вариант: {escape(TOKEN_MODES.get(item.get('token_mode'), 'Токены'))}\n"
                "Выберите действие: принять или отклонить."
            )
            if item.get("source_file_id"):
                try:
                    await send_queue_media(item, callback.from_user.id, caption, kb_token_offer(item["id"]))
                    continue
                except Exception:
                    logging.exception("[admin_history] failed to send file for %s", item.get("id"))
            await bot.send_message(callback.from_user.id, caption, parse_mode="HTML", reply_markup=kb_token_offer(item["id"]))
    total, waiting, accepted, rejected, completed = await get_admin_history_stats()
    await bot.send_message(
        callback.from_user.id,
        "<b>Статистика заявок</b>\n\n"
        f"Всего заявок: <b>{total}</b>\n"
        f"Ожидают решения: <b>{waiting}</b>\n"
        f"Приняты: <b>{accepted}</b>\n"
        f"Отклонены: <b>{rejected}</b>\n"
        f"Завершены: <b>{completed}</b>",
        parse_mode="HTML",
        reply_markup=kb_admin(bot_enabled),
    )

async def do_withdraw(target, amount):
    user_id = target.from_user.id
    amount = round(float(amount), 2)
    debited = amount > 0 and await withdraw_amount(user_id, amount)
    if not debited:
        text = "Не удалось создать заявку: проверьте актуальный баланс."
        if isinstance(target, CallbackQuery):
            await target.message.answer(text)
            await target.answer("Недостаточно средств", show_alert=True)
        else:
            await target.answer(text)
        return

    username = f"@{escape(target.from_user.username)}" if target.from_user.username else "не указан"
    full_name = escape(target.from_user.full_name or "не указано")
    admin_text = (
        "💸 <b>Новая заявка на выплату</b>\n\n"
        f"Пользователь: <b>{username}</b>\n"
        f"Имя: <b>{full_name}</b>\n"
        f"ID: <code>{user_id}</code>\n"
        f"Сумма к выплате: <b>{amount:.2f}$</b>\n\n"
        "Сумма уже списана с баланса пользователя."
    )
    try:
        await bot.send_message(ADMIN_IDS[0], admin_text, parse_mode="HTML")
    except Exception:
        await restore_withdraw_amount(user_id, amount)
        logging.exception("[withdraw] Failed to notify the main admin; balance restored")
        text = "Не удалось отправить заявку администратору. Баланс восстановлен, попробуйте позже."
        if isinstance(target, CallbackQuery):
            await target.message.answer(text)
            await target.answer("Заявка не отправлена", show_alert=True)
        else:
            await target.answer(text)
        return

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET total_withdrawn=COALESCE(total_withdrawn,0)+? WHERE user_id=?", (amount, user_id))
        await db.commit()

    text = (
        f"Заявка на выплату <b>{amount:.2f}$</b> отправлена администратору.\n\n"
        "Сумма списана с вашего баланса. Ожидайте выплату."
    )
    if isinstance(target, CallbackQuery):
        await target.message.answer(text, parse_mode="HTML")
        await target.answer("Заявка отправлена")
    else:
        await target.answer(text, parse_mode="HTML")

async def midnight_queue_reset_task():
    msk = ZoneInfo("Europe/Moscow")
    while True:
        try:
            import datetime as dt
            now_dt   = dt.datetime.now(msk)
            tomorrow = dt.datetime.combine(now_dt.date(), dt.time(0, 0, 0), tzinfo=msk) + dt.timedelta(days=1)
            wait_sec = (tomorrow - now_dt).total_seconds()
            await asyncio.sleep(wait_sec)
            await clear_waiting_queue()
            _presence_tracker.clear()
            _paused_sellers.clear()
            logging.info("[midnight_reset] Queue cleared at MSK midnight")
        except Exception as e:
            logging.error(f"[midnight_reset] {e}")
            await asyncio.sleep(60)

PRESENCE_SCHEDULE = [60, 120, 320, 320, 320, 320, 320, 320]

async def presence_ping_task():
    await asyncio.sleep(10)
    while True:
        try:
            sellers = await get_sellers_with_waiting()
            for sid in sellers:
                if sid in _paused_sellers:
                    continue
                if sid not in _presence_tracker:
                    _presence_tracker[sid] = {"step": 0, "last_ping": 0}
                tr = _presence_tracker[sid]
                step = tr["step"]
                if step >= len(PRESENCE_SCHEDULE):
                    continue
                delay = PRESENCE_SCHEDULE[step]
                now = _time.time()
                if tr["last_ping"] == 0:
                    tr["last_ping"] = now
                    continue
                if now - tr["last_ping"] >= delay:
                    _paused_sellers.add(sid)
                    tr["last_ping"] = now
                    tr["step"] = step + 1
                    try:
                        kb = InlineKeyboardMarkup(inline_keyboard=[
                            [ui_button("Я на месте", icon="lightning", callback_data=f"im_here:{sid}", style="success")]
                        ])
                        await bot.send_message(
                            sid,
                            "Ваши номера приостановлены.\nНажмите кнопку чтобы вернуть их в очередь.",
                            reply_markup=kb)
                    except Exception:
                        pass
        except Exception as e:
            logging.error(f"[presence_ping] {e}")
        await asyncio.sleep(15)


def build_user_stats_text(user, txs, is_buyer=False) -> str:
    total = sum(t["amount"] for t in txs)
    if is_buyer:
        lines = [
            f"Статистика покупателя",
            f"Имя: {user['full_name']}",
            f"ID: {user['user_id']}",
            f"",
            f"Всего куплено номеров: {len(txs)}",
            f"",
            f"Купленные номера:",
        ]
        if txs:
            for t in txs:
                lines.append(f"  {t['phone']}  |  {t['created_at']}")
        else:
            lines.append("  Нет покупок")
    else:
        lines = [
            f"Статистика продавца",
            f"Имя: {user['full_name']}",
            f"ID: {user['user_id']}",
            f"",
            f"Всего продано номеров: {len(txs)}",
            f"Всего заработано: {total:.2f}$",
            f"Текущий баланс: {user['balance']:.2f}$",
            f"",
            f"Проданные номера:",
        ]
        if txs:
            for t in txs:
                lines.append(f"  {t['phone']}  |  {t['amount']:.2f}$  |  {t['created_at']}")
        else:
            lines.append("  Нет продаж")
    return "\n".join(lines)

def build_admin_stats_text(users, txs) -> str:
    total_paid   = [t for t in txs if t["status"] == "paid"]
    total_earned = sum(t["amount"] for t in total_paid)
    lines = [
        f"Полная статистика",
        f"Дата: {date.today().isoformat()}",
        f"",
        f"Всего транзакций (оплачено): {len(total_paid)}",
        f"Общая сумма: {total_earned:.2f}$",
        f"Всего пользователей: {len(users)}",
        f"",
        f"--- Пользователи ---",
    ]
    for u in users:
        uname = f"@{u['username']}" if u['username'] else u['full_name']
        lines.append(f"{uname} (ID: {u['user_id']}) | баланс: {u['balance']:.2f}$ | продано: {u['total_sold']}")
    lines += ["", "--- Все транзакции ---"]
    for t in txs:
        uname = f"@{t['username']}" if t.get('username') else t.get('full_name', '?')
        status = t["status"]
        lines.append(f"{t['created_at']}  |  {t['phone']}  |  {t['amount']:.2f}$  |  {status}  |  продавец: {uname} (ID: {t['seller_id']})")
    return "\n".join(lines)


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await get_or_create_user(message.from_user.id, message.from_user.username or "", message.from_user.full_name)
    await show_main_menu(message, message.from_user.id)

@router.callback_query(F.data == "subscription_check")
async def cb_subscription_check(callback: CallbackQuery, state: FSMContext):
    if not await is_user_subscribed(callback.from_user.id):
        await send_subscription_prompt(callback)
        return
    await get_or_create_user(
        callback.from_user.id,
        callback.from_user.username or "",
        callback.from_user.full_name,
    )
    await state.clear()
    await show_main_menu(callback, callback.from_user.id)

@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    await show_admin_panel(message)

@router.callback_query(F.data == "admin_back")
async def cb_admin_back(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_admin_panel(callback)

@router.callback_query(F.data == "admin_toggle_bot")
async def cb_admin_toggle_bot(callback: CallbackQuery):
    global bot_enabled
    bot_enabled = not bot_enabled
    status = "включён" if bot_enabled else "выключен"
    await callback.answer(f"Бот {status}!", show_alert=True)
    await show_admin_panel(callback)

def required_channel_admin_keyboard(channels):
    rows = [[ui_button("Добавить канал", icon="plus", callback_data="admin_required_add", style="success")]]
    for channel in channels:
        title = str(channel["title"]).strip()[:40] or f"@{channel['username']}"
        rows.append([
            ui_button(
                f"Удалить: {title}",
                icon="minus",
                callback_data=f"admin_required_remove:{channel['channel_id']}",
                style="danger",
            )
        ])
    rows.append([ui_button("Назад в панель", icon="back", callback_data="admin_back", style="primary")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

async def show_required_channels(target):
    channels = await get_required_channels()
    if channels:
        lines = ["<b>Обязательная подписка</b>", "", "Пользователь должен состоять во всех каналах:"]
        for index, channel in enumerate(channels, start=1):
            title = escape(str(channel["title"]) or f"@{channel['username']}")
            url = escape(channel["invite_url"], quote=True)
            lines.append(f'{index}. <a href="{url}">{title}</a>')
        text = "\n".join(lines)
    else:
        text = (
            "<b>Обязательная подписка</b>\n\n"
            "Каналы не добавлены. Ограничение выключено, бот доступен всем пользователям."
        )
    markup = required_channel_admin_keyboard(channels)
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
        await target.answer()
    else:
        await target.answer(text, parse_mode="HTML", reply_markup=markup)

def parse_public_channel_username(value):
    value = (value or "").strip()
    if value.startswith("@"):
        username = value[1:]
    else:
        match = re.fullmatch(
            r"(?:https?://)?(?:t\.me|telegram\.me)/([A-Za-z0-9_]{5,32})/?(?:\?[^\s]+)?",
            value,
            flags=re.IGNORECASE,
        )
        username = match.group(1) if match else ""
    return username if re.fullmatch(r"[A-Za-z0-9_]{5,32}", username) else None

@router.callback_query(F.data == "admin_required_channels")
async def cb_admin_required_channels(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return
    await state.clear()
    await show_required_channels(callback)

@router.callback_query(F.data == "admin_required_add")
async def cb_admin_required_add(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return
    await state.set_state(AdminStates.add_required_channel)
    await callback.message.edit_text(
        "Пришлите публичную ссылку на канал.\n\n"
        "Формат: <b>https://t.me/channel_name</b>\n\n"
        "Перед добавлением сделайте бота администратором этого канала.",
        parse_mode="HTML",
        reply_markup=kb_admin_back(),
    )
    await callback.answer()

@router.message(AdminStates.add_required_channel)
async def process_required_channel(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    username = parse_public_channel_username(message.text)
    if not username:
        await message.answer("Пришлите публичную ссылку вида https://t.me/channel_name или @channel_name.")
        return
    try:
        chat = await bot.get_chat(f"@{username}")
        chat_type = getattr(chat.type, "value", chat.type)
        if chat_type not in {"channel", "supergroup"}:
            await message.answer("Можно добавить только канал или группу Telegram.")
            return
        me = await bot.get_me()
        bot_member = await bot.get_chat_member(chat.id, me.id)
        bot_status = getattr(bot_member.status, "value", bot_member.status)
        if bot_status not in {"administrator", "creator", "owner"}:
            await message.answer("Сначала добавьте бота администратором канала, затем пришлите ссылку ещё раз.")
            return
        canonical_username = (chat.username or username).lstrip("@")
        title = chat.title or f"@{canonical_username}"
        await add_required_channel(chat.id, title, canonical_username, f"https://t.me/{canonical_username}")
    except Exception as exc:
        logging.warning("[subscription] Cannot add @%s: %s", username, exc)
        await message.answer(
            "Не удалось добавить канал. Проверьте ссылку и убедитесь, что бот добавлен в канал администратором."
        )
        return
    await state.clear()
    await message.answer(f"Канал <b>{escape(title)}</b> добавлен в обязательную подписку.", parse_mode="HTML")
    await show_required_channels(message)

@router.callback_query(F.data.startswith("admin_required_remove:"))
async def cb_admin_required_remove(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return
    try:
        channel_id = int(callback.data.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        await callback.answer("Некорректный канал.", show_alert=True)
        return
    await remove_required_channel(channel_id)
    await show_required_channels(callback)

@router.callback_query(F.data == "admin_room_prices")
async def cb_admin_room_prices(callback: CallbackQuery):
    await callback.message.edit_text(
        "Выберите комнату, для которой нужно изменить прайс:",
        reply_markup=kb_admin_rooms("admin_price_room")
    )
    await callback.answer()

@router.callback_query(F.data == "admin_token_names")
async def cb_admin_token_names(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return
    await callback.message.edit_text("Выберите вариант сдачи для переименования:", reply_markup=kb_admin_token_names())
    await callback.answer()

@router.callback_query(F.data.startswith("admin_rename_mode:"))
async def cb_admin_rename_mode(callback: CallbackQuery, state: FSMContext):
    mode = callback.data.split(":", 1)[1]
    if mode not in TOKEN_MODES:
        await callback.answer("Неизвестный вариант.", show_alert=True)
        return
    await state.update_data(rename_token_mode=mode)
    await state.set_state(AdminStates.rename_token_mode)
    await callback.message.edit_text(
        f"Введите новое название для <b>{TOKEN_MODES[mode]}</b>:",
        parse_mode="HTML", reply_markup=kb_admin_back())
    await callback.answer()

@router.message(AdminStates.rename_token_mode)
async def process_rename_token_mode(message: Message, state: FSMContext):
    name = " ".join((message.text or "").split()).strip()
    data = await state.get_data()
    mode = data.get("rename_token_mode")
    if mode not in TOKEN_MODES:
        await state.clear()
        await message.answer("Вариант сдачи не выбран.")
        await show_admin_panel(message)
        return
    if not name or len(name) > 48:
        await message.answer("Введите название от 1 до 48 символов.")
        return
    await set_setting(f"token_mode_name_{mode}", name)
    TOKEN_MODES[mode] = name
    await state.clear()
    await message.answer(f"Название изменено: <b>{escape(name)}</b>", parse_mode="HTML")
    await show_admin_panel(message)

@router.callback_query(F.data.startswith("admin_price_room:"))
async def cb_admin_price_room(callback: CallbackQuery, state: FSMContext):
    parts = callback.data.split(":")
    room = parts[1] if len(parts) > 1 else ""
    token_mode = parts[2] if len(parts) > 2 else None
    if room not in ROOM_NAMES or (room == "token" and token_mode not in TOKEN_MODES):
        await callback.answer("Неизвестная комната.", show_alert=True)
        return
    await state.update_data(price_room=room, price_token_mode=token_mode)
    await state.set_state(AdminStates.set_room_price)
    await callback.message.edit_text(
        f"Введите новый прайс для <b>{TOKEN_MODES.get(token_mode, ROOM_NAMES[room])}</b> ($):\n"
        "Пример: <b>3</b> или <b>2.5</b>",
        parse_mode="HTML", reply_markup=kb_admin_back()
    )
    await callback.answer()

@router.message(AdminStates.set_room_price)
async def process_room_price(message: Message, state: FSMContext):
    try:
        price = float((message.text or "").strip().replace(",", "."))
        if price < 0:
            raise ValueError
    except ValueError:
        await message.answer("Введите неотрицательное число, например: 3 или 2.5")
        return
    data = await state.get_data()
    room = data.get("price_room")
    token_mode = data.get("price_token_mode")
    if room not in ROOM_NAMES:
        await state.clear()
        await message.answer("Комната не выбрана.")
        await show_admin_panel(message)
        return
    await set_setting(f"price_{room}_{token_mode}" if room == "token" and token_mode else f"price_{room}", str(price))
    await state.clear()
    await message.answer(
        f"Прайс <b>{TOKEN_MODES.get(token_mode, ROOM_NAMES[room])}</b>: <b>{price:.2f}$</b>",
        parse_mode="HTML"
    )
    await show_admin_panel(message)

@router.callback_query(F.data == "admin_set_min_wd")
async def cb_admin_set_min_wd(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.set_min_wd)
    await callback.message.edit_text("Введите минимальную сумму вывода ($):\nПример: <b>5</b>",
                                     parse_mode="HTML", reply_markup=kb_admin_back())
    await callback.answer()

@router.message(AdminStates.set_min_wd)
async def process_set_min_wd(message: Message, state: FSMContext):
    try:
        amount = float(message.text.strip().replace(",", "."))
        await set_setting("min_withdraw", str(amount))
        await state.clear()
        await message.answer(f"Мин. сумма вывода: <b>{amount}$</b>", parse_mode="HTML")
        await show_admin_panel(message)
    except ValueError:
        await message.answer("Введите число, например: 5")

@router.callback_query(F.data == "admin_add_buyer")
async def cb_admin_add_buyer(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.add_buyer)
    await callback.message.edit_text(
        "Введите ID или @username пользователя.\n\n"
        "После назначения он сразу получит доступ к токенам.",
        reply_markup=kb_admin_back())
    await callback.answer()

@router.callback_query(F.data.startswith("admin_buyer_room:"))
async def cb_admin_buyer_room(callback: CallbackQuery, state: FSMContext):
    room = callback.data.split(":", 1)[1]
    if room not in ROOM_NAMES:
        await callback.answer("Неизвестная комната.", show_alert=True)
        return
    await state.update_data(buyer_room=room)
    await state.set_state(AdminStates.add_buyer)
    await callback.message.edit_text(
        f"Введите ID или @username покупателя для комнаты <b>{ROOM_NAMES[room]}</b>:",
        parse_mode="HTML", reply_markup=kb_admin_back())
    await callback.answer()

@router.message(AdminStates.add_buyer)
async def process_add_buyer(message: Message, state: FSMContext):
    user = await resolve_user_input(message.text)
    if not user:
        await message.answer("Пользователь не найден. Введите ID или @username.")
        return
    uid = user["user_id"]
    await set_buyer(uid, True)
    await state.clear()
    await message.answer(
        f"Пользователь <b>{uid}</b> назначен покупателем во всех комнатах.",
        parse_mode="HTML")
    try:
        await bot.send_message(
            uid,
            "Вам открыт доступ покупателя к токенам.",
            parse_mode="HTML", reply_markup=kb_main(True))
    except Exception:
        pass
    await show_admin_panel(message)

@router.callback_query(F.data == "admin_remove_buyer")
async def cb_admin_remove_buyer(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.remove_buyer)
    await callback.message.edit_text("Введите ID или @username пользователя у которого забрать доступ:",
                                     reply_markup=kb_admin_back())
    await callback.answer()

@router.message(AdminStates.remove_buyer)
async def process_remove_buyer(message: Message, state: FSMContext):
    user = await resolve_user_input(message.text)
    if not user:
        await message.answer("Пользователь не найден. Введите ID или @username.")
        return
    uid = user["user_id"]
    await set_buyer(uid, False)
    await state.clear()
    await message.answer(f"Пользователь <b>{uid}</b> лишён доступа.", parse_mode="HTML")
    await show_admin_panel(message)

@router.callback_query(F.data == "admin_add_priority")
async def cb_admin_add_priority(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.add_priority)
    await callback.message.edit_text(
        "Введите ID или @username пользователя для выдачи приоритета:",
        reply_markup=kb_admin_back())
    await callback.answer()

@router.message(AdminStates.add_priority)
async def process_add_priority(message: Message, state: FSMContext):
    user = await resolve_user_input(message.text)
    if not user:
        await message.answer("Пользователь не найден. Введите ID или @username.")
        return
    await set_priority(user["user_id"], True)
    await state.clear()
    await message.answer(f"Пользователь <b>{user['user_id']}</b> получил приоритет в очереди.", parse_mode="HTML")
    await show_admin_panel(message)

@router.callback_query(F.data == "admin_remove_priority")
async def cb_admin_remove_priority(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.remove_priority)
    await callback.message.edit_text(
        "Введите ID или @username пользователя у которого убрать приоритет:",
        reply_markup=kb_admin_back())
    await callback.answer()

@router.message(AdminStates.remove_priority)
async def process_remove_priority(message: Message, state: FSMContext):
    user = await resolve_user_input(message.text)
    if not user:
        await message.answer("Пользователь не найден. Введите ID или @username.")
        return
    await set_priority(user["user_id"], False)
    await state.clear()
    await message.answer(f"Приоритет у пользователя <b>{user['user_id']}</b> убран.", parse_mode="HTML")
    await show_admin_panel(message)

@router.callback_query(F.data == "admin_set_balance")
async def cb_admin_set_balance(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.set_balance_uid)
    await callback.message.edit_text(
        "Введите ID или @username пользователя, которому хотите изменить баланс:",
        reply_markup=kb_admin_back())
    await callback.answer()

@router.message(AdminStates.set_balance_uid)
async def process_set_balance_uid(message: Message, state: FSMContext):
    user = await resolve_user_input(message.text)
    if not user:
        await message.answer("Пользователь не найден. Введите ID или @username.")
        return
    uid = user["user_id"]
    await state.update_data(target_uid=uid)
    await state.set_state(AdminStates.set_balance_amt)
    await message.answer(
        f"Пользователь: <b>{user['full_name']}</b> (ID: {uid})\n"
        f"Текущий баланс: <b>{user['balance']:.2f}$</b>\n\n"
        f"Введите новый баланс:",
        parse_mode="HTML")

@router.message(AdminStates.set_balance_amt)
async def process_set_balance_amt(message: Message, state: FSMContext):
    try:
        amount = float(message.text.strip().replace(",", "."))
        data   = await state.get_data()
        uid    = data["target_uid"]
        await set_user_balance(uid, amount)
        await state.clear()
        await message.answer(
            f"Баланс пользователя <b>{uid}</b> установлен: <b>{amount:.2f}$</b>", parse_mode="HTML")
        await show_admin_panel(message)
    except ValueError:
        await message.answer("Введите число, например: 10 или 5.5")

@router.callback_query(F.data == "admin_stats")
async def cb_admin_stats(callback: CallbackQuery):
    waiting     = await get_waiting_count()
    token_price = await get_room_price("token")
    min_wd      = await get_setting("min_withdraw")
    users_today = await get_all_users_sold_today()

    lines = [
        "<b>Статистика</b>\n",
        f"В очереди: <b>{waiting}</b>",
        f"Прайс токенов: <b>{token_price:.2f}$</b>",
        f"Мин. вывод: <b>{min_wd}$</b>\n",
        "<b>Продажи сегодня:</b>",
    ]
    if users_today:
        for u in users_today:
            uname = f"@{u['username']}" if u['username'] else u['full_name']
            lines.append(f"• {uname} (ID: {u['user_id']}) — {u['sold_today']} шт.")
    else:
        lines.append("Нет продаж сегодня")

    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:4000] + "\n..."

    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb_admin_stats())
    await callback.answer()

@router.callback_query(F.data == "admin_stats_txt")
async def cb_admin_stats_txt(callback: CallbackQuery):
    await callback.answer("Генерирую файл...")
    users = await get_all_users()
    txs   = await get_all_transactions()
    content = build_admin_stats_text(users, txs)
    filename = f"stats_{date.today().isoformat()}.txt"
    file = BufferedInputFile(content.encode("utf-8"), filename=filename)
    await callback.message.answer_document(file, caption="Полная статистика")

@router.callback_query(F.data == "admin_block")
async def cb_admin_block(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.block_user)
    await callback.message.edit_text(
        "Введите ID или @username пользователя для блокировки:",
        reply_markup=kb_admin_back())
    await callback.answer()

@router.message(AdminStates.block_user)
async def process_block_user(message: Message, state: FSMContext):
    user = await resolve_user_input(message.text)
    if not user:
        await message.answer("Пользователь не найден. Введите ID или @username.")
        return
    await set_blocked(user["user_id"], True)
    await state.clear()
    await message.answer(f"Пользователь <b>{user['user_id']}</b> заблокирован.", parse_mode="HTML")
    await show_admin_panel(message)

@router.callback_query(F.data == "admin_unblock")
async def cb_admin_unblock(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.unblock_user)
    await callback.message.edit_text(
        "Введите ID или @username пользователя для разблокировки:",
        reply_markup=kb_admin_back())
    await callback.answer()

@router.message(AdminStates.unblock_user)
async def process_unblock_user(message: Message, state: FSMContext):
    user = await resolve_user_input(message.text)
    if not user:
        await message.answer("Пользователь не найден. Введите ID или @username.")
        return
    await set_blocked(user["user_id"], False)
    await state.clear()
    await message.answer(f"Пользователь <b>{user['user_id']}</b> разблокирован.", parse_mode="HTML")
    await show_admin_panel(message)

@router.callback_query(F.data == "admin_broadcast")
async def cb_admin_broadcast(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.broadcast)
    await callback.message.edit_text(
        "Введите текст рассылки:",
        reply_markup=kb_admin_back())
    await callback.answer()

@router.message(AdminStates.broadcast)
async def process_broadcast(message: Message, state: FSMContext):
    await state.clear()
    users  = await get_all_users()
    text   = message.text
    sent   = 0
    failed = 0
    for u in users:
        if u.get("is_buyer"):
            continue
        try:
            await bot.send_message(u["user_id"], text)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.05)
    await message.answer(
        f"Рассылка завершена.\nОтправлено: <b>{sent}</b>\nОшибок: <b>{failed}</b>",
        parse_mode="HTML")
    await show_admin_panel(message)


@router.callback_query(F.data.startswith("im_here:"))
async def cb_im_here(callback: CallbackQuery):
    sid = int(callback.data.split(":")[1])
    if callback.from_user.id != sid:
        await callback.answer("Это не ваша кнопка.", show_alert=True)
        return
    _paused_sellers.discard(sid)
    if sid in _presence_tracker:
        _presence_tracker[sid]["last_ping"] = _time.time()
    await callback.message.edit_text("Вы снова в очереди!")
    await callback.answer("Номера возвращены в очередь.")

@router.callback_query(F.data == "back_main")
async def cb_back_main(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_main_menu(callback, callback.from_user.id, "Главное меню")

@router.callback_query(F.data == "menu_instruction")
async def cb_instruction(callback: CallbackQuery):
    buyer = await is_buyer(callback.from_user.id)
    if buyer:
        text = (
            "<b>Инструкция</b>\n\n"
            "<b>Для покупателей:</b>\n"
            "1. Нажмите <b>Купить номер</b>\n"
            "2. Нажмите <b>Получить код</b>\n"
            "3. После входа нажмите <b>Вход выполнен</b>\n"
            "4. Заявка завершится автоматически, оплачивать её не нужно\n"
            "5. Если вы сделали 5 отмен за 10 минут - вы не сможете делать отмены в течение 30 минут"
        )
    else:
        text = (
            "<b>Инструкция</b>\n\n"
            "<b>Для продавцов:</b>\n"
            "1. Нажмите <b>Продать номер</b>\n"
            "2. Введите номер телефона 79XXXXXXXXX\n"
            "3. Номер встанет в очередь\n"
            "4. Когда покупатель запросит код — вам придёт сообщение\n"
            "5. <b>Ответьте</b> на него кодом из СМС\n"
            "6. После подтверждения входа деньги придут на баланс автоматически\n\n"
            "<b>Вывод:</b> Профиль — Вывод средств — выберите сумму — заявка уйдёт администратору"
        )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb_back())
    await callback.answer()

@router.callback_query(F.data == "menu_support")
async def cb_support(callback: CallbackQuery):
    await callback.message.edit_text(
        "<b>Поддержка</b>\n\nПо всем вопросам: @RoslerX\n",
        parse_mode="HTML", reply_markup=kb_back())
    await callback.answer()

@router.callback_query(F.data == "menu_accounts")
async def cb_accounts(callback: CallbackQuery):
    uid = callback.from_user.id
    active = await get_queue_item_for_buyer(uid)
    transactions = await get_buyer_transactions(uid) if await is_buyer(uid) else await get_user_transactions(uid)
    lines = ["📑 <b>Мои аккаунты</b>", ""]
    if active:
        label = "Токен" if active.get("room") == "token" else "Номер"
        lines.append(f"В работе: {label} <b>{escape(queue_item_label(active))}</b>")
    else:
        lines.append("В работе: <b>нет активной заявки</b>")
    lines.append(f"Завершено: <b>{len(transactions)}</b>")
    await callback.message.edit_text("\n".join(lines), parse_mode="HTML", reply_markup=kb_back())
    await callback.answer()

@router.callback_query(F.data == "menu_balance")
async def cb_balance(callback: CallbackQuery):
    user = await get_user(callback.from_user.id)
    balance = float(user.get("balance") or 0) if user else 0
    text = (
        "🪙 <b>Баланс</b>\n\n"
        f"Доступно: <b>${balance:.2f}</b>\n"
        f"💸 Доступно к выплате: <b>${balance:.2f}</b>"
    )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb_profile(False))
    await callback.answer()

@router.callback_query(F.data == "menu_profile")
async def cb_profile(callback: CallbackQuery):
    user = await get_user(callback.from_user.id)
    if not user:
        await show_main_menu(callback, callback.from_user.id)
        return
    uid        = callback.from_user.id
    buyer_flag = await is_buyer(uid)
    if buyer_flag:
        text = (
            f"<b>{escape(user.get('full_name') or 'Профиль')}</b>\n\n"
            f"Куплено сегодня: <b>{await get_buyer_bought_today(uid)}</b>\n"
            f"Куплено всего: <b>{await get_buyer_bought_total(uid)}</b>"
        )
    else:
        stats = await get_seller_profile_stats(uid)
        text = (
            f"<b>{escape(user.get('full_name') or 'Профиль')}</b>\n\n"
            f"Сдано: <b>{stats['submitted']}</b>\n"
            f"Принято: <b>{stats['accepted']}</b>\n"
            f"Отклонено: <b>{stats['rejected']}</b>\n"
            f"К выплате: <b>${await get_user_earned_today(uid):.2f}</b>\n"
            f"Выплачено: <b>${float(user.get('total_withdrawn') or 0):.2f}</b>"
        )
    await callback.message.edit_text(text, parse_mode="HTML",
        reply_markup=kb_profile(buyer=await is_buyer(uid), notifications_enabled=bool(user.get("notifications_enabled", 1))))
    await callback.answer()

@router.callback_query(F.data == "profile_notifications")
async def cb_profile_notifications(callback: CallbackQuery):
    user = await get_user(callback.from_user.id)
    enabled = not bool(user.get("notifications_enabled", 1)) if user else True
    await set_user_notifications(callback.from_user.id, enabled)
    await cb_profile(callback)

@router.callback_query(F.data == "profile_stats")
async def cb_profile_stats(callback: CallbackQuery):
    uid        = callback.from_user.id
    user       = await get_user(uid)
    buyer_flag = await is_buyer(uid)
    if buyer_flag:
        txs   = await get_buyer_transactions(uid)
        lines = [
            "<b>Ваша статистика</b>\n",
            f"Всего куплено: <b>{len(txs)}</b> номеров",
            "<b>Купленные номера:</b>",
        ]
        if txs:
            for t in txs[:30]:
                lines.append(f"• {t['phone']} — {t['created_at'][:10]}")
            if len(txs) > 30:
                lines.append(f"... и ещё {len(txs) - 30} (скачайте .TXT)")
        else:
            lines.append("Нет покупок")
    else:
        txs   = await get_user_transactions(uid)
        total = sum(t["amount"] for t in txs)
        lines = [
            "<b>Ваша статистика</b>\n",
            f"Всего продано: <b>{len(txs)}</b> номеров",
            f"Всего заработано: <b>{total:.2f}$</b>",
            f"Текущий баланс: <b>{user['balance']:.2f}$</b>\n",
            "<b>Проданные номера:</b>",
        ]
        if txs:
            for t in txs[:30]:
                lines.append(f"• {t['phone']} — {t['amount']:.2f}$ — {t['created_at'][:10]}")
            if len(txs) > 30:
                lines.append(f"... и ещё {len(txs) - 30} (скачайте .TXT)")
        else:
            lines.append("Нет продаж")
    text = "\n".join(lines)
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb_user_stats())
    await callback.answer()

@router.callback_query(F.data == "profile_stats_txt")
async def cb_profile_stats_txt(callback: CallbackQuery):
    await callback.answer("Генерирую файл...")
    uid        = callback.from_user.id
    user       = await get_user(uid)
    buyer_flag = await is_buyer(uid)
    if buyer_flag:
        txs     = await get_buyer_transactions(uid)
        content = build_user_stats_text(user, txs, is_buyer=True)
    else:
        txs     = await get_user_transactions(uid)
        content = build_user_stats_text(user, txs, is_buyer=False)
    filename = f"my_stats_{date.today().isoformat()}.txt"
    file = BufferedInputFile(content.encode("utf-8"), filename=filename)
    await callback.message.answer_document(file, caption="Ваша статистика")


@router.callback_query(F.data == "withdraw")
async def cb_withdraw(callback: CallbackQuery, state: FSMContext):
    user = await get_user(callback.from_user.id)
    if not user:
        await callback.answer("Профиль не найден", show_alert=True)
        return
    min_wd  = float(await get_setting("min_withdraw"))
    balance = user["balance"]
    if balance < min_wd:
        await callback.answer(f"Минимум для вывода: {min_wd}$\nВаш баланс: {balance:.2f}$", show_alert=True)
        return
    await state.set_state(WithdrawStates.enter_amount)
    await state.update_data(balance=balance, min_wd=min_wd)
    await callback.message.edit_text(
        f"<b>Вывод средств</b>\n\n"
        f"Ваш баланс: <b>{balance:.2f}$</b>\n"
        f"Минимум: <b>{min_wd}$</b>\n\n"
        f"Введите сумму или нажмите <b>Вывести всё</b>:",
        parse_mode="HTML", reply_markup=kb_withdraw(balance))
    await callback.answer()

@router.callback_query(F.data == "withdraw_all")
async def cb_withdraw_all(callback: CallbackQuery, state: FSMContext):
    data    = await state.get_data()
    balance = data.get("balance", 0)
    await state.clear()
    await do_withdraw(callback, balance)

@router.callback_query(F.data == "withdraw_cancel")
async def cb_withdraw_cancel(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await show_main_menu(callback, callback.from_user.id, "Главное меню")

@router.message(WithdrawStates.enter_amount)
async def process_withdraw_amount(message: Message, state: FSMContext):
    data    = await state.get_data()
    balance = data.get("balance", 0)
    min_wd  = data.get("min_wd", 0)
    try:
        amount = float(message.text.strip().replace(",", "."))
    except ValueError:
        await message.answer("Введите число, например: 5 или 2.5")
        return
    if amount < min_wd:
        await message.answer(f"Минимальная сумма: <b>{min_wd}$</b>", parse_mode="HTML")
        return
    if amount > balance:
        await message.answer(f"Недостаточно средств. Баланс: <b>{balance:.2f}$</b>", parse_mode="HTML")
        return
    await state.clear()
    await do_withdraw(message, amount)


def kb_sell():
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button("Сдача токенов", icon="token", callback_data="sell_room:token", style="success")],
        [ui_button("Главное меню", icon="back", callback_data="back_main", style="primary")],
    ])

def kb_buy_rooms(room=None):
    rooms = ["token"]
    labels = {"token": "TOKEN"}
    icons = {"token": "token"}
    styles = {"token": "success"}
    rows = [[ui_button(labels[r], icon=icons[r], callback_data=f"buy_room:{r}", style=styles[r])] for r in rooms]
    rows.append([ui_button("Главное меню", icon="back", callback_data="back_main", style="primary")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def kb_room(room, queue_id=None):
    rows = [[ui_button("Обновить", icon="lightning", callback_data=f"room_refresh:{room}:{queue_id or 0}", style="primary")]]
    if queue_id:
        rows.append([ui_button("Выйти из комнаты", icon="back", callback_data=f"cancel_number:{queue_id}", style="danger")])
    else:
        rows.append([ui_button("Выйти из комнаты", icon="back", callback_data="room_exit", style="danger")])
    rows.append([ui_button("Комнаты и токены", icon="catalog", callback_data="rooms_menu", style="success")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

ROOM_NAMES = {"token": "Токены"}

async def build_room_text(room):
    participants = await get_room_participants(room)
    name = ROOM_NAMES.get(room, room.upper())
    return (
        f"🎉 <b>Комната {name}</b>\n"
        "Ты в комнате\n\n"
        f"╰ Участников: <b>{participants}</b>"
    )

ROOMS_TEXT = (
    "🎉 <b>Работа с токенами</b>\n\n"
    "Выберите вариант токенов для сдачи или отправки заявки."
)

TOKEN_MODES = {
    "web_2fa": "WEB 2FA / Без",
    "android_2fa": "ANDROID 2FA / Без",
    "web": "WEB 2FA",
    "android": "ANDROID 2FA",
}

async def load_token_mode_names():
    for mode, default in (("web_2fa", "WEB 2FA / Без"), ("android_2fa", "ANDROID 2FA / Без"), ("web", "WEB 2FA"), ("android", "ANDROID 2FA")):
        value = await get_setting(f"token_mode_name_{mode}")
        TOKEN_MODES[mode] = value or default

def kb_token_modes(prefix):
    return InlineKeyboardMarkup(inline_keyboard=[
        [ui_button(TOKEN_MODES.get("web_2fa", "WEB 2FA / Без"), icon="token", callback_data=f"{prefix}:web_2fa")],
        [ui_button(TOKEN_MODES.get("android_2fa", "ANDROID 2FA / Без"), icon="token", callback_data=f"{prefix}:android_2fa")],
        [ui_button(TOKEN_MODES.get("web", "WEB 2FA"), icon="token", callback_data=f"{prefix}:web")],
        [ui_button(TOKEN_MODES.get("android", "ANDROID 2FA"), icon="token", callback_data=f"{prefix}:android")],
        [ui_button("Назад", icon="back", callback_data="back_main", style="primary")],
    ])

@router.callback_query(F.data == "menu_sell")
async def cb_sell(callback: CallbackQuery, state: FSMContext):
    await callback.message.edit_text(
        "Выберите вариант токенов:", reply_markup=kb_token_modes("sell_mode"))
    await state.set_state(SellStates.choose_room)
    await callback.answer()

@router.callback_query(F.data.startswith("sell_room:"))
async def cb_sell_room(callback: CallbackQuery, state: FSMContext):
    room = callback.data.split(":", 1)[1]
    if room == "token":
        await join_room(callback.from_user.id, room)
        await callback.message.edit_text(
            "Выберите вариант токенов:", reply_markup=kb_token_modes("sell_mode"))
        await callback.answer()
        return
    await callback.answer("Доступна только сдача токенов.", show_alert=True)

@router.callback_query(F.data.startswith("sell_mode:"))
async def cb_sell_mode(callback: CallbackQuery, state: FSMContext):
    mode = callback.data.split(":", 1)[1]
    if mode not in TOKEN_MODES:
        await callback.answer("Неизвестный тип токена.", show_alert=True)
        return
    await join_room(callback.from_user.id, "token")
    await state.update_data(room="token", token_mode=mode)
    await state.set_state(SellStates.waiting_phone)
    await callback.message.edit_text(
        f"Вы выбрали: <b>{TOKEN_MODES[mode]}</b>.\nОтправьте файл с токенами.",
        parse_mode="HTML", reply_markup=kb_back())
    await callback.answer()

@router.callback_query(F.data == "sell_single")
async def cb_sell_single(callback: CallbackQuery, state: FSMContext):
    msg = await callback.message.edit_text(
        "Введите номер телефона для продажи\nФормат: <b>79XXXXXXXXX</b> или <b>+79XXXXXXXXX</b> или <b>89XXXXXXXXX</b>",
        parse_mode="HTML", reply_markup=kb_back())
    await state.set_state(SellStates.waiting_phone)
    await state.update_data(prompt_msg_id=msg.message_id)
    await callback.answer()

@router.callback_query(F.data == "sell_batch")
async def cb_sell_batch(callback: CallbackQuery, state: FSMContext):
    msg = await callback.message.edit_text(
        "Введите номера телефонов, каждый с новой строки:\n\n<b>7XXXXXXXXXX\n7XXXXXXXXXX\n7XXXXXXXXXX\n7XXXXXXXXXX</b>",
        parse_mode="HTML", reply_markup=kb_back())
    await state.set_state(SellStates.waiting_batch)
    await state.update_data(prompt_msg_id=msg.message_id)
    await callback.answer()

@router.message(SellStates.waiting_phone)
async def process_phone(message: Message, state: FSMContext):
    data      = await state.get_data()
    room      = data.get("room", "sms")
    prompt_id = data.get("prompt_msg_id")
    if prompt_id:
        try:
            await bot.delete_message(message.chat.id, prompt_id)
        except Exception:
            pass
    media_type, file_id = extract_media(message)
    if room == "token" and not message.document:
        await message.answer("Отправьте токены именно файлом (документом).")
        return
    try:
        await message.delete()
    except Exception:
        pass

    if media_type and room in {"sms", "token"}:
        item = await add_media_to_queue(message, message.from_user.id, room, data.get("token_mode"))
        await state.clear()
        if item:
            label = "файл токенов"
            notified = await notify_token_buyers(item)
            await message.answer(
                f"{label.capitalize()} ({TOKEN_MODES.get(data.get('token_mode'), 'режим не указан')}) "
                f"добавлен в очередь. Уведомлено покупателей: <b>{notified}</b>.",
                parse_mode="HTML",
                reply_markup=kb_main(await is_buyer(message.from_user.id)))
        else:
            await message.answer("Не удалось принять файл. Пришлите фото или документ.")
        try:
            await message.delete()
        except Exception:
            pass
        return

    raw_text = (message.text or "").strip()
    if not raw_text:
        await state.clear()
        await message.answer("Отправьте данные текстовым сообщением.", reply_markup=kb_main(await is_buyer(message.from_user.id)))
        return
    if room == "token":
        await message.answer("Нужно отправить токены файлом.")
        return
    if room != "sms":
        await state.clear()
        await message.answer(
            "Для этой комнаты вводить номер или токен не нужно. Выберите комнату заново.",
            reply_markup=kb_main(await is_buyer(message.from_user.id)))
        return
    phone = raw_text.replace(" ", "").replace("-", "").replace("(", "").replace(")", "")

    if phone.startswith("+7"):
        digits = phone[2:]
    elif phone.startswith("8"):
        digits = phone[1:]
    elif phone.startswith("7") and len(phone) == 11:
        digits = phone[1:]
    else:
        buyer = await is_buyer(message.from_user.id)
        await message.answer(
            "Неверный формат. Принимаются номера начинающиеся на 7, +7 или 8.\nПример: 79161234567",
            reply_markup=kb_main(buyer))
        await state.clear()
        return

    if len(digits) != 10 or not digits.isdigit():
        buyer = await is_buyer(message.from_user.id)
        await message.answer(
            "Номер должен содержать 10 цифр после кода страны.\nПример: 79161234567",
            reply_markup=kb_main(buyer))
        await state.clear()
        return

    phone = "7" + digits
    result = await add_to_queue(phone, message.from_user.id, room)
    await state.clear()
    buyer = await is_buyer(message.from_user.id)

    if result == "duplicate":
        await message.answer(f"Номер <b>{phone}</b> уже в очереди.", parse_mode="HTML", reply_markup=kb_main(buyer))
        return

    price = await get_room_price(room)
    await message.answer("Главное меню:", reply_markup=kb_main(buyer))
    queue_msg = await message.answer(
        f"Номер <b>{phone}</b> добавлен в очередь.\nВы получите <b>{price}$</b> после продажи.\n\nОжидайте — когда покупатель запросит код, вы получите уведомление.",
        parse_mode="HTML"
    )
    await set_queue_msg_id(phone, queue_msg.message_id)

def _parse_phone(raw: str):
    phone = raw.strip().replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
    if phone.startswith("+7"):
        digits = phone[2:]
    elif phone.startswith("8"):
        digits = phone[1:]
    elif phone.startswith("7") and len(phone) == 11:
        digits = phone[1:]
    else:
        return None
    if len(digits) != 10 or not digits.isdigit():
        return None
    return "7" + digits

@router.message(SellStates.waiting_batch)
async def process_batch(message: Message, state: FSMContext):
    data      = await state.get_data()
    prompt_id = data.get("prompt_msg_id")
    if prompt_id:
        try:
            await bot.delete_message(message.chat.id, prompt_id)
        except Exception:
            pass
    try:
        await message.delete()
    except Exception:
        pass

    lines   = message.text.strip().split("\n")
    added   = []
    dupes   = []
    invalid = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        phone = _parse_phone(line)
        if not phone:
            invalid.append(line)
            continue
        result = await add_to_queue(phone, message.from_user.id, data.get("room", "sms"))
        if result == "duplicate":
            dupes.append(phone)
        else:
            added.append(phone)

    await state.clear()
    buyer = await is_buyer(message.from_user.id)
    price = await get_room_price(data.get("room", "sms"))
    parts = []
    if added:
        parts.append(f"Добавлено: <b>{len(added)}</b> номеров ({price}$ за каждый)")
    if dupes:
        parts.append(f"Дубликаты: <b>{len(dupes)}</b>")
    if invalid:
        parts.append(f"Неверный формат: <b>{len(invalid)}</b>")
    text = "\n".join(parts) if parts else "Ни один номер не добавлен."
    await message.answer(text, parse_mode="HTML", reply_markup=kb_main(buyer))


@router.callback_query(F.data == "menu_buy")
async def cb_buy(callback: CallbackQuery):
    if not await is_buyer(callback.from_user.id):
        await callback.answer("У вас нет доступа к покупке.", show_alert=True)
        return
    await callback.message.edit_text(
        "<b>Заявки на токены</b>\n\n"
        "Новые заявки будут приходить сюда автоматически.\n"
        "Нажмите «Принять», чтобы получить файл токенов.",
        parse_mode="HTML", reply_markup=kb_back())
    await callback.answer()

@router.callback_query(F.data == "take")
async def cb_take(callback: CallbackQuery, state: FSMContext):
    await callback.answer("Заявки приходят автоматически.", show_alert=True)

async def send_buyer_request(callback: CallbackQuery, room: str):
    if not await is_buyer(callback.from_user.id):
        await callback.answer("У вас нет доступа к покупке.", show_alert=True)
        return
    token_mode = callback.data.split(":", 1)[1] if callback.data.startswith("buy_mode:") else None
    if token_mode not in TOKEN_MODES:
        await callback.answer("Сначала выберите режим токена.", show_alert=True)
        return
    item = await create_buyer_request(callback.from_user.id, room, token_mode)
    if not item:
        await callback.answer("В этой комнате пока нет доступных заявок.", show_alert=True)
        return
    buyer = await get_user(callback.from_user.id)
    buyer_name = escape((buyer or {}).get("full_name") or "Пользователь")
    buyer_username = (buyer or {}).get("username")
    if buyer_username:
        buyer_name += f" (@{escape(buyer_username)})"
    request_text = (
        f"<b>Новая заявка на токены</b>\n\n"
        f"Пользователь: <b>{buyer_name}</b>\n"
        f"Раздел: <b>{ROOM_NAMES.get(room, room)}</b>\n"
        f"Вариант: <b>{TOKEN_MODES.get(token_mode, 'не указан')}</b>\n"
        f"Позиция: <b>{escape(queue_item_label(item))}</b>\n\n"
        "Выберите действие: принять или отклонить."
    )
    try:
        await bot.send_message(item["seller_id"], request_text, parse_mode="HTML",
                               reply_markup=kb_seller_request(item["id"]))
    except Exception:
        await reset_requested_item(
            item["id"],
            cancelled=str(item.get("phone") or "").startswith(("qr_request:", "token_request:"))
        )
        await callback.answer("Не удалось уведомить продавца.", show_alert=True)
        return
    await callback.message.edit_text(
        f"Заявка на <b>{TOKEN_MODES.get(token_mode, 'токены')}</b> отправлена.\n"
        "Ожидайте ответа продавца.", parse_mode="HTML", reply_markup=kb_token_modes("buy_mode"))
    await callback.answer("Заявка отправлена")

async def reset_requested_item(queue_id, cancelled=False):
    async with aiosqlite.connect(DB_PATH) as db:
        if cancelled:
            await db.execute("UPDATE queue SET status='cancelled' WHERE id=? AND status='requested'", (queue_id,))
        else:
            await db.execute(
                "UPDATE queue SET status='waiting', buyer_id=NULL WHERE id=? AND status='requested'",
                (queue_id,)
            )
        await db.commit()

async def deliver_accepted_item(item):
    """Deliver a seller-approved queue item to its buyer."""
    queue_id = item["id"]
    buyer_id = item["buyer_id"]
    room = item.get("room", "sms")
    if room in {"sms", "token"} and item.get("source_file_id"):
        label = "SMS-файл" if room == "sms" else "Файл токена"
        await send_queue_media(
            item, buyer_id,
            caption=(f"{label} получен. Вариант: {TOKEN_MODES.get(item.get('token_mode'), 'не указан')}. "
                     "После проверки нажмите кнопку ниже.") if room == "token" else f"{label} получен. После проверки нажмите кнопку ниже.",
            reply_markup=kb_token_settle(queue_id) if room == "token" else kb_delivery_received(queue_id)
        )
        return
    if room == "qr":
        pending_qr_requests.setdefault(buyer_id, []).append(queue_id)
        await bot.send_message(
            buyer_id,
            "Заявка принята. Отправьте QR-код фотографией, файлом или текстом — "
            "он будет передан продавцу.",
            reply_markup=kb_room(room, queue_id))
        return
    if room == "token":
        sent = await bot.send_message(
            item["seller_id"],
            f"Заявка принята ({TOKEN_MODES.get(item.get('token_mode'), 'тип не указан')}). "
            "Ответьте на это сообщение текстом токена.\n"
            "После передачи покупатель укажет фактическое количество.")
        pending_code_requests[queue_id] = sent.message_id
        return
    await bot.send_message(
        buyer_id,
        f"Ваша заявка принята. Вы выбрали: <b>{TOKEN_MODES.get(item.get('token_mode'), 'токены')}</b>.\n"
        f"Номер: <b>{escape(str(item['phone']))}</b>\n\n"
        "Нажмите кнопку, чтобы запросить код.",
        parse_mode="HTML", reply_markup=kb_get_code(queue_id))

@router.callback_query(F.data.startswith("token_offer_accept:"))
async def cb_token_offer_accept(callback: CallbackQuery):
    try:
        queue_id = int(callback.data.split(":", 1)[1])
    except (TypeError, ValueError):
        await callback.answer("Некорректная заявка.", show_alert=True)
        return
    item = await get_queue_item_by_id(queue_id)
    if not item or item.get("status") != "waiting" or item.get("room") != "token":
        await callback.answer("Заявка уже принята другим покупателем или недоступна.", show_alert=True)
        return
    if not (is_admin(callback.from_user.id) or await is_buyer(callback.from_user.id)):
        await callback.answer("У вас нет доступа покупателя.", show_alert=True)
        return
    item = await claim_token_offer(queue_id, callback.from_user.id, item.get("token_mode"))
    if not item:
        await callback.answer("Заявка уже принята другим покупателем.", show_alert=True)
        return
    try:
        await deliver_accepted_item(item)
    except Exception as exc:
        logging.error("[request_accept] %s", exc)
        await reset_requested_item(queue_id)
        await callback.answer("Не удалось передать заявку покупателю.", show_alert=True)
        return
    try:
        await send_user_notice(
            item["seller_id"],
            f"Покупатель принял заявку ({TOKEN_MODES.get(item.get('token_mode'), 'токены')}). Файл передан покупателю.",
            parse_mode="HTML")
    except Exception:
        pass
    await callback.message.edit_text(
        f"Заявка принята. Выбрано: <b>{TOKEN_MODES.get(item.get('token_mode'), 'токены')}</b>. "
        "Файл токенов отправлен ниже.", parse_mode="HTML", reply_markup=None)
    await callback.answer("Заявка принята")

@router.callback_query(F.data.startswith("token_offer_reject:"))
async def cb_token_offer_reject(callback: CallbackQuery):
    try:
        queue_id = int(callback.data.split(":", 1)[1])
    except (TypeError, ValueError):
        await callback.answer("Некорректная заявка.", show_alert=True)
        return
    item = await get_queue_item_by_id(queue_id)
    if not item or item.get("status") != "waiting" or item.get("room") != "token":
        await callback.answer("Заявка уже обработана.", show_alert=True)
        return
    if not (is_admin(callback.from_user.id) or await is_buyer(callback.from_user.id)):
        await callback.answer("У вас нет доступа покупателя.", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE queue SET status='rejected' WHERE id=? AND status='waiting'", (queue_id,))
        await db.commit()
    await callback.message.edit_text(
        f"Заявка на <b>{TOKEN_MODES.get(item.get('token_mode'), 'токены')}</b> отклонена.",
        parse_mode="HTML")
    try:
        await send_user_notice(
            item["seller_id"],
            f"Покупатель отклонил заявку ({TOKEN_MODES.get(item.get('token_mode'), 'токены')}).",
            parse_mode="HTML")
    except Exception:
        pass
    await callback.answer("Заявка отклонена")

@router.callback_query(F.data.startswith("token_settle:"))
async def cb_token_settle(callback: CallbackQuery, state: FSMContext):
    try:
        queue_id = int(callback.data.split(":", 1)[1])
    except (TypeError, ValueError):
        await callback.answer("Некорректная заявка.", show_alert=True)
        return
    item = await get_queue_item_by_id(queue_id)
    if not item or item.get("buyer_id") != callback.from_user.id or item.get("room") != "token":
        await callback.answer("Заявка не найдена.", show_alert=True)
        return
    if item.get("status") != "in_progress":
        await callback.answer("Эта заявка уже завершена.", show_alert=True)
        return
    await state.set_state(TokenStates.enter_count)
    await state.update_data(token_queue_id=queue_id)
    await callback.message.answer("Укажите, сколько токенов прошло проверку (целое число).")
    await callback.answer()

@router.message(TokenStates.enter_count)
async def process_token_settle(message: Message, state: FSMContext):
    data = await state.get_data()
    queue_id = data.get("token_queue_id")
    try:
        count = int((message.text or "").strip())
    except (TypeError, ValueError):
        await message.answer("Введите целое число токенов, например: 10")
        return
    if count <= 0:
        await message.answer("Количество должно быть больше нуля.")
        return
    item = await get_queue_item_by_id(queue_id) if queue_id else None
    if not item or item.get("buyer_id") != message.from_user.id or item.get("room") != "token" or item.get("status") != "in_progress":
        await state.clear()
        await message.answer("Заявка уже завершена или недоступна.")
        return
    price = await get_room_price("token", item.get("token_mode"))
    amount = round(price * count, 2)
    tx_id = await create_transaction(item["seller_id"], item["buyer_id"], item["phone"], amount, 0, count)
    await pay_transaction(tx_id)
    await complete_queue_item(queue_id)
    await state.clear()
    try:
        await send_user_notice(
            item["buyer_id"],
            f"Вы выбрали: <b>{TOKEN_MODES.get(item.get('token_mode'), 'токены')}</b>.\n"
            f"Засчитано токенов: <b>{count}</b>.\nОплата по тарифу ${price:.2f}: <b>${amount:.2f}</b>.",
            parse_mode="HTML")
    except Exception:
        pass
    try:
        await send_user_notice(
            item["seller_id"],
            f"Покупатель засчитал <b>{count}</b> токенов.\n"
            f"Вам начислено: <b>${amount:.2f}</b> по тарифу ${price:.2f} за токен.",
            parse_mode="HTML")
    except Exception:
        pass
    await message.answer(f"Начислено <b>${amount:.2f}</b> за {count} токенов.", parse_mode="HTML")

@router.message(lambda message: message.from_user and message.from_user.id in pending_qr_requests)
@router.message(BuyerStates.waiting_qr)
async def process_buyer_qr(message: Message, state: FSMContext):
    data = await state.get_data()
    pending = pending_qr_requests.get(message.from_user.id, [])
    queue_id = data.get("qr_queue_id") or (pending[0] if pending else None)
    item = await get_queue_item_by_id(queue_id) if queue_id else None
    if not item or item.get("buyer_id") != message.from_user.id or item.get("room") != "qr":
        pending_qr_requests.pop(message.from_user.id, None)
        await state.clear()
        await message.answer("QR-заявка больше недоступна.", reply_markup=kb_main(True))
        return
    if not (message.photo or message.document or message.text or message.caption):
        await message.answer("Отправьте QR-код фотографией, файлом или текстом.")
        return
    try:
        if message.photo or message.document:
            media_type, file_id = extract_media(message)
            await send_media_with_caption(
                item["seller_id"], media_type, file_id,
                "QR от покупателя для заявки <b>QR-запрос</b>.\n" +
                escape((message.caption or "").strip()) +
                "\n\nQR-код получен. Выполните вход и сообщите покупателю результат.",
            )
        else:
            await bot.send_message(
                item["seller_id"],
                "QR от покупателя для заявки <b>QR-запрос</b>:\n\n"
                f"<blockquote>{escape((message.text or message.caption or '').strip())}</blockquote>\n\n"
                "QR-код получен. Выполните вход и сообщите покупателю результат.",
                parse_mode="HTML")
        await message.answer(
            "QR-код отправлен рабочему. После успешного входа нажмите кнопку ниже.",
            reply_markup=kb_delivery_received(queue_id))
        if pending:
            pending.pop(0)
        if not pending:
            pending_qr_requests.pop(message.from_user.id, None)
        await state.clear()
    except Exception as exc:
        logging.error("[buyer_qr] %s", exc)
        await message.answer("Не удалось передать QR-код. Попробуйте отправить ещё раз.")

@router.callback_query(F.data == "rooms_menu")
async def cb_rooms_menu(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    if await is_buyer(callback.from_user.id):
        await callback.message.edit_text(
            "Новые заявки на токены приходят автоматически.", reply_markup=kb_back())
    else:
        await callback.message.edit_text("Выберите режим токена:", reply_markup=kb_token_modes("sell_mode"))
    await callback.answer()

@router.callback_query(F.data == "room_exit")
async def cb_room_exit(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await leave_room(callback.from_user.id)
    await show_main_menu(callback, callback.from_user.id)

@router.callback_query(F.data.startswith("room_refresh:"))
async def cb_room_refresh(callback: CallbackQuery):
    _, room, queue_id_raw = callback.data.split(":", 2)
    queue_id = int(queue_id_raw)
    item = await get_queue_item_by_id(queue_id) if queue_id else None
    if item and item.get("buyer_id") != callback.from_user.id:
        await callback.answer("Это не ваша заявка.", show_alert=True)
        return
    await callback.message.edit_text(
        await build_room_text(room),
        parse_mode="HTML",
        reply_markup=kb_room(room, queue_id if item and item.get("status") == "in_progress" else None))
    await callback.answer("Комната обновлена")

@router.callback_query(F.data.startswith("buy_room:"))
async def cb_buy_room(callback: CallbackQuery, state: FSMContext):
    room = callback.data.split(":", 1)[1]
    if room not in ROOM_NAMES:
        await callback.answer("Неизвестная комната.", show_alert=True)
        return
    await callback.message.edit_text("Выберите тип токена для заявки:", reply_markup=kb_token_modes("buy_mode"))
    await callback.answer()

@router.callback_query(F.data.startswith("buy_mode:"))
async def cb_buy_mode(callback: CallbackQuery):
    await callback.answer("Ожидайте уведомления о новой заявке продавца.", show_alert=True)


@router.callback_query(F.data.startswith("get_code:"))
async def cb_get_code(callback: CallbackQuery):
    queue_id = int(callback.data.split(":")[1])
    item     = await get_queue_item_by_id(queue_id)
    if not item:
        await callback.answer("Номер не найден.", show_alert=True)
        return
    if item["buyer_id"] != callback.from_user.id:
        await callback.answer("Это не ваш номер.", show_alert=True)
        return
    if item.get("room") == "qr":
        await callback.answer("QR отправляет покупатель отдельным сообщением.", show_alert=True)
        return
    if item.get("room") == "token" and queue_id not in pending_code_requests:
        await callback.answer("Запрос токена уже отправлен рабочему.", show_alert=True)
        return
    if queue_id in pending_code_requests:
        await callback.answer("Запрос уже отправлен. Ожидайте ответ.", show_alert=True)
        return
    if item.get("seller_queue_msg_id"):
        try:
            await bot.delete_message(item["seller_id"], item["seller_queue_msg_id"])
        except Exception:
            pass
    try:
        room = item.get("room", "sms")
        if room == "qr":
            instruction = "QR-кодом (фото или изображением)"
        elif room == "token":
            instruction = "текстом токена"
        else:
            instruction = "кодом из СМС"
        sent = await bot.send_message(
            item["seller_id"],
            f"Запрос покупателя!\n\nЗаявка: <b>{item['phone']}</b>\n\n<b>Ответьте на это сообщение</b> {instruction}.",
            parse_mode="HTML")
        pending_code_requests[queue_id] = sent.message_id
        await callback.answer("Запрос отправлен продавцу!")
    except Exception as e:
        await callback.answer(f"Не удалось уведомить продавца: {e}", show_alert=True)

@router.message(F.reply_to_message)
async def handle_code_reply(message: Message):
    reply_id        = message.reply_to_message.message_id
    target_queue_id = next((q for q, m in pending_code_requests.items() if m == reply_id), None)
    if target_queue_id is None:
        return
    item = await get_queue_item_by_id(target_queue_id)
    if not item or item["seller_id"] != message.from_user.id:
        return
    code = (message.text or message.caption or "").strip()
    media_type, file_id = extract_media(message)
    if not code and not media_type:
        await message.answer("Ответ должен содержать текст, токен или QR-фото.")
        return
    del pending_code_requests[target_queue_id]
    try:
        item_label = queue_item_label(item)
        if media_type:
            await send_media_with_caption(
                item["buyer_id"], media_type, file_id,
                f"Данные получены!\n\nТип: <b>{TOKEN_MODES.get(item.get('token_mode'), 'токены')}</b>\n"
                f"Заявка: <b>{escape(str(item_label))}</b>\n" +
                escape((message.caption or "").strip()) +
                "\n\nПосле успешного входа нажмите кнопку ниже.",
                reply_markup=kb_token_settle(target_queue_id) if item.get("room") == "token" else kb_delivery_received(target_queue_id)
            )
        else:
            await bot.send_message(
                item["buyer_id"],
                f"Данные получены!\n\nТип: <b>{TOKEN_MODES.get(item.get('token_mode'), 'токены')}</b>\n"
                f"Заявка: <b>{escape(str(item_label))}</b>\n\n<blockquote>{escape(code)}</blockquote>\n\n"
                "После проверки нажмите кнопку ниже.",
                parse_mode="HTML", reply_markup=kb_token_settle(target_queue_id) if item.get("room") == "token" else kb_delivery_received(target_queue_id))
        await message.answer("Код отправлен покупателю.")
    except Exception as e:
        await message.answer(f"Ошибка: {e}")


@router.callback_query(F.data.startswith("cancel_number:"))
async def cb_cancel_number(callback: CallbackQuery, state: FSMContext):
    queue_id = int(callback.data.split(":")[1])
    item     = await get_queue_item_by_id(queue_id)
    if not item:
        await callback.answer("Номер не найден.", show_alert=True)
        return
    if item["buyer_id"] != callback.from_user.id:
        await callback.answer("Это не ваш номер.", show_alert=True)
        return
    if item["status"] != "in_progress":
        await callback.answer("Этот номер уже нельзя отменить.", show_alert=True)
        return
    if item.get("room") == "qr":
        current = await state.get_data()
        if current.get("qr_queue_id") == queue_id:
            await state.clear()
    await cancel_queue_item(queue_id)
    item_label = queue_item_label(item)
    try:
        await bot.send_message(
            item["seller_id"],
            f"Заявка <b>{escape(str(item_label))}</b> была отменена из-за неработоспособности.",
            parse_mode="HTML")
    except Exception:
        pass
    await callback.message.edit_text(
        f"Заявка <b>{escape(str(item_label))}</b> отменена.",
        parse_mode="HTML", reply_markup=kb_main(True))
    await callback.answer("Номер отменён.")


@router.callback_query(F.data.startswith("login_done:"))
async def cb_login_done(callback: CallbackQuery):
    queue_id = int(callback.data.split(":")[1])
    item     = await get_queue_item_by_id(queue_id)
    if not item:
        await callback.answer("Сессия не найдена.", show_alert=True)
        return
    if item["buyer_id"] != callback.from_user.id:
        await callback.answer("Это не ваша сессия.", show_alert=True)
        return
    if item.get("status") != "in_progress":
        await callback.answer("Эта заявка уже завершена или отменена.", show_alert=True)
        return
    if item.get("room") == "token":
        await callback.answer("Количество токенов указывает продавец после проверки.", show_alert=True)
        return
    # Покупатель не оплачивает номер: продажа фиксируется и начисляется продавцу автоматически.
    try:
        seller_price = await get_room_price(item.get("room", "sms"), item.get("token_mode"))
        tx_id = await create_transaction(item["seller_id"], callback.from_user.id, item["phone"], seller_price, 0)
        await pay_transaction(tx_id)
    except Exception as exc:
        logging.error("[free_purchase] %s", exc)
    await complete_queue_item(queue_id)
    try:
        item_label = queue_item_label(item)
        await bot.send_message(
            item["seller_id"],
            f"Покупатель подтвердил вход по заявке <b>{escape(str(item_label))}</b>.",
            parse_mode="HTML")
    except Exception:
        pass
    room_label = ROOM_NAMES.get(item.get("room", "sms"), "SMS")
    await callback.message.edit_text(
        f"Вход через комнату <b>{room_label}</b> подтверждён.",
        parse_mode="HTML", reply_markup=kb_main(True))
    await callback.answer("Готово")

async def main():
    await init_db()
    await load_token_mode_names()
    dp = Dispatcher(storage=MemoryStorage())
    dp.message.middleware(BotEnabledMiddleware())
    dp.callback_query.middleware(BotEnabledMiddleware())
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=True)
    asyncio.create_task(midnight_queue_reset_task())
    asyncio.create_task(presence_ping_task())
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
