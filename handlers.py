import html
import logging
import math
import re
import secrets
import time

import config
from downloader import handle_tiktok_download
from telegram_api import (
    answer_callback_query,
    check_user_verification,
    copy_button,
    delete_message,
    edit_message_text,
    format_size,
    format_uptime,
    handle_media_payload,
    reply_params,
    send_chat_action,
    send_message,
    send_verification_message,
    tg_api,
)

logger = logging.getLogger("nexusmeta")

username_cache = {}
user_id_cache = {}


def cache_user(user_obj: dict):
    if not user_obj:
        return
    uid = user_obj.get("id") or user_obj.get("user_id")
    if uid:
        existing = user_id_cache.get(uid, {})
        merged = {**existing, **{k: v for k, v in user_obj.items() if v is not None}}
        if len(user_id_cache) >= 5000 and uid not in user_id_cache:
            user_id_cache.pop(next(iter(user_id_cache)))
        user_id_cache[uid] = merged
    uname = user_obj.get("username")
    if uname:
        key = f"@{uname.lower()}"
        if len(username_cache) >= 5000 and key not in username_cache:
            username_cache.pop(next(iter(username_cache)))
        username_cache[key] = user_id_cache.get(uid, user_obj) if uid else user_obj


def extract_utf16_entity(text: str, offset: int, length: int) -> str:
    encoded = text.encode("utf-16-le")
    return encoded[offset * 2 : (offset + length) * 2].decode("utf-16-le", errors="ignore")


def extract_forward_block(msg: dict) -> str:
    if not any(k in msg for k in ("forward_origin", "forward_from", "forward_from_chat", "forward_sender_name")):
        return ""

    f_id = "N/A"
    f_name = "Protected Source"
    f_type = "Forwarded"
    f_extra = ""

    origin = msg.get("forward_origin")
    if origin:
        otype = origin.get("type")
        if otype == "user":
            u = origin.get("sender_user", {})
            cache_user(u)
            f_id = u.get("id", "N/A")
            f_name = u.get("first_name", "User")
            f_type = "User"
            if u.get("username"):
                f_extra = f"\n🏷️ User: @{html.escape(u['username'])}"
        elif otype == "hidden_user":
            f_id = "Hidden (Privacy)"
            f_name = origin.get("sender_user_name", "Hidden User")
            f_type = "Hidden User"
        elif otype == "chat":
            c = origin.get("sender_chat", {})
            cache_user(c)
            f_id = c.get("id", "N/A")
            f_name = c.get("title", "Group")
            f_type = "Group/Chat"
            if c.get("username"):
                f_extra = f"\n🏷️ Link: @{html.escape(c['username'])}"
        elif otype == "channel":
            c = origin.get("chat", {})
            cache_user(c)
            f_id = c.get("id", "N/A")
            f_name = c.get("title", "Channel")
            f_type = "Channel"
            if c.get("username"):
                f_extra = f"\n🏷️ Channel: @{html.escape(c['username'])}"
            if origin.get("message_id"):
                f_extra += f"\n🧾 Post ID: <code>{origin['message_id']}</code>"
    elif msg.get("forward_from"):
        u = msg["forward_from"]
        cache_user(u)
        f_id = u.get("id", "N/A")
        f_name = u.get("first_name", "User")
        f_type = "User"
        if u.get("username"):
            f_extra = f"\n🏷️ User: @{html.escape(u['username'])}"
    elif msg.get("forward_from_chat"):
        c = msg["forward_from_chat"]
        cache_user(c)
        f_id = c.get("id", "N/A")
        f_name = c.get("title", "Channel/Group")
        f_type = c.get("type", "Chat").title()
        if c.get("username"):
            f_extra = f"\n🏷️ Handle: @{html.escape(c['username'])}"
    elif msg.get("forward_sender_name"):
        f_id = "Hidden"
        f_name = msg["forward_sender_name"]
        f_type = "Hidden User"

    return (
        f"<blockquote>📩 <b>Forwarded Message</b></blockquote>\n"
        f"<blockquote>🆔 Source ID: <code>{html.escape(str(f_id))}</code>\n"
        f"👤 Name: <code>{html.escape(str(f_name))}</code>\n"
        f"📌 Origin Type: <code>{html.escape(f_type)}</code>{f_extra}</blockquote>\n"
    )


