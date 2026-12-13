import asyncio
import html
import logging
import os
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, ChatMemberUpdated, LinkPreviewOptions, Message
from dotenv import load_dotenv

import database as db
from filters import (
    clean_text_content,
    clean_text_with_stats,
    contains_nsfw_text,
    is_nsfw_image,
)
from keyboards import back_kb, cancel_kb, chat_settings_kb, chats_list_kb, main_menu_kb

load_dotenv()
logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
BOT_USERNAME = os.getenv("BOT_USERNAME", "")
IST = timezone(timedelta(hours=5, minutes=30))
REPORT_HOUR_IST = int(os.getenv("REPORT_HOUR_IST", "9"))

router = Router()


class SettingsFSM(StatesGroup):
    waiting_blacklist = State()
    waiting_whitelist = State()
    waiting_footer = State()
    waiting_test_post = State()


@router.my_chat_member()
async def on_bot_membership_changed(event: ChatMemberUpdated, bot: Bot) -> None:
    chat = event.chat
    actor = event.from_user
    new_member = event.new_chat_member

    if chat.type not in ("channel", "supergroup", "group"):
        return

    if new_member.status != "administrator":
        await db.mark_chat_inactive(chat.id)
        return

    can_edit = bool(getattr(new_member, "can_edit_messages", False))
    can_delete = bool(getattr(new_member, "can_delete_messages", False))
    can_post = bool(getattr(new_member, "can_post_messages", False))
    can_restrict = bool(getattr(new_member, "can_restrict_members", False))

    await db.upsert_chat_permissions(
        chat_id=chat.id,
        title=chat.title or str(chat.id),
        chat_type=chat.type,
        admin_user_id=actor.id,
        can_edit=can_edit,
        can_delete=can_delete,
        can_post=can_post,
        can_restrict=can_restrict,
        is_active=True,
    )

    missing = []
    if chat.type == "channel":
        if not can_edit:
            missing.append("Edit Messages")
        if not can_delete:
            missing.append("Delete Messages")
    else:
        if not can_delete:
            missing.append("Delete Messages")

    safe_title = html.escape(chat.title or str(chat.id))
    status_text = (
        f"✅ <b>Connected:</b> {safe_title}\n"
        f"• Edit: {'✅' if can_edit else '❌'} | Delete: {'✅' if can_delete else '❌'}\n"
        f"• Post: {'✅' if can_post else '❌'} | Restrict: {'✅' if can_restrict else '❌'}\n"
    )
    if missing:
        status_text += "\n⚠️ <b>Missing:</b> " + ", ".join(missing)
    else:
        status_text += "\nPermissions saved automatically."

    try:
        await bot.send_message(actor.id, status_text, parse_mode="HTML")
    except (TelegramForbiddenError, TelegramBadRequest):
        pass


async def _check_media_nsfw(message: Message, bot: Bot) -> bool:
    file_id = None
    if message.photo:
        file_id = message.photo[-1].file_id
    elif message.video and message.video.thumbnail:
        file_id = message.video.thumbnail.file_id
    elif message.animation and message.animation.thumbnail:
        file_id = message.animation.thumbnail.file_id
    elif message.sticker and message.sticker.thumbnail:
        file_id = message.sticker.thumbnail.file_id

    if not file_id:
        return False

    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
        tmp_path = tmp.name

    try:
        await bot.download(file_id, destination=tmp_path)
        return await is_nsfw_image(tmp_path)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


