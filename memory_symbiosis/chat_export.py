"""把手机本地档案写成可读的聊天记录。不上传，也不改档案。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from memory_symbiosis.local_archive import connect
from memory_symbiosis.messages import display_time, phrase

_APP_LABELS = {
    "eve": "EVE",
    "fixture-chat": "虚构测试",
    "fixture-companion": "测试用聊天软件",
}


def app_label(app_id: str) -> str:
    return _APP_LABELS.get(app_id, "其他聊天软件")


SHARE_NOTE = "你自主决定是否向可信 AI 分享，分享前了解隐私与留存规则。请不要公开分享。"
DUPLICATE_ID_REASON = "同一稳定消息编号已经导出过，保留先出现的一条。"


def skip_reason(message_id: str, seen: set[str]) -> str | None:
    """没有稳定编号时保留。正文不参与判断。"""
    if not message_id:
        return None
    if message_id in seen:
        return DUPLICATE_ID_REASON
    seen.add(message_id)
    return None


def export_chat(archive: Path, dest: Path, kind: str, *, app_id: str = "", account_id: str = "", role_id: str = "") -> dict:
    if kind not in {"txt", "md", "json"}:
        raise ValueError("FORMAT")
    if not archive.is_file():
        raise FileNotFoundError("archive")
    dest.parent.mkdir(parents=True, exist_ok=True)
    connection = connect(archive)
    try:
        where = ""
        params: list[str] = []
        if app_id:
            where = "WHERE app_id=? AND account_id=? AND role_id=?"
            params = [app_id, account_id, role_id]
        cursor = connection.execute(
            f"""SELECT app_id, account_id, role_id, role_name, message_id, sender, sent_at, text, image_status
                FROM messages {where}
                ORDER BY app_id, account_id, role_id, sent_at, message_id""",
            params,
        )
        part = dest.with_suffix(dest.suffix + ".part")
        if part.exists():
            part.unlink()
        with part.open("w", encoding="utf-8", newline="\n") as handle:
            messages, skipped_duplicate, reasons = _write(handle, cursor, kind)
        if messages <= 0:
            part.unlink(missing_ok=True)
            raise ValueError("EMPTY")
        part.replace(dest)
    finally:
        connection.close()
    return {
        "messages": messages,
        "bytes": dest.stat().st_size,
        "skipped_noise": 0,
        "skipped_duplicate": skipped_duplicate,
        "skipped_reasons": reasons,
    }


def _write(handle, cursor: sqlite3.Cursor, kind: str) -> tuple[int, int, list[str]]:
    messages = skipped_duplicate = 0
    seen_ids: set[str] = set()
    reasons: list[str] = []
    lane_key = None
    first_lane = True
    first_message = True
    if kind == "json":
        handle.write('{"kind":"memory-symbiosis-chat","rewritten":false,"lanes":[')
    elif kind == "txt":
        handle.write(f"记忆共生聊天记录\n聊天原文没有改写。图片原件不在这个文件里。\n{SHARE_NOTE}\n")
    else:
        handle.write(f"# 记忆共生聊天记录\n\n聊天原文没有改写。图片原件不在这个文件里。\n\n{SHARE_NOTE}\n")
    for row in cursor:
        image = _image(row["image_status"])
        text = row["text"] or ""
        lane_id = "\0".join((row["app_id"], row["account_id"], row["role_id"], row["message_id"] or ""))
        reason = skip_reason(lane_id if row["message_id"] else "", seen_ids)
        if reason:
            skipped_duplicate += 1
            if reason not in reasons:
                reasons.append(reason)
            continue
        current = (row["app_id"], row["account_id"], row["role_id"])
        if current != lane_key:
            if kind == "json" and lane_key is not None:
                handle.write("]}")
            lane_key = current
            _lane_header(handle, row, kind, first_lane)
            first_lane = False
            first_message = True
        _message(handle, row, text, image, kind, first_message)
        first_message = False
        messages += 1
    if kind == "json":
        if lane_key is not None:
            handle.write("]}]")
        else:
            handle.write("]")
        reason_json = json.dumps(reasons, ensure_ascii=False)
        handle.write(
            f',"message_count":{messages},"skipped_noise":0,"skipped_duplicate":{skipped_duplicate},"skipped_reasons":{reason_json}}}'
        )
    elif messages == 0:
        handle.write("\n")
    return messages, skipped_duplicate, reasons


def _lane_header(handle, row, kind: str, first: bool) -> None:
    label = app_label(row["app_id"])
    if kind == "txt":
        handle.write(
            f"\n来源：{label}\n账号：{row['account_id']}\n角色：{row['role_name']}\n"
        )
        return
    if kind == "md":
        handle.write(
            f"\n## {row['role_name']}\n\n- 来源：{label}\n- 账号：{row['account_id']}\n- 角色编号：{row['role_id']}\n"
        )
        return
    if not first:
        handle.write(",")
    handle.write(
        '{"app_id":%s,"app_name":%s,"account_id":%s,"role_id":%s,"role_name":%s,"messages":['
        % (
            _json(row["app_id"]),
            _json(label),
            _json(row["account_id"]),
            _json(row["role_id"]),
            _json(row["role_name"]),
        )
    )


def _message(handle, row, text: str, image: str, kind: str, first: bool) -> None:
    author = "我" if row["sender"] == "me" else (row["role_name"] or "对方")
    shown = display_time(row["sent_at"] or "")
    image_line = phrase("missing_image") if image == "missing" else ""
    if kind == "txt":
        handle.write(f"\n{shown}\n{author}\n{text}\n")
        if image_line:
            handle.write(image_line + "\n")
        if image == "present":
            handle.write("有一张图片。原件不在这个文本里，请到完整备份中查看。\n")
        handle.write(f"原始时间：{row['sent_at']}\n")
        return
    if kind == "md":
        handle.write(f"\n### {shown} · {author}\n\n{text}\n")
        if image_line:
            handle.write(f"\n{image_line}\n")
        if image == "present":
            handle.write("\n有一张图片。原件不在这个文本里，请到完整备份中查看。\n")
        handle.write(f"\n原始时间：`{row['sent_at']}`\n")
        return
    if not first:
        handle.write(",")
    note = phrase("missing_image") if image == "missing" else ""
    if image == "present":
        note = "有一张图片。原件不在这个文本里，请到完整备份中查看。"
    handle.write(
        '{"message_id":%s,"sender":%s,"author":%s,"sent_at":%s,"sent_at_text":%s,"text":%s,"image":%s,"image_note":%s,"source":%s}'
        % (
            _json(row["message_id"]),
            _json(row["sender"] or ""),
            _json(author),
            _json(row["sent_at"] or ""),
            _json(shown),
            _json(text),
            _json(image),
            _json(note),
            _json(app_label(row["app_id"])),
        )
    )


def _image(status: str | None) -> str:
    if status == "missing":
        return "missing"
    if status == "present":
        return "present"
    return "none"


def _json(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)
