from collections import OrderedDict
import hashlib
import html
import os
import platform
import time

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
RENDER_EXTERNAL_URL = os.environ.get("RENDER_EXTERNAL_URL", "").strip()
APP_URL = os.environ.get("APP_URL", "").strip()
PORT = int(os.environ.get("PORT", 3000))
USE_POLLING = os.environ.get("USE_POLLING", "false").lower() == "true"
VERIFY_CHANNEL = os.environ.get("VERIFY_CHANNEL", "@SRmodxPremium")
BOT_NAME = "NexusMeta X"
MAX_MEDIA_ITEMS = int(os.environ.get("MAX_MEDIA_ITEMS", 2000))
MAX_UPLOAD_MB = 30
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024

WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "").strip() or (
    hashlib.sha256(f"nexusmeta:{BOT_TOKEN}".encode("utf-8")).hexdigest()[:48]
    if BOT_TOKEN
    else ""
)

bot_state = {
    "username": os.environ.get("BOT_USERNAME", "").strip(),
}


class LRUMediaStore(OrderedDict):
    def __init__(self, maxsize: int = MAX_MEDIA_ITEMS):
        super().__init__()
        self.maxsize = maxsize

    def get(self, key, default=None):
        if key in self:
            self.move_to_end(key)
            return super().get(key)
        return default

    def __setitem__(self, key, value):
        if key in self:
            self.move_to_end(key)
        super().__setitem__(key, value)
        while len(self) > self.maxsize:
            self.popitem(last=False)


media_store = LRUMediaStore(MAX_MEDIA_ITEMS)
active_users = set()
bot_stats = {
    "start_time": time.time(),
    "requests": 0,
    "tiktok_downloads": 0,
    "media_generated": 0,
}


def redact_secret(text: str) -> str:
    if not text:
        return ""
    out = str(text)
    if BOT_TOKEN:
        out = out.replace(BOT_TOKEN, "[REDACTED]")
    if WEBHOOK_SECRET:
        out = out.replace(WEBHOOK_SECRET, "[REDACTED]")
    return out


BOT_COMMANDS = [
    {"command": "start", "description": "🚀 Start the bot"},
    {"command": "user", "description": "👤 Get user info"},
    {"command": "chat", "description": "💬 Get group or channel info"},
    {"command": "my", "description": "👤 View your own info"},
    {"command": "info", "description": "🔎 Inspect replied message"},
    {"command": "tiktok", "description": "📥 Download TikTok video"},
    {"command": "id", "description": "🪪 Get ID - by username"},
    {"command": "srmeta", "description": "▶️ Trigger media lookup"},
    {"command": "stat", "description": "📊 Check latency & status"},
    {"command": "ping", "description": "⚡ Check live API ping"},
    {"command": "help", "description": "💡 Show this help menu"},
    {"command": "sup", "description": "🛠️ Contact support & developer"},
]


