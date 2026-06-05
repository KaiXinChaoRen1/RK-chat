from __future__ import annotations

import sqlite3
import json
from pathlib import Path

from .models import Conversation, Message, ProviderConfig

# 新对话的占位标题。第一条用户消息会据此判断是否需要自动改名，
# 所以创建对话、判断、兜底必须共用这一个常量，不能各写各的字面量。
NEW_CHAT_TITLE = "新对话"


class DB:
    def __init__(self, path: str | Path = "data/chat.db") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row

    def init(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                archived INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY,
                conversation_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                provider TEXT,
                model TEXT,
                input_tokens INTEGER,
                output_tokens INTEGER,
                created_at TEXT NOT NULL,
                FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_messages_conversation_id_id
            ON messages(conversation_id, id);
            """
        )
        # 老库建表时没有 archived 列，这里补一次。新库的建表语句已含该列，
        # PRAGMA 能查到就跳过，避免重复 ALTER 报错。
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(conversations)")}
        if "archived" not in columns:
            self.conn.execute(
                "ALTER TABLE conversations ADD COLUMN archived INTEGER NOT NULL DEFAULT 0"
            )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def ensure_default_conversation(self, provider: str, model: str) -> Conversation:
        conversations = self.list_conversations()
        if conversations:
            return conversations[0]
        conversation_id = self.create_conversation(NEW_CHAT_TITLE, provider, model)
        conversation = self.get_conversation(conversation_id)
        if conversation is None:
            raise RuntimeError("Failed to create default conversation.")
        return conversation

    def create_conversation(self, title: str, provider: str, model: str) -> int:
        row = self.conn.execute("SELECT datetime('now') AS now").fetchone()
        now = str(row["now"])
        cursor = self.conn.execute(
            """
            INSERT INTO conversations (title, provider, model, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (title, provider, model, now, now),
        )
        self.conn.commit()
        return int(cursor.lastrowid)

    def list_conversations(self, archived: bool = False) -> list[Conversation]:
        """默认只列活动对话；传 archived=True 才列归档区里的对话。"""
        rows = self.conn.execute(
            """
            SELECT id, title, provider, model, created_at, updated_at, archived
            FROM conversations
            WHERE archived = ?
            ORDER BY updated_at DESC, id DESC
            """,
            (1 if archived else 0,),
        ).fetchall()
        return [self._conversation_from_row(row) for row in rows]

    def get_conversation(self, conversation_id: int) -> Conversation | None:
        row = self.conn.execute(
            """
            SELECT id, title, provider, model, created_at, updated_at, archived
            FROM conversations
            WHERE id = ?
            """,
            (conversation_id,),
        ).fetchone()
        return self._conversation_from_row(row) if row else None

    def set_conversation_archived(self, conversation_id: int, archived: bool) -> None:
        """归档 / 取消归档某个对话。归档后它从活动列表消失，只在归档区出现。"""
        self.conn.execute(
            "UPDATE conversations SET archived = ? WHERE id = ?",
            (1 if archived else 0, conversation_id),
        )
        self.conn.commit()

    def update_conversation_model(
        self, conversation_id: int, provider: str, model: str
    ) -> None:
        """切换某个对话使用的 provider 与 model。聊天中途选择模型时调用。"""
        now_row = self.conn.execute("SELECT datetime('now') AS now").fetchone()
        self.conn.execute(
            "UPDATE conversations SET provider = ?, model = ?, updated_at = ? WHERE id = ?",
            (provider, model, str(now_row["now"]), conversation_id),
        )
        self.conn.commit()

    def list_messages(self, conversation_id: int) -> list[Message]:
        rows = self.conn.execute(
            """
            SELECT id, conversation_id, role, content, provider, model, input_tokens,
                   output_tokens, created_at
            FROM messages
            WHERE conversation_id = ?
            ORDER BY id ASC
            """,
            (conversation_id,),
        ).fetchall()
        return [self._message_from_row(row) for row in rows]

    def recent_messages(self, conversation_id: int, limit: int) -> list[Message]:
        rows = self.conn.execute(
            """
            SELECT id, conversation_id, role, content, provider, model, input_tokens,
                   output_tokens, created_at
            FROM messages
            WHERE conversation_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (conversation_id, limit),
        ).fetchall()
        return [self._message_from_row(row) for row in reversed(rows)]

    def add_message(
        self,
        conversation_id: int,
        role: str,
        content: str,
        provider: str | None = None,
        model: str | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
    ) -> int:
        row = self.conn.execute("SELECT datetime('now') AS now").fetchone()
        now = str(row["now"])
        cursor = self.conn.execute(
            """
            INSERT INTO messages (
                conversation_id, role, content, provider, model, input_tokens,
                output_tokens, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (conversation_id, role, content, provider, model, input_tokens, output_tokens, now),
        )
        self.conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now, conversation_id),
        )
        if role == "user":
            self._rename_from_first_user_message(conversation_id, content)
        self.conn.commit()
        return int(cursor.lastrowid)

    def last_message(self, conversation_id: int) -> Message | None:
        row = self.conn.execute(
            """
            SELECT id, conversation_id, role, content, provider, model, input_tokens,
                   output_tokens, created_at
            FROM messages
            WHERE conversation_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (conversation_id,),
        ).fetchone()
        return self._message_from_row(row) if row else None

    def delete_message(self, message_id: int) -> None:
        row = self.conn.execute(
            "SELECT conversation_id FROM messages WHERE id = ?",
            (message_id,),
        ).fetchone()
        if row is None:
            return
        conversation_id = int(row["conversation_id"])
        self.conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
        now_row = self.conn.execute("SELECT datetime('now') AS now").fetchone()
        self.conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (str(now_row["now"]), conversation_id),
        )
        self.conn.commit()

    def save_provider(self, provider: ProviderConfig) -> None:
        payload = {
            "name": provider.name,
            "type": provider.type,
            "base_url": provider.base_url,
            "api_key": provider.api_key,
            "default_model": provider.default_model,
            "models": list(provider.models),
        }
        self.conn.execute(
            """
            INSERT INTO settings (key, value)
            VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (f"provider.{provider.name}", json.dumps(payload)),
        )
        self.conn.commit()

    def list_saved_providers(self) -> list[ProviderConfig]:
        rows = self.conn.execute(
            """
            SELECT key, value
            FROM settings
            WHERE key LIKE 'provider.%'
            ORDER BY key ASC
            """
        ).fetchall()
        providers: list[ProviderConfig] = []
        for row in rows:
            try:
                data = json.loads(str(row["value"]))
                providers.append(
                    ProviderConfig(
                        name=str(data["name"]),
                        type="openai_compatible",
                        base_url=str(data["base_url"]).rstrip("/"),
                        api_key_env="",
                        api_key=str(data["api_key"]),
                        default_model=str(data["default_model"]),
                        models=tuple(str(model) for model in data.get("models", [])),
                    )
                )
            except (KeyError, TypeError, json.JSONDecodeError):
                continue
        return providers

    def _rename_from_first_user_message(self, conversation_id: int, content: str) -> None:
        row = self.conn.execute(
            """
            SELECT title FROM conversations
            WHERE id = ?
            """,
            (conversation_id,),
        ).fetchone()
        if row is None or row["title"] != NEW_CHAT_TITLE:
            return
        count_row = self.conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM messages
            WHERE conversation_id = ? AND role = 'user'
            """,
            (conversation_id,),
        ).fetchone()
        if int(count_row["count"]) != 1:
            return
        title = _compact_title(content)
        self.conn.execute(
            "UPDATE conversations SET title = ? WHERE id = ?",
            (title, conversation_id),
        )

    @staticmethod
    def _conversation_from_row(row: sqlite3.Row) -> Conversation:
        return Conversation(
            id=int(row["id"]),
            title=str(row["title"]),
            provider=str(row["provider"]),
            model=str(row["model"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            archived=bool(row["archived"]),
        )

    @staticmethod
    def _message_from_row(row: sqlite3.Row) -> Message:
        return Message(
            id=int(row["id"]),
            conversation_id=int(row["conversation_id"]),
            role=str(row["role"]),
            content=str(row["content"]),
            provider=row["provider"],
            model=row["model"],
            input_tokens=row["input_tokens"],
            output_tokens=row["output_tokens"],
            created_at=str(row["created_at"]),
        )


def _compact_title(content: str) -> str:
    title = " ".join(content.split())
    if not title:
        return NEW_CHAT_TITLE
    return title[:30]
