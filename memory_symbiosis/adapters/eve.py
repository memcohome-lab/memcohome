"""EVE 适配器。

只在本文件里认识 EVE 的包名、版本和 OpenIM 库结构。
其他产品的版本号不在这里做判断。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from memory_symbiosis.adapters.base import SourceAdapter
from memory_symbiosis.messages import phrase
from memory_symbiosis.model import Lane, MemoryMessage, Probe
from memory_symbiosis.phone_progress import message_id, parse_content
from memory_symbiosis.snapshot import SnapshotError, capture_sqlite

# 来自已核对的冷快照采集合同：versionCode:versionName。不是记忆共生自己的版本。
SUPPORTED_EVE = {
    (1655, "1.6.2"),
    (1704, "1.7.1"),
    (1737, "1.7.2"),
    (1780, "1.8.0"),
}
PACKAGE_NAME = "com.tyrell.eve"
FORMAT_SIGNATURE = "eve-openim-chat-logs-v1"
REQUIRED_MESSAGE_COLUMNS = {
    "client_msg_id", "server_msg_id", "send_id", "recv_id", "content", "send_time",
}


def _safe_conversation_id(conversation_id: str) -> bool:
    return bool(conversation_id) and all(part.isalnum() or part in {"_", "-"} for part in conversation_id)


def _read_messages(connection: sqlite3.Connection, account: str, conversation_id: str, *, strict: bool) -> list[MemoryMessage] | None:
    table = f"chat_logs_{conversation_id}"
    info = list(connection.execute(f"PRAGMA table_info('{table}')"))
    if not info or not REQUIRED_MESSAGE_COLUMNS <= {row[1] for row in info}:
        if strict:
            raise sqlite3.Error("EVE_SCHEMA")
        return None
    rows = connection.execute(
        f'''SELECT client_msg_id, server_msg_id, send_id, recv_id, content, send_time
            FROM "{table}" ORDER BY rowid'''
    )
    messages = []
    for client, server, send_id, recv_id, content, send_time in rows:
        if not client and not server:
            continue
        text, image_status = _text_and_image(content)
        sender = "me" if str(send_id) == account else "companion"
        messages.append(MemoryMessage(
            message_id=_stable_id(account, conversation_id, client, server),
            sender=sender,
            sent_at=str(send_time),
            text=text,
            image_status=image_status,
        ))
    return messages


def _stable_id(account: str, conversation: str, client: str | None, server: str | None) -> str:
    return message_id(account, conversation, client, server)


def _text_and_image(content: str | None) -> tuple[str, str]:
    return parse_content(content)


class EveAdapter(SourceAdapter):
    app_id = "eve"
    display_name = "EVE"
    adapter_version = "0.1.0"
    format_signature = FORMAT_SIGNATURE

    def probe(self, root: Path, *, process_running: bool, version_name: str, version_code: int) -> Probe:
        if (version_code, version_name) not in SUPPORTED_EVE:
            return Probe("paused_format", "paused_format", detail=phrase("paused_format"))
        databases = sorted((root / "app_flutter" / "prod").glob("OpenIM_v3_*.db"))
        databases = [item for item in databases if item.is_file() and item.suffix == ".db"]
        if len(databases) != 1:
            return Probe("snapshot_failed", "snapshot_failed", detail=phrase("snapshot_failed"))
        account = databases[0].stem.removeprefix("OpenIM_v3_")
        if not account.isdigit():
            return Probe("paused_format", "paused_format", detail=phrase("paused_format"))
        try:
            captured = capture_sqlite(
                databases[0],
                root / ".snapshot" / account,
                process_running=process_running,
            )
        except SnapshotError as error:
            code = "need_close" if error.code == "SOURCE_STILL_OPEN" else "snapshot_failed"
            status = "paused" if code == "need_close" else "snapshot_failed"
            return Probe(status, code, detail=phrase(code))
        try:
            lanes = self._read(captured.db_path, account)
        except sqlite3.Error:
            return Probe("paused_format", "paused_format", detail=phrase("paused_format"))
        return Probe(
            status="ok",
            user_code="working",
            format_signature=self.format_signature,
            adapter_version=self.adapter_version,
            source_version_name=version_name,
            source_version_code=version_code,
            db_format=FORMAT_SIGNATURE,
            lanes=lanes,
        )

    def _read(self, db_path: Path, account: str) -> list[tuple[Lane, list[MemoryMessage]]]:
        connection = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        try:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(local_conversations)")}
            if not {"conversation_id", "show_name"} <= columns:
                raise sqlite3.Error("EVE_SCHEMA")
            conversations = list(connection.execute(
                "SELECT conversation_id, show_name FROM local_conversations ORDER BY conversation_id"
            ))
            lanes = []
            seen: set[str] = set()
            for conversation_id, show_name in conversations:
                if not _safe_conversation_id(conversation_id):
                    continue
                seen.add(conversation_id)
                lanes.append((
                    Lane(self.app_id, account, conversation_id, show_name or conversation_id),
                    _read_messages(connection, account, conversation_id, strict=True),
                ))
            orphans = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'chat_logs_%' ORDER BY name"
            )
            for (table_name,) in orphans:
                conversation_id = table_name[len("chat_logs_"):]
                if conversation_id in seen or not _safe_conversation_id(conversation_id):
                    continue
                try:
                    messages = _read_messages(connection, account, conversation_id, strict=False)
                except sqlite3.Error:
                    continue
                if messages is None:
                    continue
                lanes.append((
                    Lane(self.app_id, account, conversation_id, conversation_id),
                    messages,
                ))
            return lanes
        finally:
            connection.close()
