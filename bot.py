import asyncio
import logging
import os
import tempfile

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, ChatMemberUpdated, LinkPreviewOptions, Message
from dotenv import load_dotenv

import database as db
from filters import clean_text_content, contains_nsfw_text, is_nsfw_image
from keyboards import cancel_kb, chat_settings_kb, chats_list_kb, main_menu_kb

load_dotenv()
logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
BOT_USERNAME = os.getenv("BOT_USERNAME", "")

router = Router()


class SettingsFSM(StatesGroup):
    waiting_blacklist = State()
    waiting_whitelist = State()
    waiting_footer = State()
    waiting_test_post = State()


# ---------------------------------------------------------
# 1. AUTOMATIC ADMIN PERMISSION DETECTION & DB SYNC
# ---------------------------------------------------------
@router.my_chat_member()
async def on_bot_membership_changed(event: ChatMemberUpdated, bot: Bot) -> None:
    chat = event.chat
    actor = event.from_user
    new_member = event.new_chat_member

    if chat.type not in ("channel", "supergroup", "group"):
        return

    # Bot removed or demoted from admin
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

    # Check required permissions and notify the admin via DM
    missing = []
    if chat.type == "channel":
        if not can_edit:
            missing.append("Edit Messages (required to clean links/lines)")
        if not can_delete:
            missing.append("Delete Messages (required to delete 18+ posts)")
    else:
        if not can_delete:
            missing.append("Delete Messages (required to remove spam & 18+)")

    status_text = (
        f"✅ **Connected:** {chat.title}\n"
        f"• Edit Messages: {'✅' if can_edit else '❌'}\n"
        f"• Delete Messages: {'✅' if can_delete else '❌'}\n"
        f"• Post Messages: {'✅' if can_post else '❌'}\n"
        f"• Restrict Members: {'✅' if can_restrict else '❌'}\n"
    )
    if missing:
        status_text += "\n⚠️ **Missing Permissions:**\n" + "\n".join(f"- {m}" for m in missing)
    else:
        status_text += "\nAll required permissions saved automatically."

    try:
        await bot.send_message(actor.id, status_text, parse_mode="Markdown")
    except (TelegramForbiddenError, TelegramBadRequest):
        pass


# ---------------------------------------------------------
# 2. CHANNEL POST & EDITED POST CLEANER
# ---------------------------------------------------------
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

    raw_text = message.text or message.caption or ""
    entities = message.entities if message.text else message.caption_entities

    # Step A: 18+ Content Check (Text + Optional Media Scan)
    if cfg["remove_nsfw"] and cfg["can_delete_messages"]:
        if contains_nsfw_text(raw_text) or await _check_media_nsfw(message, bot):
            try:
                await message.delete()
            except (TelegramBadRequest, TelegramForbiddenError):
                pass
            return

    if not cfg["can_edit_messages"]:
        return

    # Step B: Line, Link & Mention Cleaning
    has_buttons = bool(message.reply_markup and cfg["remove_buttons"])
    cleaned = clean_text_content(
        text=raw_text,
        entities=entities,
        blacklist_words=cfg["blacklist_words"],
        whitelist_links=cfg["whitelist_links"],
        remove_links=bool(cfg["remove_links"]),
        remove_mentions=bool(cfg["remove_mentions"]),
        custom_footer=cfg["custom_footer"],
    )

    try:
        if message.text is not None:
            if not cleaned and cfg["can_delete_messages"]:
                await message.delete()
                return
            if cleaned != raw_text or has_buttons:
                await message.edit_text(
                    text=cleaned,
                    reply_markup=None if cfg["remove_buttons"] else message.reply_markup,
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
        elif message.caption is not None:
            if cleaned != raw_text or has_buttons:
                await message.edit_caption(
                    caption=cleaned,
                    reply_markup=None if cfg["remove_buttons"] else message.reply_markup,
                )
        elif has_buttons:
            await message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e).lower():
            logging.warning("Edit failed in %s: %s", message.chat.id, e)
    except TelegramForbiddenError:
        pass


@router.channel_post()
async def on_channel_post(message: Message, bot: Bot) -> None:
    await process_channel_message(message, bot)


@router.edited_channel_post()
async def on_edited_channel_post(message: Message, bot: Bot) -> None:
    await process_channel_message(message, bot)


