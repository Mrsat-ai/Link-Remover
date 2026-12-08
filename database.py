import json
import aiosqlite

DB_PATH = "cleaner_bot.db"


async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS chats (
                chat_id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                chat_type TEXT NOT NULL,
                admin_user_id INTEGER NOT NULL,
                can_edit_messages INTEGER DEFAULT 0,
                can_delete_messages INTEGER DEFAULT 0,
                can_post_messages INTEGER DEFAULT 0,
                can_restrict_members INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1,
                remove_links INTEGER DEFAULT 1,
                remove_mentions INTEGER DEFAULT 1,
                remove_buttons INTEGER DEFAULT 1,
                remove_nsfw INTEGER DEFAULT 1,
                blacklist_words TEXT DEFAULT '[]',
                whitelist_links TEXT DEFAULT '[]',
                custom_footer TEXT DEFAULT ''
            )
            """
        )
        await db.commit()


async def upsert_chat_permissions(
    chat_id: int,
    title: str,
    chat_type: str,
    admin_user_id: int,
    can_edit: bool,
    can_delete: bool,
    can_post: bool,
    can_restrict: bool,
    is_active: bool = True,
) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO chats (
                chat_id, title, chat_type, admin_user_id,
                can_edit_messages, can_delete_messages,
                can_post_messages, can_restrict_members, is_active
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                title = excluded.title,
                chat_type = excluded.chat_type,
                can_edit_messages = excluded.can_edit_messages,
                can_delete_messages = excluded.can_delete_messages,
                can_post_messages = excluded.can_post_messages,
                can_restrict_members = excluded.can_restrict_members,
                is_active = excluded.is_active
            """,
            (
                chat_id,
                title,
                chat_type,
                admin_user_id,
                int(can_edit),
                int(can_delete),
                int(can_post),
                int(can_restrict),
                int(is_active),
            ),
        )
        await db.commit()


async def mark_chat_inactive(chat_id: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE chats SET is_active = 0 WHERE chat_id = ?",
            (chat_id,),
        )
        await db.commit()


async def get_chat(chat_id: int) -> dict | None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM chats WHERE chat_id = ?", (chat_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            data = dict(row)
            data["blacklist_words"] = json.loads(data["blacklist_words"])
            data["whitelist_links"] = json.loads(data["whitelist_links"])
            return data


async def get_admin_chats(admin_user_id: int) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM chats WHERE admin_user_id = ? AND is_active = 1",
            (admin_user_id,),
        ) as cursor:
            rows = await cursor.fetchall()
            results = []
            for row in rows:
                data = dict(row)
                data["blacklist_words"] = json.loads(data["blacklist_words"])
                data["whitelist_links"] = json.loads(data["whitelist_links"])
                results.append(data)
            return results


async def toggle_setting(chat_id: int, field: str) -> bool:
    allowed = {"remove_links", "remove_mentions", "remove_buttons", "remove_nsfw"}
    if field not in allowed:
        raise ValueError("Invalid setting field")

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            f"SELECT {field} FROM chats WHERE chat_id = ?", (chat_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return False
            new_val = 0 if row[0] else 1
        await db.execute(
            f"UPDATE chats SET {field} = ? WHERE chat_id = ?",
            (new_val, chat_id),
        )
        await db.commit()
        return bool(new_val)


async def update_json_list(chat_id: int, field: str, items: list[str]) -> None:
    if field not in {"blacklist_words", "whitelist_links"}:
        raise ValueError("Invalid list field")
    clean_items = list(dict.fromkeys(x.strip() for x in items if x.strip()))
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            f"UPDATE chats SET {field} = ? WHERE chat_id = ?",
            (json.dumps(clean_items), chat_id),
        )
        await db.commit()


async def update_footer(chat_id: int, footer: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE chats SET custom_footer = ? WHERE chat_id = ?",
            (footer.strip(), chat_id),
        )
        await db.commit()