async def process_channel_message(message: Message, bot: Bot) -> None:
    cfg = await db.get_chat(message.chat.id)
    if not cfg or not cfg["is_active"]:
        return

    if message.chat.title and message.chat.title != cfg["title"]:
        await db.update_chat_title(message.chat.id, message.chat.title)

    if cfg.get("only_forwarded") and getattr(message, "forward_origin", None) is None:
        return

    if cfg.get("skip_owner_posts") and message.from_user:
        if message.from_user.id == cfg["admin_user_id"]:
            return
        try:
            member = await bot.get_chat_member(message.chat.id, message.from_user.id)
            if member.status == "creator":
                return
        except TelegramBadRequest:
            pass

    raw_text = message.text or message.caption or ""
    entities = message.entities if message.text else message.caption_entities

    if cfg["remove_nsfw"] and cfg["can_delete_messages"]:
        if contains_nsfw_text(raw_text) or await _check_media_nsfw(message, bot):
            try:
                await message.delete()
                await db.increment_stats(message.chat.id, nsfw=1)
            except (TelegramBadRequest, TelegramForbiddenError):
                pass
            return

    if not cfg["can_edit_messages"]:
        return

    has_buttons = bool(message.reply_markup and cfg["remove_buttons"])
    cleaned, stats = clean_text_with_stats(
        text=raw_text,
        entities=entities,
        blacklist_words=cfg["blacklist_words"],
        whitelist_links=cfg["whitelist_links"],
        remove_links=bool(cfg["remove_links"]),
        remove_mentions=bool(cfg["remove_mentions"]),
        custom_footer=cfg["custom_footer"],
    )

    changed = False
    try:
        if message.text is not None:
            if not cleaned and cfg["can_delete_messages"]:
                await message.delete()
                changed = True
            elif cleaned != raw_text or has_buttons:
                await message.edit_text(
                    text=cleaned,
                    reply_markup=None if cfg["remove_buttons"] else message.reply_markup,
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
                changed = True
        elif message.caption is not None:
            if cleaned != raw_text or has_buttons:
                await message.edit_caption(
                    caption=cleaned,
                    reply_markup=None if cfg["remove_buttons"] else message.reply_markup,
                )
                changed = True
        elif has_buttons:
            await message.edit_reply_markup(reply_markup=None)
            changed = True
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e).lower():
            logging.warning("Edit failed in %s: %s", message.chat.id, e)
    except TelegramForbiddenError:
        pass

    if changed:
        await db.increment_stats(
            message.chat.id,
            links=stats["links"],
            mentions=stats["mentions"],
            lines=stats["lines"],
            buttons=1 if has_buttons else 0,
        )


@router.channel_post()
async def on_channel_post(message: Message, bot: Bot) -> None:
    await process_channel_message(message, bot)


@router.edited_channel_post()
async def on_edited_channel_post(message: Message, bot: Bot) -> None:
    await process_channel_message(message, bot)


@router.message(F.chat.type.in_({"group", "supergroup"}))
async def on_group_message(message: Message, bot: Bot) -> None:
    if message.is_automatic_forward:
        return

    if message.sender_chat:
        if message.sender_chat.id == message.chat.id:
            return
        try:
            chat_info = await bot.get_chat(message.chat.id)
            if chat_info.linked_chat_id and message.sender_chat.id == chat_info.linked_chat_id:
                return
        except TelegramBadRequest:
            pass

    if not message.from_user or message.from_user.id in (1087968824, 777000):
        return

    cfg = await db.get_chat(message.chat.id)
    if not cfg or not cfg["is_active"] or not cfg["can_delete_messages"]:
        return

    if message.chat.title and message.chat.title != cfg["title"]:
        await db.update_chat_title(message.chat.id, message.chat.title)

    try:
        member = await bot.get_chat_member(message.chat.id, message.from_user.id)
        if member.status in ("administrator", "creator"):
            return
    except TelegramBadRequest:
        return

    raw_text = message.text or message.caption or ""
    entities = message.entities if message.text else message.caption_entities

    if cfg["remove_nsfw"]:
        if contains_nsfw_text(raw_text) or await _check_media_nsfw(message, bot):
            try:
                await message.delete()
                await db.increment_stats(message.chat.id, nsfw=1)
            except (TelegramBadRequest, TelegramForbiddenError):
                pass
            return

    if raw_text:
        cleaned, stats = clean_text_with_stats(
            text=raw_text,
            entities=entities,
            blacklist_words=cfg["blacklist_words"],
            whitelist_links=cfg["whitelist_links"],
            remove_links=bool(cfg["remove_links"]),
            remove_mentions=bool(cfg["remove_mentions"]),
        )
        if cleaned != raw_text:
            try:
                await message.delete()
                await db.increment_stats(
                    message.chat.id,
                    links=stats["links"],
                    mentions=stats["mentions"],
                    lines=stats["lines"],
                    group_spam=1,
                )
            except (TelegramBadRequest, TelegramForbiddenError):
                pass