STRINGS = {
    "welcome": lambda name: (
        f"<blockquote>👋 <b>Hello, {html.escape(name or 'User')}!</b></blockquote>\n"
        f"<blockquote>Welcome to <b>{BOT_NAME}!</b> Explore user, group &amp; media intelligence, generate secure links, and download TikTok videos &amp; slideshows seamlessly. 🚀</blockquote>"
    ),
    "help": (
        f"<blockquote>👑 <b>{BOT_NAME} - Command &amp; Feature Hub</b></blockquote>\n"
        f"<blockquote expandable>📋 <b>User Commands:</b>\n"
        f" · /start - Start the bot\n"
        f" · /user - Get user info via selector\n"
        f" · /chat - Get group or channel info via selector\n"
        f" · /my - View your own profile details\n"
        f" · /info - Inspect replied message &amp; sender\n"
        f" · /sup - Contact support &amp; developer\n"
        f" · /srmeta - Trigger media lookup via shared link\n"
        f" · /tiktok - Download TikTok video or slideshow\n"
        f" · /ping - Check real-time API latency\n"
        f" · /help - Show this help menu\n"
        f" · /id @username - Get ID &amp; info by username\n"
        f" · /stat - Check live bot statistics &amp; status</blockquote>\n"
        f"<blockquote expandable>✨ <b>Special Features:</b>\n"
        f" · 📩 Forward Msg → Full origin, channel &amp; media ID\n"
        f" · 📷 Photo/Video → Browser Direct Link &amp; Share Deep Link\n"
        f" · 🎥 TikTok → HD video (Under 30MB), audio &amp; photo slideshow\n"
        f" · 🎭 Sticker/Emoji → Unique &amp; Custom Emoji IDs\n"
        f" · 📄 Document/Audio/Voice → File ID, MIME &amp; metadata\n"
        f" · 📋 Quick Copy → One-tap Copy ID &amp; Link buttons</blockquote>\n"
        f"<blockquote expandable>🔍 <b>Auto-Detect Engine:</b>\n"
        f" · Just type @username or t.me/link in chat\n"
        f" · Bot automatically detects &amp; fetches info\n"
        f" · Works for users, bots, channels &amp; groups!</blockquote>\n"
        f"<blockquote expandable>💡 <b>Pro Tips:</b>\n"
        f" · Reply /id or /info to any message for full details\n"
        f" · Forward from channels to extract channel &amp; post ID\n"
        f" · Type @username anywhere — no command needed!</blockquote>\n"
        f"<blockquote>📞 Support: @SRModxPremium\n"
        f"🛠️ Powered by Python 3 • @sr_premiumApp</blockquote>"
    ),
    "stat": lambda media_count, lat, uptime_str, reqs, tt_count, users_count: (
        f"<blockquote>📊 <b>{BOT_NAME} - Live Telemetry</b></blockquote>\n"
        f"<blockquote>⚡ API Latency: <code>{lat} ms</code>\n"
        f"🤖 Status: <b>Online &amp; Active</b>\n"
        f"🕒 Uptime: <code>{uptime_str}</code>\n"
        f"👥 Active Users: <code>{users_count}</code>\n"
        f"📨 Total Requests: <code>{reqs}</code>\n"
        f"🎵 TikTok Downloads: <code>{tt_count}</code>\n"
        f"📂 Stored Media: <code>{media_count} items</code>\n"
        f"🐍 Engine: <code>Python {platform.python_version()}</code></blockquote>"
    ),
    "id_err": (
        f"<blockquote>ℹ️ <b>Use This Command</b></blockquote>\n"
        f"<blockquote>Please use the command like this:\n"
        f" · /id @username\n"
        f" · Or reply to any message with /id</blockquote>"
    ),
    "guide": (
        f"<blockquote>ℹ️ <b>How to use {BOT_NAME}:</b></blockquote>\n"
        f"<blockquote>📎 Send any file to get its file_id &amp; direct link\n"
        f"📩 Forward messages to inspect origin ID\n"
        f"🎵 Send TikTok links for instant HD download\n"
        f"🔍 Type @username or t.me link for auto-lookup</blockquote>"
    ),
}

USER_INFO_KEYBOARD = {
    "keyboard": [
        [
            {
                "text": "👤 Select User",
                "style": "primary",
                "request_users": {
                    "request_id": 101,
                    "user_is_bot": False,
                    "request_name": True,
                    "request_username": True,
                    "request_photo": True,
                },
            }
        ]
    ],
    "resize_keyboard": True,
    "one_time_keyboard": True,
}

CHAT_INFO_KEYBOARD = {
    "keyboard": [
        [
            {
                "text": "👥 Select Group",
                "style": "primary",
                "request_chat": {
                    "request_id": 201,
                    "chat_is_channel": False,
                    "request_title": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
            {
                "text": "📢 Select Channel",
                "style": "success",
                "request_chat": {
                    "request_id": 202,
                    "chat_is_channel": True,
                    "request_title": True,
                    "request_username": True,
                    "request_photo": True,
                },
            },
        ]
    ],
    "resize_keyboard": True,
    "one_time_keyboard": True,
}

HIDE_KEYBOARD = {"remove_keyboard": True}

CLOSE_BUTTON = {"text": "🗑️ Close", "callback_data": "close_msg", "style": "danger"}