async def resolve_premium_status(user_id: int, chat_id: int, chat_info: dict):
    cached = user_id_cache.get(user_id, {})
    if "is_premium" in cached:
        return cached["is_premium"]

    for target_chat in dict.fromkeys((config.VERIFY_CHANNEL, chat_id)):
        mem_res = await tg_api("getChatMember", {"chat_id": target_chat, "user_id": user_id})
        if mem_res and mem_res.get("ok"):
            mem_user = mem_res.get("result", {}).get("user")
            if mem_user:
                cache_user(mem_user)
                if "is_premium" in mem_user:
                    return bool(mem_user["is_premium"])
                return False

    if chat_info and chat_info.get("emoji_status_custom_emoji_id"):
        return True
    return None


async def process_update(update: dict, host_url: str):
    try:
        if "callback_query" in update:
            cq = update["callback_query"]
            cq_msg = cq.get("message", {})
            chat_id = cq_msg.get("chat", {}).get("id")
            user = cq.get("from", {})
            cache_user(user)
            user_id = user.get("id")
            data = cq.get("data")

            if user_id:
                config.active_users.add(user_id)

            if data == "close_msg" and chat_id:
                await answer_callback_query(cq["id"], "", show_alert=False)
                await delete_message(chat_id, cq_msg.get("message_id"))
                return

            if data == "check_subscription" and chat_id and user_id:
                is_member = await check_user_verification(user_id)
                if is_member:
                    await answer_callback_query(cq["id"], "✅ Verified successfully!", show_alert=False)
                    orig_reply_id = cq_msg.get("reply_to_message", {}).get("message_id")
                    await delete_message(chat_id, cq_msg.get("message_id"))
                    await send_message(
                        chat_id,
                        config.STRINGS["welcome"](user.get("first_name", "User")),
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                        reply_to_message_id=orig_reply_id,
                    )
                else:
                    await answer_callback_query(cq["id"], "❌ You have not joined the channel yet!", show_alert=True)
            return

        msg = update.get("message")
        if not msg:
            return

        chat_id = msg["chat"]["id"]
        msg_id = msg["message_id"]
        sender = msg.get("from", {})
        cache_user(sender)
        if msg.get("reply_to_message"):
            cache_user(msg["reply_to_message"].get("from", {}))

        user_id = sender.get("id")
        if user_id:
            config.active_users.add(user_id)
        config.bot_stats["requests"] += 1

        text = msg.get("text") or msg.get("caption") or ""
        entities = (msg.get("entities") or []) + (msg.get("caption_entities") or [])
        cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""

        if cmd == "/start":
            parts = text.split()
            if len(parts) > 1 and parts[1].startswith("srmeta_"):
                payload = parts[1]
                media_item = config.media_store.get(payload)
                if media_item:
                    await handle_media_payload(chat_id, media_item, reply_to_message_id=msg_id)
                else:
                    await send_message(
                        chat_id,
                        "<blockquote>❌ <b>Link Expired or Not Found</b></blockquote>\n<blockquote>This media link has expired or is invalid.</blockquote>",
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                        reply_to_message_id=msg_id,
                    )
                return

            is_member = await check_user_verification(user_id)
            if is_member:
                await send_message(
                    chat_id,
                    config.STRINGS["welcome"](sender.get("first_name", "User")),
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
            else:
                await send_verification_message(chat_id, reply_to_message_id=msg_id)
            return

        is_verified = await check_user_verification(user_id)
        if not is_verified:
            await send_verification_message(chat_id, reply_to_message_id=msg_id)
            return

        if cmd == "/user":
            await send_message(
                chat_id,
                (
                    f"<blockquote>👤 <b>User Info Guide</b></blockquote>\n"
                    f"<blockquote>Tap the button below to select any user and view their details. It will hide automatically after one use. 🚀</blockquote>"
                ),
                parse_mode="HTML",
                reply_markup=config.USER_INFO_KEYBOARD,
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/chat":
            await send_message(
                chat_id,
                (
                    f"<blockquote>💬 <b>Group &amp; Channel Selector</b></blockquote>\n"
                    f"<blockquote>Select any group or channel using the buttons below to view its ID &amp; info. It will hide automatically after one use. 🚀</blockquote>"
                ),
                parse_mode="HTML",
                reply_markup=config.CHAT_INFO_KEYBOARD,
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/my":
            full_name = f"{sender.get('first_name', '')} {sender.get('last_name', '')}".strip()
            uname = f"@{html.escape(sender['username'])}" if sender.get("username") else "N/A"
            lang = html.escape(sender.get("language_code") or "N/A")
            buttons = []
            c_btn = copy_button("📋 Copy My ID", str(sender.get("id", "")))
            if c_btn:
                buttons.append([c_btn])
            buttons.append([config.CLOSE_BUTTON])
            await send_message(
                chat_id,
                (
                    f"<blockquote>🆔 <b>Your Information</b></blockquote>\n"
                    f"<blockquote>🆔 ID: <code>{sender.get('id')}</code>\n"
                    f"👤 Name: <code>{html.escape(full_name)}</code>\n"
                    f"🏷️ User: {uname}\n"
                    f"🌐 Lang: <code>{lang}</code>\n"
                    f"⭐ Prem: {'✅' if sender.get('is_premium') else '❌'}</blockquote>"
                ),
                parse_mode="HTML",
                reply_markup={"inline_keyboard": buttons},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/info":
            target_msg = msg.get("reply_to_message") or msg
            t_from = target_msg.get("from", {})
            t_name = f"{t_from.get('first_name', '')} {t_from.get('last_name', '')}".strip() or "Unknown"
            t_user = f"@{html.escape(t_from['username'])}" if t_from.get("username") else "N/A"
            fwd_block = extract_forward_block(target_msg)
            info_text = (
                f"<blockquote>🔎 <b>Message Inspector</b></blockquote>\n"
                f"<blockquote>🆔 Msg ID: <code>{target_msg.get('message_id')}</code>\n"
                f"👤 Sender ID: <code>{t_from.get('id', 'N/A')}</code>\n"
                f"📛 Name: <code>{html.escape(t_name)}</code>\n"
                f"🏷️ User: {t_user}\n"
                f"🤖 Bot: {'✅' if t_from.get('is_bot') else '❌'}\n"
                f"⭐ Prem: {'✅' if t_from.get('is_premium') else '❌'}</blockquote>"
            )
            if fwd_block:
                info_text = fwd_block + info_text
            buttons = []
            c_btn = copy_button("📋 Copy Sender ID", str(t_from.get("id", "")))
            if c_btn:
                buttons.append([c_btn])
            buttons.append([config.CLOSE_BUTTON])
            await send_message(
                chat_id,
                info_text,
                parse_mode="HTML",
                reply_markup={"inline_keyboard": buttons},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/sup":
            await send_message(
                chat_id,
                (
                    f"<blockquote>🛡️ <b>Need help or found a bug?</b></blockquote>\n"
                    f"<blockquote> · If you encounter any issues, have questions, or want to suggest a new feature, feel free to reach out!\n"
                    f" · Contact my developer: <b>@srshihab69</b></blockquote>"
                ),
                parse_mode="HTML",
                reply_markup={
                    "inline_keyboard": [
                        [{"text": "👨‍💻 Developer", "url": "https://t.me/srshihab69", "style": "primary"}],
                        [{"text": "📢 Backup Channel", "url": "https://t.me/sr_premiumApp", "style": "success"}],
                        [config.CLOSE_BUTTON],
                    ]
                },
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/srmeta":
            parts = text.split()
            payload = parts[1] if len(parts) > 1 else ""
            media_item = config.media_store.get(payload) if payload else None
            if media_item:
                await handle_media_payload(chat_id, media_item, reply_to_message_id=msg_id)
                return
            await send_message(
                chat_id,
                (
                    f"<blockquote>🔗 <b>Supported Links</b></blockquote>\n"
                    f"<blockquote>├─ 🤖 This bot supports only links generated by the bot itself:\n"
                    f"├─ 🔗 Direct Media Links\n"
                    f"└─ 🔗 Shared Media Links</blockquote>\n"
                    f"<blockquote>⚠️ Please use a Direct or Share Link.</blockquote>"
                ),
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/tiktok":
            await send_message(
                chat_id,
                "<blockquote>🎵 Send me a TikTok video or slideshow link 🔗</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/help":
            await send_message(
                chat_id,
                config.STRINGS["help"],
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/ping":
            t0 = time.perf_counter()
            await tg_api("getMe")
            latency = round((time.perf_counter() - t0) * 1000)
            await send_message(
                chat_id,
                f"<blockquote>🏓 <b>Pong!</b></blockquote>\n<blockquote>⚡ Real-time Telegram API Latency: <code>{latency} ms</code></blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/stat":
            t0 = time.perf_counter()
            await tg_api("getMe")
            latency = round((time.perf_counter() - t0) * 1000)
            effective_count = math.ceil(len(config.media_store) / 2)
            uptime_str = format_uptime(time.time() - config.bot_stats["start_time"])
            await send_message(
                chat_id,
                config.STRINGS["stat"](
                    effective_count,
                    latency,
                    uptime_str,
                    config.bot_stats["requests"],
                    config.bot_stats["tiktok_downloads"],
                    len(config.active_users),
                ),
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        if cmd == "/id":
            args = text.split()
            if msg.get("reply_to_message"):
                r_msg = msg["reply_to_message"]
                r_user = r_msg.get("from", {})
                ruid = r_user.get("id", "N/A")
                rname = html.escape(r_user.get("first_name", "User"))
                buttons = []
                c_btn = copy_button("📋 Copy ID", str(ruid))
                if c_btn:
                    buttons.append([c_btn])
                buttons.append([config.CLOSE_BUTTON])
                await send_message(
                    chat_id,
                    f"<blockquote>🆔 <b>Sender ID</b></blockquote>\n<blockquote>🆔 User ID: <code>{ruid}</code>\n👤 Name: <code>{rname}</code></blockquote>",
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": buttons},
                    reply_to_message_id=msg_id,
                )
            elif len(args) > 1:
                await send_chat_action(chat_id, "typing")
                target = args[1] if args[1].startswith("@") else f"@{args[1]}"
                res = await tg_api("getChat", {"chat_id": target})
                if res and res.get("ok"):
                    chat = res["result"]
                    cache_user(chat)
                    c_name = html.escape(chat.get("first_name") or chat.get("title") or "Unknown")
                    c_type = html.escape(chat.get("type", "unknown").title())
                    c_bio = chat.get("bio") or chat.get("description") or ""
                    bio_line = f"\n📝 Bio: <i>{html.escape(c_bio[:120])}</i>" if c_bio else ""
                    buttons = []
                    c_btn = copy_button("📋 Copy ID", str(chat["id"]))
                    if c_btn:
                        buttons.append([c_btn])
                    if chat.get("username"):
                        buttons.append([{"text": "🔗 Open Profile", "url": f"https://t.me/{chat['username']}", "style": "primary"}])
                    buttons.append([config.CLOSE_BUTTON])
                    await send_message(
                        chat_id,
                        (
                            f"<blockquote>🔍 <b>Lookup Result</b></blockquote>\n"
                            f"<blockquote>🆔 ID: <code>{chat['id']}</code>\n"
                            f"👤 Name: <code>{c_name}</code>\n"
                            f"📌 Type: <code>{c_type}</code>{bio_line}</blockquote>"
                        ),
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": buttons},
                        reply_to_message_id=msg_id,
                    )
                elif target.lower() in username_cache:
                    cached = username_cache[target.lower()]
                    uid = cached.get("id") or cached.get("user_id")
                    c_name = html.escape(cached.get("first_name") or cached.get("title") or target)
                    buttons = []
                    c_btn = copy_button("📋 Copy ID", str(uid))
                    if c_btn:
                        buttons.append([c_btn])
                    buttons.append([config.CLOSE_BUTTON])
                    await send_message(
                        chat_id,
                        (
                            f"<blockquote>🔍 <b>Lookup Result</b></blockquote>\n"
                            f"<blockquote>🆔 ID: <code>{uid}</code>\n"
                            f"👤 Name: <code>{c_name}</code>\n"
                            f"📌 Type: <code>Private</code></blockquote>"
                        ),
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": buttons},
                        reply_to_message_id=msg_id,
                    )
                else:
                    await send_message(
                        chat_id,
                        (
                            f"<blockquote>❌ <b>Cannot Resolve {html.escape(target)}</b></blockquote>\n"
                            f"<blockquote>Telegram Bot API only allows looking up <b>public channels/groups</b> or users who have started this bot.\n"
                            f"💡 For private users, send <b>/user</b> and select them via the button.</blockquote>"
                        ),
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                        reply_to_message_id=msg_id,
                    )
            else:
                await send_message(
                    chat_id,
                    config.STRINGS["id_err"],
                    parse_mode="HTML",
                    reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                    reply_to_message_id=msg_id,
                )
            return

        if msg.get("users_shared") or msg.get("user_shared"):
            shared_obj = None
            if msg.get("users_shared") and msg["users_shared"].get("users"):
                shared_obj = msg["users_shared"]["users"][0]
            elif msg.get("user_shared"):
                shared_obj = {"user_id": msg["user_shared"].get("user_id")}

            status_res = await send_message(
                chat_id,
                "<blockquote>🔎 <b>Fetching user details...</b></blockquote>",
                parse_mode="HTML",
                reply_markup=config.HIDE_KEYBOARD,
                reply_to_message_id=msg_id,
            )
            status_msg_id = status_res["result"]["message_id"] if (status_res and status_res.get("ok")) else None

            if shared_obj and shared_obj.get("user_id"):
                shared_user_id = shared_obj["user_id"]
                await send_chat_action(chat_id, "typing")
                res = await tg_api("getChat", {"chat_id": shared_user_id})
                chat_info = res["result"] if (res and res.get("ok")) else {}

                first_name = chat_info.get("first_name") or shared_obj.get("first_name") or ""
                last_name = chat_info.get("last_name") or shared_obj.get("last_name") or ""
                full_name = f"{first_name} {last_name}".strip() or "Hidden Name"
                username = chat_info.get("username") or shared_obj.get("username") or ""
                bio = chat_info.get("bio") or ""

                cache_user(
                    {
                        "id": shared_user_id,
                        "first_name": first_name,
                        "last_name": last_name,
                        "username": username or None,
                    }
                )

                prem_val = await resolve_premium_status(shared_user_id, chat_id, chat_info)
                prem_display = "✅" if prem_val is True else ("❌" if prem_val is False else "🔒 Bot API Limit")

                uname_display = f"@{html.escape(username)}" if username else "None"
                bio_line = f"\n📝 Bio: <i>{html.escape(bio[:120])}</i>" if bio else ""
                profile_link = (
                    f"https://t.me/{html.escape(username, quote=True)}"
                    if username
                    else f"tg://user?id={shared_user_id}"
                )

                info = (
                    f"<blockquote>🔍 <b>Shared User Info</b></blockquote>\n"
                    f"<blockquote>🆔 ID: <code>{shared_user_id}</code>\n"
                    f"👤 Name: <a href=\"{profile_link}\">{html.escape(full_name)}</a>\n"
                    f"🏷️ User: {uname_display}\n"
                    f"⭐ Prem: {prem_display}{bio_line}</blockquote>"
                )

                buttons = []
                c_btn = copy_button("📋 Copy User ID", str(shared_user_id))
                if c_btn:
                    buttons.append([c_btn])
                if username:
                    buttons.append([{"text": "💬 Open Profile", "url": f"https://t.me/{username}", "style": "primary"}])
                buttons.append([config.CLOSE_BUTTON])

                photo_list = shared_obj.get("photo") or []
                if photo_list:
                    photo_id = photo_list[-1].get("file_id")
                    if photo_id:
                        await send_chat_action(chat_id, "upload_photo")
                        photo_payload = {
                            "chat_id": chat_id,
                            "photo": photo_id,
                            "caption": info,
                            "parse_mode": "HTML",
                            "reply_parameters": reply_params(msg_id),
                            "reply_markup": {"inline_keyboard": buttons},
                        }
                        p_res = await tg_api("sendPhoto", photo_payload)
                        if p_res and p_res.get("ok"):
                            if status_msg_id:
                                await delete_message(chat_id, status_msg_id)
                            return

                if status_msg_id:
                    await edit_message_text(
                        chat_id,
                        status_msg_id,
                        info,
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": buttons},
                    )
                else:
                    await send_message(
                        chat_id,
                        info,
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": buttons},
                        reply_to_message_id=msg_id,
                    )
                return

        if msg.get("chat_shared"):
            cs = msg["chat_shared"]
            shared_chat_id = cs.get("chat_id")
            status_res = await send_message(
                chat_id,
                "<blockquote>🔎 <b>Fetching chat details...</b></blockquote>",
                parse_mode="HTML",
                reply_markup=config.HIDE_KEYBOARD,
                reply_to_message_id=msg_id,
            )
            status_msg_id = status_res["result"]["message_id"] if (status_res and status_res.get("ok")) else None

            if shared_chat_id:
                await send_chat_action(chat_id, "typing")
                res = await tg_api("getChat", {"chat_id": shared_chat_id})
                chat_info = res["result"] if (res and res.get("ok")) else {}
                title = chat_info.get("title") or cs.get("title") or "Hidden Chat"
                username = chat_info.get("username") or cs.get("username") or ""
                ctype = chat_info.get("type") or ("Channel" if cs.get("request_id") == 202 else "Group")
                desc = chat_info.get("description") or ""
                desc_line = f"\n📝 Info: <i>{html.escape(desc[:120])}</i>" if desc else ""
                uname_display = f"@{html.escape(username)}" if username else "Private (No Username)"

                info = (
                    f"<blockquote>💬 <b>Shared Chat Info</b></blockquote>\n"
                    f"<blockquote>🆔 ID: <code>{shared_chat_id}</code>\n"
                    f"📛 Title: <code>{html.escape(title)}</code>\n"
                    f"📌 Type: <code>{html.escape(ctype.title())}</code>\n"
                    f"🏷️ Handle: {uname_display}{desc_line}</blockquote>"
                )

                buttons = []
                c_btn = copy_button("📋 Copy Chat ID", str(shared_chat_id))
                if c_btn:
                    buttons.append([c_btn])
                if username:
                    buttons.append([{"text": "🔗 Open Chat", "url": f"https://t.me/{username}", "style": "primary"}])
                buttons.append([config.CLOSE_BUTTON])

                photo_list = cs.get("photo") or []
                if photo_list:
                    photo_id = photo_list[-1].get("file_id")
                    if photo_id:
                        await send_chat_action(chat_id, "upload_photo")
                        p_res = await tg_api(
                            "sendPhoto",
                            {
                                "chat_id": chat_id,
                                "photo": photo_id,
                                "caption": info,
                                "parse_mode": "HTML",
                                "reply_parameters": reply_params(msg_id),
                                "reply_markup": {"inline_keyboard": buttons},
                            },
                        )
                        if p_res and p_res.get("ok"):
                            if status_msg_id:
                                await delete_message(chat_id, status_msg_id)
                            return

                if status_msg_id:
                    await edit_message_text(
                        chat_id,
                        status_msg_id,
                        info,
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": buttons},
                    )
                else:
                    await send_message(
                        chat_id,
                        info,
                        parse_mode="HTML",
                        reply_markup={"inline_keyboard": buttons},
                        reply_to_message_id=msg_id,
                    )
                return

        if f"{host_url}/sr/" in text or "/sr/sr-" in text:
            match_sr = re.search(r"/sr/([^\s?#]+)", text)
            filename = match_sr.group(1) if match_sr else ""
            media_data = config.media_store.get(filename)
            if media_data:
                await handle_media_payload(chat_id, media_data, reply_to_message_id=msg_id)
                return
            await send_message(
                chat_id,
                "<blockquote>❌ <b>Link Expired or Not Found</b></blockquote>\n<blockquote>This browser link has expired or is invalid.</blockquote>",
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
            return

        if "tiktok.com" in text.lower() or "vm.tiktok.com" in text.lower():
            await handle_tiktok_download(chat_id, msg, text)
            return

        match_param = re.search(r"[?&]start=(srmeta_[a-zA-Z0-9]+)", text)
        if match_param:
            payload = match_param.group(1)
            media_item = config.media_store.get(payload)
            if media_item:
                await handle_media_payload(chat_id, media_item, reply_to_message_id=msg_id)
                return

        final_message = extract_forward_block(msg)
        inline_buttons = []

        media_keys = ("photo", "video", "animation", "sticker", "document", "audio", "voice")
        if any(k in msg for k in media_keys):
            await send_chat_action(chat_id, "typing")
            file_obj = None
            file_type_name = "file"
            m_type = ""
            m_extra = ""
            size_str = "N/A"

            if msg.get("photo"):
                file_obj = msg["photo"][-1]
                m_type = "📷 Photo Detected"
                file_type_name = "photo"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = f"\n📐 Res: <code>{file_obj.get('width')}x{file_obj.get('height')}</code>\n📊 Size: <code>{size_str}</code>"
            elif msg.get("video"):
                file_obj = msg["video"]
                m_type = "🎬 Video Detected"
                file_type_name = "video"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = (
                    f"\n📐 Res: <code>{file_obj.get('width')}x{file_obj.get('height')}</code>"
                    f"\n⏳ Duration: <code>{file_obj.get('duration', 0)}s</code>"
                    f"\n📊 Size: <code>{size_str}</code>"
                )
            elif msg.get("animation"):
                file_obj = msg["animation"]
                m_type = "🎞️ GIF Detected"
                file_type_name = "gif"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = f"\n📛 Name: <code>{html.escape(file_obj.get('file_name') or 'Animation')}</code>\n📊 Size: <code>{size_str}</code>"
            elif msg.get("sticker"):
                file_obj = msg["sticker"]
                m_type = "🎭 Sticker Detected"
                file_type_name = "sticker"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = (
                    f"\n📦 Set: <code>{html.escape(file_obj.get('set_name') or 'None')}</code>"
                    f"\n😀 Emoji: <code>{html.escape(file_obj.get('emoji') or 'N/A')}</code>"
                    f"\n📊 Size: <code>{size_str}</code>"
                )
            elif msg.get("document"):
                file_obj = msg["document"]
                m_type = "📄 File Detected"
                file_type_name = "document"
                size_str = format_size(file_obj.get("file_size"))
                mime = html.escape(file_obj.get("mime_type") or "unknown")
                m_extra = (
                    f"\n📛 Name: <code>{html.escape(file_obj.get('file_name') or 'Document')}</code>"
                    f"\n🧩 MIME: <code>{mime}</code>"
                    f"\n📊 Size: <code>{size_str}</code>"
                )
            elif msg.get("audio"):
                file_obj = msg["audio"]
                m_type = "🎵 Audio Detected"
                file_type_name = "audio"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = f"\n⏳ Duration: <code>{file_obj.get('duration', 0)}s</code>\n📊 Size: <code>{size_str}</code>"
            elif msg.get("voice"):
                file_obj = msg["voice"]
                m_type = "🎤 Voice Detected"
                file_type_name = "voice"
                size_str = format_size(file_obj.get("file_size"))
                m_extra = f"\n⏳ Duration: <code>{file_obj.get('duration', 0)}s</code>\n📊 Size: <code>{size_str}</code>"

            browser_direct_link = ""
            share_deep_link = ""
            m_id = ""
            m_uid = ""

            if file_obj and file_obj.get("file_id"):
                m_id = file_obj["file_id"]
                m_uid = file_obj.get("file_unique_id", "N/A")
                rand_a = secrets.token_hex(4)
                rand_b = secrets.token_hex(4)
                browser_filename = f"sr-{file_type_name}-{rand_a}"
                payload_id = f"srmeta_{rand_b}"

                file_path = ""
                file_res = await tg_api("getFile", {"file_id": m_id})
                if file_res and file_res.get("ok"):
                    file_path = file_res["result"].get("file_path") or ""

                media_object = {
                    "type": "media",
                    "filePath": file_path,
                    "fileId": m_id,
                    "fileType": file_type_name,
                    "size": size_str,
                    "user": sender,
                }
                config.media_store[browser_filename] = media_object
                config.media_store[payload_id] = media_object
                config.bot_stats["media_generated"] += 1

                browser_direct_link = f"{host_url}/sr/{browser_filename}"
                current_bot = config.bot_state["username"] or "YourBotUsername"
                share_deep_link = f"https://t.me/{current_bot}?start={payload_id}"

            final_message += (
                f"<blockquote>✨ <b>{m_type}</b></blockquote>\n"
                f"<blockquote>🆔 File ID: <code>{html.escape(m_id)}</code>\n"
                f"🔑 Unique ID: <code>{html.escape(m_uid)}</code>{m_extra}\n"
                f"🔗 Direct Link: <code>{html.escape(browser_direct_link)}</code></blockquote>\n"
            )
            copy_row = []
            c_fid = copy_button("📋 Copy File ID", m_id)
            if c_fid:
                copy_row.append(c_fid)
            c_lnk = copy_button("📋 Copy Link", browser_direct_link)
            if c_lnk:
                copy_row.append(c_lnk)
            if copy_row:
                inline_buttons.append(copy_row)
            if share_deep_link:
                inline_buttons.append([{"text": "📤 Share Link", "switch_inline_query": share_deep_link, "style": "primary"}])

        custom_emojis = [e for e in entities if e.get("type") == "custom_emoji"]
        if custom_emojis:
            unique_emoji_ids = list(
                dict.fromkeys(e.get("custom_emoji_id") for e in custom_emojis if e.get("custom_emoji_id"))
            )
            if unique_emoji_ids:
                final_message += "<blockquote>💎 <b>Premium Emoji Detected</b></blockquote>\n<blockquote expandable>"
                for idx, eid in enumerate(unique_emoji_ids, 1):
                    final_message += f"🆔 Emoji {idx} ID: <code>{html.escape(str(eid))}</code>\n"
                final_message += "</blockquote>\n"
                if len(unique_emoji_ids) == 1:
                    c_emo = copy_button("📋 Copy Emoji ID", str(unique_emoji_ids[0]))
                    if c_emo:
                        inline_buttons.append([c_emo])

        lookups = [e for e in entities if e.get("type") in ("mention", "url")]
        if lookups:
            await send_chat_action(chat_id, "typing")
            lookup_results = ""
            failed_targets = []
            processed_targets = set()

            for ent in lookups:
                if len(processed_targets) >= 5:
                    break
                offset = ent["offset"]
                length = ent["length"]
                target = ""
                if ent["type"] == "mention":
                    target = extract_utf16_entity(text, offset, length).lower()
                elif ent["type"] == "url":
                    raw_url = extract_utf16_entity(text, offset, length)
                    if "t.me/" in raw_url:
                        handle = raw_url.split("t.me/", 1)[1].split("/", 1)[0].split("?", 1)[0].lower()
                        if handle and not handle.startswith("+"):
                            target = f"@{handle}"

                if target.startswith("@") and target not in processed_targets:
                    processed_targets.add(target)
                    res = await tg_api("getChat", {"chat_id": target})
                    if res and res.get("ok"):
                        chat = res["result"]
                        cache_user(chat)
                        c_name = html.escape(chat.get("first_name") or chat.get("title") or target)
                        c_type = html.escape(chat.get("type", "unknown").title())
                        lookup_results += (
                            f"👤 <b>{c_name}</b>\n"
                            f"🆔 ID: <code>{chat['id']}</code>\n"
                            f"📌 Type: <code>{c_type}</code>\n"
                            f"🏷️ User: {html.escape(target)}\n\n"
                        )
                        if chat.get("username"):
                            if chat.get("type") == "private":
                                is_bot = target.endswith("bot")
                                btn_label = (
                                    f"🤖 Start {chat.get('first_name', 'Bot')}"
                                    if is_bot
                                    else f"💬 Message {chat.get('first_name', 'User')}"
                                )
                                inline_buttons.append(
                                    [{"text": btn_label, "url": f"https://t.me/{chat['username']}", "style": "primary"}]
                                )
                            else:
                                btn_label = "📢 Join Channel" if chat.get("type") == "channel" else "👥 Join Group"
                                inline_buttons.append(
                                    [{"text": btn_label, "url": f"https://t.me/{chat['username']}", "style": "primary"}]
                                )
                    elif target in username_cache:
                        cached = username_cache[target]
                        c_name = html.escape(cached.get("first_name") or cached.get("title") or target)
                        uid = cached.get("id") or cached.get("user_id")
                        lookup_results += (
                            f"👤 <b>{c_name}</b>\n"
                            f"🆔 ID: <code>{uid}</code>\n"
                            f"📌 Type: <code>Private</code>\n"
                            f"🏷️ User: {html.escape(target)}\n\n"
                        )
                        if cached.get("username"):
                            is_bot = target.endswith("bot")
                            btn_label = (
                                f"🤖 Start {cached.get('first_name', 'Bot')}"
                                if is_bot
                                else f"💬 Message {cached.get('first_name', 'User')}"
                            )
                            inline_buttons.append(
                                [{"text": btn_label, "url": f"https://t.me/{cached['username']}", "style": "primary"}]
                            )
                    else:
                        failed_targets.append(target)

            if lookup_results:
                final_message += f"<blockquote>🔍 <b>Auto Lookup</b></blockquote>\n<blockquote expandable>{lookup_results.strip()}</blockquote>\n"
            if failed_targets:
                failed_list = ", ".join(f"<code>{html.escape(t)}</code>" for t in failed_targets)
                final_message += (
                    f"<blockquote>⚠️ <b>Restricted / Not Found:</b> {failed_list}\n"
                    f"ℹ️ Telegram Bot API only allows auto-lookup for <b>public channels, groups</b>, or users who interacted with this bot.\n"
                    f"💡 Use <b>/user</b> or <b>/chat</b> button for private users/chats.</blockquote>\n"
                )

        if final_message:
            inline_buttons.append([config.CLOSE_BUTTON])
            resp = await send_message(
                chat_id,
                final_message.strip(),
                parse_mode="HTML",
                reply_markup={"inline_keyboard": inline_buttons},
                reply_to_message_id=msg_id,
            )
            if resp and not resp.get("ok"):
                logger.warning("sendMessage rejected: %s", config.redact_secret(str(resp)))
        elif text and not text.startswith("/"):
            await send_message(
                chat_id,
                config.STRINGS["guide"],
                parse_mode="HTML",
                reply_markup={"inline_keyboard": [[config.CLOSE_BUTTON]]},
                reply_to_message_id=msg_id,
            )
    except Exception as exc:
        logger.error("process_update error: %s", config.redact_secret(str(exc)))
