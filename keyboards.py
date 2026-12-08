from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def main_menu_kb(bot_username: str) -> InlineKeyboardMarkup:
    channel_url = (
        f"https://t.me/{bot_username}?startchannel"
        "&admin=edit_messages+delete_messages+post_messages"
    )
    group_url = (
        f"https://t.me/{bot_username}?startgroup"
        "&admin=delete_messages+restrict_members+manage_chat"
    )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ Add Bot to Channel (Auto Permissions)", url=channel_url)],
            [InlineKeyboardButton(text="➕ Add Bot to Discussion Group", url=group_url)],
            [InlineKeyboardButton(text="⚙️ My Connected Channels & Groups", callback_data="my_chats")],
            [InlineKeyboardButton(text="🧪 Test Cleaner Mode", callback_data="test_cleaner")],
        ]
    )


def chats_list_kb(chats: list[dict]) -> InlineKeyboardMarkup:
    rows = []
    for chat in chats:
        icon = "📢" if chat["chat_type"] == "channel" else "👥"
        rows.append([
            InlineKeyboardButton(
                text=f"{icon} {chat['title']}",
                callback_data=f"chat:{chat['chat_id']}",
            )
        ])
    rows.append([InlineKeyboardButton(text="⬅️ Back", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def chat_settings_kb(chat: dict) -> InlineKeyboardMarkup:
    cid = chat["chat_id"]
    on = "✅ ON"
    off = "❌ OFF"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(
                text=f"🔗 Link Remover: {on if chat['remove_links'] else off}",
                callback_data=f"toggle:{cid}:remove_links",
            )],
            [InlineKeyboardButton(
                text=f"🏷️ @Mention Remover: {on if chat['remove_mentions'] else off}",
                callback_data=f"toggle:{cid}:remove_mentions",
            )],
            [InlineKeyboardButton(
                text=f"🔘 Inline Button Stripper: {on if chat['remove_buttons'] else off}",
                callback_data=f"toggle:{cid}:remove_buttons",
            )],
            [InlineKeyboardButton(
                text=f"🔞 18+ Content Blocker: {on if chat['remove_nsfw'] else off}",
                callback_data=f"toggle:{cid}:remove_nsfw",
            )],
            [InlineKeyboardButton(
                text=f"✂️ Line Blacklist Words ({len(chat['blacklist_words'])})",
                callback_data=f"edit_blacklist:{cid}",
            )],
            [InlineKeyboardButton(
                text=f"🛡️ Whitelist Links ({len(chat['whitelist_links'])})",
                callback_data=f"edit_whitelist:{cid}",
            )],
            [InlineKeyboardButton(
                text="📝 Set Custom Footer",
                callback_data=f"edit_footer:{cid}",
            )],
            [InlineKeyboardButton(text="⬅️ Back to Channels", callback_data="my_chats")],
        ]
    )


def cancel_kb(back_callback: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Cancel", callback_data=back_callback)]
        ]
    )