def format_chat_block(row: dict) -> str:
    safe_title = html.escape(row["title"] or str(row["chat_id"]))
    icon = "📢" if row["chat_type"] == "channel" else "👥"

    links = row["links_removed"]
    mentions = row["mentions_removed"]
    lines = row["lines_removed"]
    buttons = row["buttons_removed"]
    nsfw = row["nsfw_removed"]
    group_spam = row["group_spam_deleted"]
    total = links + mentions + lines + buttons + nsfw + group_spam

    block = (
        f"{icon} <b>{safe_title}</b>\n"
        f"• Links: <code>{links}</code> | @Tags: <code>{mentions}</code>\n"
        f"• Bad Lines: <code>{lines}</code> | Buttons: <code>{buttons}</code>\n"
        f"• 18+ Blocked: <code>{nsfw}</code> | Spam: <code>{group_spam}</code>\n"
        f"• <b>Total Removed:</b> <code>{total}</code>"
    )
    if total == 0:
        block += "\n✅ No spam, links, or 18+ detected (Count: 0)."
    return block


async def _send_grouped_report(
    bot: Bot, admin_id: int, rows: list[dict], manual: bool = False
) -> None:
    header = (
        "📊 <b>Current Report</b>\n\n"
        if manual
        else "📊 <b>24-Hour Daily Report</b>\n\n"
    )
    chunks: list[str] = []
    current = header

    for row in rows:
        block = format_chat_block(row) + "\n\n"
        if len(current) + len(block) > 3900:
            chunks.append(current.strip())
            current = block
        else:
            current += block

    if current.strip():
        chunks.append(current.strip())

    for text in chunks:
        try:
            await bot.send_message(chat_id=admin_id, text=text, parse_mode="HTML")
            await asyncio.sleep(0.05)
        except (TelegramForbiddenError, TelegramBadRequest) as e:
            logging.warning("Report send failed for admin %s: %s", admin_id, e)


async def send_daily_reports(bot: Bot) -> None:
    rows = await db.get_all_active_chats_with_stats()
    grouped: dict[int, list[dict]] = defaultdict(list)

    for row in rows:
        grouped[row["admin_user_id"]].append(row)

    for admin_id, admin_rows in grouped.items():
        await _send_grouped_report(bot, admin_id, admin_rows, manual=False)
        for row in admin_rows:
            await db.reset_chat_stats(row["chat_id"])


async def daily_report_scheduler(bot: Bot) -> None:
    while True:
        now = datetime.now(IST)
        next_run = now.replace(hour=REPORT_HOUR_IST, minute=0, second=0, microsecond=0)
        if next_run <= now:
            next_run += timedelta(days=1)

        wait_seconds = (next_run - now).total_seconds()
        logging.info("Next 24h report scheduled at %s IST", next_run.strftime("%Y-%m-%d %H:%M"))
        await asyncio.sleep(wait_seconds)
        await send_daily_reports(bot)


@router.message(Command("report"), F.chat.type == "private")
async def cmd_manual_report(message: Message, bot: Bot) -> None:
    rows = await db.get_admin_chats_with_stats(message.from_user.id)
    if not rows:
        await message.answer("No active channels or groups connected yet.")
        return
    await _send_grouped_report(bot, message.from_user.id, rows, manual=True)


@router.message(CommandStart(), F.chat.type == "private")
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        "👋 <b>Auto Link &amp; 18+ Cleaner</b>\n\n"
        "Add me as admin to your channel or group. "
        "Permissions are saved automatically.",
        reply_markup=main_menu_kb(BOT_USERNAME),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "home")
