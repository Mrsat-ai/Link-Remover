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
                only_forwarded INTEGER DEFAULT 0,
                skip_owner_posts INTEGER DEFAULT 0,
                blacklist_words TEXT DEFAULT '[]',
                whitelist_links TEXT DEFAULT '[]',
                custom_footer TEXT DEFAULT ''
            )
            """
        )
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_stats (
                chat_id INTEGER PRIMARY KEY,
                links_removed INTEGER DEFAULT 0,
                mentions_removed INTEGER DEFAULT 0,
                lines_removed INTEGER DEFAULT 0,
                buttons_removed INTEGER DEFAULT 0,
                nsfw_removed INTEGER DEFAULT 0,
                group_spam_deleted INTEGER DEFAULT 0
            )
            """
        )
        async with db.execute("PRAGMA table_info(chats)") as cursor:
            existing_cols = {row[1] for row in await cursor.fetchall()}
        for col in ("only_forwarded", "skip_owner_posts"):
            if col not in existing_cols:
                await db.execute(f"ALTER TABLE chats ADD COLUMN {col} INTEGER DEFAULT 0")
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
                admin_user_id = excluded.admin_user_id,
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


async def update_chat_title(chat_id: int, new_title: str) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE chats SET title = ? WHERE chat_id = ?",
            (new_title, chat_id),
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
    allowed = {
        "remove_links",
        "remove_mentions",
        "remove_buttons",
        "remove_nsfw",
        "only_forwarded",
        "skip_owner_posts",
    }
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


async def increment_stats(
    chat_id: int,
    links: int = 0,
    mentions: int = 0,
    lines: int = 0,
    buttons: int = 0,
    nsfw: int = 0,
    group_spam: int = 0,
) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO chat_stats (
                chat_id, links_removed, mentions_removed, lines_removed,
                buttons_removed, nsfw_removed, group_spam_deleted
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                links_removed = links_removed + excluded.links_removed,
                mentions_removed = mentions_removed + excluded.mentions_removed,
                lines_removed = lines_removed + excluded.lines_removed,
                buttons_removed = buttons_removed + excluded.buttons_removed,
                nsfw_removed = nsfw_removed + excluded.nsfw_removed,
                group_spam_deleted = group_spam_deleted + excluded.group_spam_deleted
            """,
            (chat_id, links, mentions, lines, buttons, nsfw, group_spam),
        )
        await db.commit()


async def get_all_active_chats_with_stats() -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT
                c.chat_id,
                c.title,
                c.chat_type,
                c.admin_user_id,
                COALESCE(s.links_removed, 0) AS links_removed,
                COALESCE(s.mentions_removed, 0) AS mentions_removed,
                COALESCE(s.lines_removed, 0) AS lines_removed,
                COALESCE(s.buttons_removed, 0) AS buttons_removed,
                COALESCE(s.nsfw_removed, 0) AS nsfw_removed,
                COALESCE(s.group_spam_deleted, 0) AS group_spam_deleted
            FROM chats c
            LEFT JOIN chat_stats s ON c.chat_id = s.chat_id
            WHERE c.is_active = 1
            """
        ) as cursor:
            return [dict(row) for row in await cursor.fetchall()]


async def get_admin_chats_with_stats(admin_user_id: int) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """
            SELECT
                c.chat_id,
                c.title,
                c.chat_type,
                c.admin_user_id,
                COALESCE(s.links_removed, 0) AS links_removed,
                COALESCE(s.mentions_removed, 0) AS mentions_removed,
                COALESCE(s.lines_removed, 0) AS lines_removed,
                COALESCE(s.buttons_removed, 0) AS buttons_removed,
                COALESCE(s.nsfw_removed, 0) AS nsfw_removed,
                COALESCE(s.group_spam_deleted, 0) AS group_spam_deleted
            FROM chats c
            LEFT JOIN chat_stats s ON c.chat_id = s.chat_id
            WHERE c.is_active = 1 AND c.admin_user_id = ?
            """,
            (admin_user_id,),
        ) as cursor:
            return [dict(row) for row in await cursor.fetchall()]


async def reset_chat_stats(chat_id: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO chat_stats (
                chat_id, links_removed, mentions_removed, lines_removed,
                buttons_removed, nsfw_removed, group_spam_deleted
            )
            VALUES (?, 0, 0, 0, 0, 0, 0)
            ON CONFLICT(chat_id) DO UPDATE SET
                links_removed = 0,
                mentions_removed = 0,
                lines_removed = 0,
                buttons_removed = 0,
                nsfw_removed = 0,
                group_spam_deleted = 0
            """,
            (chat_id,),
        )
        await db.commit()