# ---------------------------------------------------------
# 3. DISCUSSION GROUP ANTI-SPAM & 18+ GUARD
# ---------------------------------------------------------
@router.message(F.chat.type.in_({"group", "supergroup"}))
async def on_group_message(message: Message, bot: Bot) -> None:
    # Skip automatic channel-linked posts and anonymous group admins
    if message.is_automatic_forward or not message.from_user:
        return

    cfg = await db.get_chat(message.chat.id)
    if not cfg or not cfg["is_active"] or not cfg["can_delete_messages"]:
        return

    # Exempt group admins
    try:
        member = await bot.get_chat_member(message.chat.id, message.from_user.id)
        if member.status in ("administrator", "creator"):
            return
    except TelegramBadRequest:
        return

    raw_text = message.text or message.caption or ""
    entities = message.entities if message.text else message.caption_entities

    # Delete 18+ messages
    if cfg["remove_nsfw"]:
        if contains_nsfw_text(raw_text) or await _check_media_nsfw(message, bot):
            try:
                await message.delete()
            except (TelegramBadRequest, TelegramForbiddenError):
                pass
            return

    # Delete unauthorized links/mentions/spam from group users
    if raw_text:
        cleaned = clean_text_content(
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
            except (TelegramBadRequest, TelegramForbiddenError):
                pass


# ---------------------------------------------------------
# 4. PRIVATE MENU & SETTINGS HANDLERS
# ---------------------------------------------------------
@router.message(CommandStart(), F.chat.type == "private")
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(
        "👋 **Auto Channel Cleaner & 18+ Guard**\n\n"
        "Add me as admin to your channel or discussion group. "
        "Required permissions are pre-selected and saved automatically.",
        reply_markup=main_menu_kb(BOT_USERNAME),
        parse_mode="Markdown",
    )


@router.callback_query(F.data == "home")
async def cb_home(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await call.message.edit_text(
        "👋 **Auto Channel Cleaner & 18+ Guard**\n\nChoose an option below:",
        reply_markup=main_menu_kb(BOT_USERNAME),
        parse_mode="Markdown",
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
        "⚙️ **Select a channel or group to configure:**",
        reply_markup=chats_list_kb(chats),
        parse_mode="Markdown",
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
    await call.message.edit_text(
        f"⚙️ **Settings — {chat['title']}**\n"
        f"Permissions: {perms}\n"
        f"Footer: `{chat['custom_footer'] or 'None'}`",
        reply_markup=chat_settings_kb(chat),
        parse_mode="Markdown",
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
    current = ", ".join(chat["blacklist_words"]) if chat and chat["blacklist_words"] else "None"
    await call.message.edit_text(
        f"✂️ **Line Blacklist Words**\nCurrent: `{current}`\n\n"
        "Send comma-separated words/phrases (any line containing these will be removed).\n"
        "Send `clear` to remove all.",
        reply_markup=cancel_kb(f"chat:{chat_id}"),
        parse_mode="Markdown",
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
        f"✅ Line blacklist saved ({len(words)} items).",
        reply_markup=chat_settings_kb(chat),
    )


@router.callback_query(F.data.startswith("edit_whitelist:"))
async def cb_edit_whitelist(call: CallbackQuery, state: FSMContext) -> None:
    chat_id = int(call.data.split(":")[1])
    chat = await db.get_chat(chat_id)
    await state.set_state(SettingsFSM.waiting_whitelist)
    await state.update_data(chat_id=chat_id)
    current = ", ".join(chat["whitelist_links"]) if chat and chat["whitelist_links"] else "None"
    await call.message.edit_text(
        f"🛡️ **Whitelisted Links & Usernames**\nCurrent: `{current}`\n\n"
        "Send your own channel links or `@usernames` separated by commas so they are never removed.\n"
        "Send `clear` to reset.",
        reply_markup=cancel_kb(f"chat:{chat_id}"),
        parse_mode="Markdown",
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
        f"✅ Whitelist updated ({len(links)} items).",
        reply_markup=chat_settings_kb(chat),
    )


@router.callback_query(F.data.startswith("edit_footer:"))
async def cb_edit_footer(call: CallbackQuery, state: FSMContext) -> None:
    chat_id = int(call.data.split(":")[1])
    await state.set_state(SettingsFSM.waiting_footer)
    await state.update_data(chat_id=chat_id)
    await call.message.edit_text(
        "📝 **Set Custom Footer**\nSend the footer text to append after cleaning.\nSend `clear` to disable.",
        reply_markup=cancel_kb(f"chat:{chat_id}"),
        parse_mode="Markdown",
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
    await message.answer("✅ Footer updated.", reply_markup=chat_settings_kb(chat))


@router.callback_query(F.data == "test_cleaner")
async def cb_test_cleaner(call: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(SettingsFSM.waiting_test_post)
    await call.message.edit_text(
        "🧪 **Test Cleaner Mode**\nForward or paste any sample post here to preview the cleaned output.",
        reply_markup=cancel_kb("home"),
        parse_mode="Markdown",
    )
    await call.answer()


@router.message(SettingsFSM.waiting_test_post, F.chat.type == "private")
async def run_test_cleaner(message: Message, state: FSMContext) -> None:
    raw = message.text or message.caption or ""
    entities = message.entities if message.text else message.caption_entities
    if contains_nsfw_text(raw):
        await message.answer(
            "🔞 **Detected as 18+ content** — this post would be auto-deleted.",
            reply_markup=cancel_kb("home"),
            parse_mode="Markdown",
        )
        return

    cleaned = clean_text_content(
        text=raw,
        entities=entities,
        blacklist_words=["join", "credit", "uploaded by"],
        whitelist_links=[],
    )
    await message.answer(
        f"✨ **Cleaned Output:**\n\n{cleaned or '(Empty — post would be deleted)'}",
        reply_markup=cancel_kb("home"),
        parse_mode="Markdown",
    )


async def main() -> None:
    await db.init_db()
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