async def cb_home(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await call.message.edit_text(
        "👋 <b>Auto Link &amp; 18+ Cleaner</b>\n\nChoose an option:",
        reply_markup=main_menu_kb(BOT_USERNAME),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(F.data == "report_all")
async def cb_report_all(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    rows = await db.get_admin_chats_with_stats(call.from_user.id)
    if not rows:
        await call.answer("No active channels or groups connected yet.", show_alert=True)
        return
    body = "\n\n".join(format_chat_block(r) for r in rows)
    text = f"📊 <b>Current 24h Report</b>\n\n{body}"
    if len(text) > 4000:
        text = text[:3950] + "\n..."
    await call.message.edit_text(
        text,
        reply_markup=back_kb("home"),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(F.data.startswith("report_chat:"))
async def cb_report_chat(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    chat_id = int(call.data.split(":")[1])
    rows = await db.get_admin_chats_with_stats(call.from_user.id)
    row = next((r for r in rows if r["chat_id"] == chat_id), None)
    if not row:
        await call.answer("Chat not found.", show_alert=True)
        return
    await call.message.edit_text(
        f"📊 <b>Current 24h Report</b>\n\n{format_chat_block(row)}",
        reply_markup=back_kb(f"chat:{chat_id}"),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(F.data == "my_chats")
async def cb_my_chats(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    chats = await db.get_admin_chats(call.from_user.id)
    if not chats:
        await call.answer("No active channels or groups connected yet.", show_alert=True)
        return
    await call.message.edit_text(
        "⚙️ <b>My Connected Chats:</b>",
        reply_markup=chats_list_kb(chats),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(F.data.startswith("chat:"))
async def cb_chat_detail(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    chat_id = int(call.data.split(":")[1])
    chat = await db.get_chat(chat_id)
    if not chat or chat["admin_user_id"] != call.from_user.id:
        await call.answer("Access denied or chat not found.", show_alert=True)
        return

    perms = (
        f"Edit: {'✅' if chat['can_edit_messages'] else '❌'} | "
        f"Delete: {'✅' if chat['can_delete_messages'] else '❌'} | "
        f"Restrict: {'✅' if chat['can_restrict_members'] else '❌'}"
    )
    safe_title = html.escape(chat["title"])
    safe_footer = html.escape(chat["custom_footer"] or "None")
    await call.message.edit_text(
        f"⚙️ <b>{safe_title}</b>\n"
        f"{perms}\n"
        f"Footer: <code>{safe_footer}</code>",
        reply_markup=chat_settings_kb(chat),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(F.data.startswith("toggle:"))
async def cb_toggle(call: CallbackQuery) -> None:
    _, cid_str, field = call.data.split(":")
    chat_id = int(cid_str)
    chat = await db.get_chat(chat_id)
    if not chat or chat["admin_user_id"] != call.from_user.id:
        await call.answer("Unauthorized.", show_alert=True)
        return

    await db.toggle_setting(chat_id, field)
    updated = await db.get_chat(chat_id)
    await call.message.edit_reply_markup(reply_markup=chat_settings_kb(updated))
    await call.answer("Updated!")


@router.callback_query(F.data.startswith("edit_blacklist:"))
async def cb_edit_blacklist(call: CallbackQuery, state: FSMContext) -> None:
    chat_id = int(call.data.split(":")[1])
    chat = await db.get_chat(chat_id)
    await state.set_state(SettingsFSM.waiting_blacklist)
    await state.update_data(chat_id=chat_id)
    current = html.escape(", ".join(chat["blacklist_words"]) if chat and chat["blacklist_words"] else "None")
    await call.message.edit_text(
        f"✂️ <b>Bad Words (Line Remover)</b>\nCurrent: <code>{current}</code>\n\n"
        "Send words separated by commas (any line with these words will be removed).\n"
        "Send <code>clear</code> to reset.",
        reply_markup=cancel_kb(f"chat:{chat_id}"),
        parse_mode="HTML",
    )
    await call.answer()


@router.message(SettingsFSM.waiting_blacklist, F.chat.type == "private")
async def save_blacklist(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    chat_id = data["chat_id"]
    raw = (message.text or "").strip()
    words = [] if raw.lower() == "clear" else [w.strip() for w in raw.split(",") if w.strip()]
    await db.update_json_list(chat_id, "blacklist_words", words)
    await state.clear()
    chat = await db.get_chat(chat_id)
    await message.answer(
        f"✅ Bad Words saved ({len(words)}).",
        reply_markup=chat_settings_kb(chat),
    )


@router.callback_query(F.data.startswith("edit_whitelist:"))
async def cb_edit_whitelist(call: CallbackQuery, state: FSMContext) -> None:
    chat_id = int(call.data.split(":")[1])
    chat = await db.get_chat(chat_id)
    await state.set_state(SettingsFSM.waiting_whitelist)
    await state.update_data(chat_id=chat_id)
    current = html.escape(", ".join(chat["whitelist_links"]) if chat and chat["whitelist_links"] else "None")
    await call.message.edit_text(
        f"🛡️ <b>Safe Links (Never Remove)</b>\nCurrent: <code>{current}</code>\n\n"
        "Send your own links or <code>@usernames</code> separated by commas.\n"
        "Send <code>clear</code> to reset.",
        reply_markup=cancel_kb(f"chat:{chat_id}"),
        parse_mode="HTML",
    )
    await call.answer()


@router.message(SettingsFSM.waiting_whitelist, F.chat.type == "private")
async def save_whitelist(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    chat_id = data["chat_id"]
    raw = (message.text or "").strip()
    links = [] if raw.lower() == "clear" else [w.strip() for w in raw.split(",") if w.strip()]
    await db.update_json_list(chat_id, "whitelist_links", links)
    await state.clear()
    chat = await db.get_chat(chat_id)
    await message.answer(
        f"✅ Safe Links saved ({len(links)}).",
        reply_markup=chat_settings_kb(chat),
    )


@router.callback_query(F.data.startswith("edit_footer:"))
async def cb_edit_footer(call: CallbackQuery, state: FSMContext) -> None:
    chat_id = int(call.data.split(":")[1])
    await state.set_state(SettingsFSM.waiting_footer)
    await state.update_data(chat_id=chat_id)
    await call.message.edit_text(
        "📝 <b>Custom Footer</b>\nSend text to add at the bottom of cleaned posts.\n"
        "Send <code>clear</code> to remove.",
        reply_markup=cancel_kb(f"chat:{chat_id}"),
        parse_mode="HTML",
    )
    await call.answer()


@router.message(SettingsFSM.waiting_footer, F.chat.type == "private")
async def save_footer(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    chat_id = data["chat_id"]
    raw = (message.text or "").strip()
    await db.update_footer(chat_id, "" if raw.lower() == "clear" else raw)
    await state.clear()
    chat = await db.get_chat(chat_id)
    await message.answer("✅ Footer saved.", reply_markup=chat_settings_kb(chat))


@router.callback_query(F.data == "test_cleaner")
async def cb_test_cleaner(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(SettingsFSM.waiting_test_post)
    await call.message.edit_text(
        "🧪 <b>Test Cleaner</b>\nForward or paste any sample post to preview cleaned output.",
        reply_markup=cancel_kb("home"),
        parse_mode="HTML",
    )
    await call.answer()


@router.message(SettingsFSM.waiting_test_post, F.chat.type == "private")
async def run_test_cleaner(message: Message, state: FSMContext) -> None:
    raw = message.text or message.caption or ""
    entities = message.entities if message.text else message.caption_entities
    if contains_nsfw_text(raw):
        await message.answer(
            "🔞 <b>18+ Content Detected</b> — this post will be deleted.",
            reply_markup=cancel_kb("home"),
            parse_mode="HTML",
        )
        return

    cleaned = clean_text_content(
        text=raw,
        entities=entities,
        blacklist_words=["join", "credit", "uploaded by"],
        whitelist_links=[],
    )
    safe_cleaned = html.escape(cleaned) if cleaned else "(Empty — post will be deleted)"
    await message.answer(
        f"✨ <b>Cleaned Output:</b>\n\n{safe_cleaned}",
        reply_markup=cancel_kb("home"),
        parse_mode="HTML",
    )


async def main() -> None:
    await db.init_db()
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)

    report_task = asyncio.create_task(daily_report_scheduler(bot))
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        report_task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
