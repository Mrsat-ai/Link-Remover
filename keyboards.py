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
            [
                InlineKeyboardButton(text="➕ Add Channel", url=channel_url),
                InlineKeyboardButton(text="➕ Add Group", url=group_url),
            ],
            [
                InlineKeyboardButton(text="⚙️ My Chats", callback_data="my_chats"),
                InlineKeyboardButton(text="📊 Report", callback_data="report_all"),
            ],
            [
                InlineKeyboardButton(text="🧪 Test Cleaner", callback_data="test_cleaner"),
            ],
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
    on = "✅"
    off = "❌"

    rows = [
        [
            InlineKeyboardButton(
                text=f"🔗 Links {on if chat['remove_links'] else off}",
                callback_data=f"toggle:{cid}:remove_links",
            ),
            InlineKeyboardButton(
                text=f"🏷️ @Tags {on if chat['remove_mentions'] else off}",
                callback_data=f"toggle:{cid}:remove_mentions",
            ),
        ],
        [
            InlineKeyboardButton(
                text=f"🔘 Buttons {on if chat['remove_buttons'] else off}",
                callback_data=f"toggle:{cid}:remove_buttons",
            ),
            InlineKeyboardButton(
                text=f"🔞 18+ Block {on if chat['remove_nsfw'] else off}",
                callback_data=f"toggle:{cid}:remove_nsfw",
            ),
        ],
    ]

    if chat["chat_type"] == "channel":
        rows.append([
            InlineKeyboardButton(
                text=f"↪️ Fwd Only {on if chat.get('only_forwarded') else off}",
                callback_data=f"toggle:{cid}:only_forwarded",
            ),
            InlineKeyboardButton(
                text=f"👑 Owner Safe {on if chat.get('skip_owner_posts') else off}",
                callback_data=f"toggle:{cid}:skip_owner_posts",
            ),
        ])

    rows.extend([
        [
            InlineKeyboardButton(
                text=f"✂️ Bad Words ({len(chat['blacklist_words'])})",
                callback_data=f"edit_blacklist:{cid}",
            ),
            InlineKeyboardButton(
                text=f"🛡️ Safe Links ({len(chat['whitelist_links'])})",
                callback_data=f"edit_whitelist:{cid}",
            ),
        ],
        [
            InlineKeyboardButton(
                text="📝 Footer",
                callback_data=f"edit_footer:{cid}",
            ),
            InlineKeyboardButton(
                text="📊 Report",
                callback_data=f"report_chat:{cid}",
            ),
        ],
        [
            InlineKeyboardButton(text="⬅️ Back", callback_data="my_chats"),
            InlineKeyboardButton(text="🏠 Home", callback_data="home"),
        ],
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def back_kb(back_callback: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⬅️ Back", callback_data=back_callback),
                InlineKeyboardButton(text="🏠 Home", callback_data="home"),
            ]
        ]
    )


def cancel_kb(back_callback: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Cancel", callback_data=back_callback)]
        ]
    )
