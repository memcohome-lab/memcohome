"""手机进度与消息协议。

进度按档案身份、来源软件、账号、角色分开。地址只用来找到服务器。档案身份由服务器生成，不写入连接口令。
旧版进度没有保存位置，会原样留在 legacy，不套用到任何服务器。
只有回执里的消息编号与本次发送完全对上，才整路推进。
部分确认只记下已经点名的消息。失败和丢回执不改进度。
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from urllib.parse import urlparse

from memory_symbiosis.model import MemoryMessage, sha256_bytes

IMAGE_KEYS = {"sourcePicture", "bigPicture", "snapshotPicture"}
MAX_SNAPSHOT_BYTES = 512 * 1024 * 1024


def message_id(account: str, conversation: str, client: str | None, server: str | None) -> str:
    raw = json.dumps([account, conversation, client or "", server or ""], ensure_ascii=False, separators=(",", ":"))
    return sha256_bytes(raw.encode("utf-8"))


def _text_at(tree: dict, path: tuple[str, ...]) -> str | None:
    node: object = tree
    for part in path:
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, str) else None


def _has_image(node: object) -> bool:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in IMAGE_KEYS and isinstance(value, (dict, list)):
                return True
            if _has_image(value):
                return True
    elif isinstance(node, list):
        return any(_has_image(item) for item in node)
    return False


def parse_content(content: str | None) -> tuple[str, str]:
    """返回正文和图片状态。拿不到原件时只标 missing，不会标成 present。"""
    if not content:
        return "", "none"
    try:
        tree = json.loads(content)
    except json.JSONDecodeError:
        return content, "none"
    if not isinstance(tree, dict):
        return content, "none"
    text = _find_text(tree, 0)
    return text, "missing" if _has_image(tree) else "none"


def _find_text(tree: dict, depth: int) -> str:
    for path in (
        ("textElem", "content"),
        ("data", "content"),
        ("data", "data", "content"),
        ("content",),
    ):
        found = _text_at(tree, path)
        if found:
            return found
    if depth >= 3:
        return ""
    nested = tree.get("data")
    if isinstance(nested, str) and nested.startswith("{"):
        try:
            inner = json.loads(nested)
        except json.JSONDecodeError:
            inner = None
        if isinstance(inner, dict):
            again = _find_text(inner, depth + 1)
            if again:
                return again
    return ""


def fingerprint(message_id_value: str, sender: str, sent_at: str, text: str, image_status: str,
                image_bytes: bytes | None = None, deleted: bool = False) -> str:
    return MemoryMessage(
        message_id=message_id_value,
        sender=sender,
        sent_at=sent_at,
        text=text,
        image_status=image_status,
        image_bytes=image_bytes,
        deleted=deleted,
    ).fingerprint()


def changes(saved: dict[str, str], messages: list[dict]) -> list[dict]:
    pending = []
    for message in messages:
        if saved.get(message["message_id"]) != message["fingerprint"]:
            pending.append(message)
    return pending


def commit(saved: dict[str, str], pending: dict[str, str], receipt: dict | None) -> tuple[dict, str]:
    if not receipt or receipt.get("ok") is not True:
        return dict(saved), "failed"
    acked = receipt.get("acked_ids")
    if not isinstance(acked, list) or any(not isinstance(item, str) for item in acked):
        return dict(saved), "failed"
    if len(acked) != len(set(acked)) or not set(acked) <= set(pending):
        return dict(saved), "failed"
    updated = dict(saved)
    for item in acked:
        updated[item] = pending[item]
    if set(acked) == set(pending):
        return updated, "ok"
    return updated, "partial"


def transport_allowed(url: str) -> bool:
    parsed = urlparse(url.strip())
    if parsed.username or parsed.password or parsed.scheme not in {"https", "http"}:
        return False
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and host:
        return True
    return parsed.scheme == "http" and host in {"127.0.0.1", "localhost", "::1"}


def enough_space(available: int, needed: int) -> bool:
    return available >= needed + 8 * 1024 * 1024


def next_page(offset: int, raw_count: int, page_size: int) -> tuple[int, bool]:
    """用数据库实际读到的行数推进。缺编号的行也占位置，不能把后面的有效记录截掉。"""
    if raw_count <= 0:
        return offset, False
    return offset + raw_count, raw_count >= page_size


def missing_stable_id(client: str | None, server: str | None) -> bool:
    return not client and not server


BATCH_COUNT = 80
BATCH_BYTES = 200 * 1024


class ProgressError(Exception):
    pass


def message_json(message: dict) -> str:
    return json.dumps(message, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def batches(messages, max_count: int = BATCH_COUNT, max_bytes: int = BATCH_BYTES):
    """按条数和字节分成多批。单条超限时单独成批，避免整段历史一次上传。"""
    current: list = []
    size = 2
    for message in messages:
        encoded = len(message_json(message).encode("utf-8"))
        extra = encoded if not current else encoded + 1
        if current and (len(current) >= max_count or size + extra > max_bytes):
            yield current
            current = []
            size = 2
            extra = encoded
        current.append(message)
        size += extra
    if current:
        yield current


def advance_batches(saved: dict[str, str], pending: list[dict], post, persist) -> tuple[dict[str, str], str]:
    """每批收到回执后立刻记下这一批。后面的批次失败时，不退回已经确认的进度。"""
    current = dict(saved)
    for batch in batches(pending):
        pending_map = {item["message_id"]: item["fingerprint"] for item in batch}
        try:
            receipt = post(batch)
        except OSError:
            persist(current)
            return current, "failed"
        current, status = commit(current, pending_map, receipt)
        persist(current)
        if status != "ok":
            return current, status
    return current, "ok"


def _read_document(path: Path) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
    if not path.is_file():
        raise ProgressError("missing")
    try:
        root = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ProgressError("bad") from exc
    lanes = root.get("lanes") if isinstance(root, dict) else None
    if not isinstance(lanes, dict):
        raise ProgressError("bad")
    parsed: dict[str, dict[str, str]] = {}
    for key, value in lanes.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            raise ProgressError("bad")
        lane: dict[str, str] = {}
        for message_id_value, fingerprint_value in value.items():
            if not isinstance(message_id_value, str) or not isinstance(fingerprint_value, str):
                raise ProgressError("bad")
            lane[message_id_value] = fingerprint_value
        parsed[key] = lane
    anomalies = root.get("anomalies", {}) if isinstance(root, dict) else None
    if not isinstance(anomalies, dict):
        raise ProgressError("bad")
    parsed_anomalies: dict[str, dict[str, str]] = {}
    for key, value in anomalies.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            raise ProgressError("bad")
        item: dict[str, str] = {}
        for row_key, reason in value.items():
            if not isinstance(row_key, str) or not isinstance(reason, str):
                raise ProgressError("bad")
            item[row_key] = reason
        parsed_anomalies[key] = item
    return parsed, parsed_anomalies


def _read_lanes(path: Path) -> dict[str, dict[str, str]]:
    return _read_document(path)[0]


def save_progress(path: Path, lanes: dict[str, dict[str, str]], keep_backup: bool = True,
                  anomalies: dict[str, dict[str, str]] | None = None) -> None:
    """先写临时文件并刷盘，再用替换换上正式文件。不先删除正在使用的进度。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    if anomalies is None and path.is_file():
        try:
            anomalies = _read_document(path)[1]
        except ProgressError:
            anomalies = {}
    payload = json.dumps(
        {"lanes": lanes, "anomalies": anomalies or {}},
        ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    if keep_backup and path.exists():
        try:
            _read_lanes(path)
        except ProgressError:
            pass
        else:
            backup = path.with_name(path.name + ".bak")
            backup_tmp = path.with_name(path.name + ".bak.tmp")
            with path.open("rb") as source, backup_tmp.open("wb") as handle:
                shutil.copyfileobj(source, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(backup_tmp, backup)
    os.replace(temporary, path)


def load_progress(path: Path) -> tuple[dict[str, dict[str, str]] | None, str]:
    """进度损坏时返回 None，不能当成从未同步。能用的备份会装回去。"""
    backup = path.with_name(path.name + ".bak")
    if not path.exists() and not backup.exists():
        return {}, "empty"
    try:
        return _read_lanes(path), "ok"
    except ProgressError:
        pass
    try:
        lanes, anomalies = _read_document(backup)
    except ProgressError:
        return None, "corrupt"
    save_progress(path, lanes, keep_backup=False, anomalies=anomalies)
    return lanes, "restored"


def load_anomalies(path: Path) -> dict[str, dict[str, str]]:
    if not path.is_file():
        return {}
    try:
        return _read_document(path)[1]
    except ProgressError:
        return {}


def user_result(status: str, new_count: int, updated_count: int, missing_images: bool, anomaly_count: int = 0,
                fresh_place: bool = False) -> str:
    if status == "failed":
        text = "这次没有保存成功。已经保存的回忆还在，可以再点一次同步。"
    elif status == "partial":
        text = "这次只保存了一部分。请再点一次同步。"
    elif status == "paused_progress":
        text = "同步进度损坏，已暂停。已经保存的回忆还在。请不要卸载，也不要清除数据。"
    elif status == "network":
        text = "网络没有连上。已经保存的回忆还在，可以再点一次同步。"
    elif status == "server":
        text = "服务器没有接受这次保存。已经保存的回忆还在，可以再点一次同步。"
    elif status == "parse":
        text = "服务器返回的内容无法识别。已经保存的回忆还在，可以再点一次同步。"
    elif status == "space":
        text = "手机空间不够，这次先暂停。已经保存的回忆还在。"
    elif status == "timeout":
        text = "读取超时，已暂停。已经保存的回忆还在。"
    elif new_count:
        text = f"今天新增 {new_count} 条，已成功保存。"
    elif updated_count:
        text = f"有 {updated_count} 条聊天后来改过，已经更新。"
    else:
        text = "没有新的聊天。已经保存过的不会重复。"
    if fresh_place and status in {"ok", "partial"}:
        text = "这是一个新的保存位置。旧的进度还在，这次会把已经读到的聊天重新完整保存。" + text
    if missing_images and status == "ok":
        text += "有的图片当时没有保存下来。"
    if anomaly_count:
        text += f"有 {anomaly_count} 条聊天没有稳定编号，没有保存。"
    return text


def server_origin(url: str) -> str:
    """规范化保存位置。默认端口会写明，查询参数和连接口令都不进入结果。"""
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or parsed.username or parsed.password:
        raise ProgressError("bad-server")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ProgressError("bad-server")
    try:
        explicit = parsed.port
    except ValueError as exc:
        raise ProgressError("bad-server") from exc
    port = explicit if explicit is not None else (443 if scheme == "https" else 80)
    path = parsed.path or ""
    if path == "/":
        path = ""
    elif path.endswith("/"):
        path = path.rstrip("/")
    host_part = f"[{host}]" if ":" in host else host
    return f"{scheme}://{host_part}:{port}{path}"


def server_identity(url: str) -> str:
    return sha256_bytes(server_origin(url).encode("utf-8"))


class Destination:
    def __init__(self, origin: str, lanes: dict[str, dict[str, str]],
                 anomalies: dict[str, dict[str, str]] | None = None, archive_id: str = "",
                 receipts: list[dict] | None = None) -> None:
        self.origin = origin
        self.lanes = lanes
        self.anomalies = anomalies or {}
        self.archive_id = archive_id
        self.receipts = receipts or []


def credential_ok(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def reconcile_receipts(lanes: dict[str, dict[str, str]], receipts: list[dict], present: set[str] | list[str]):
    """丢失的批次回执以及它之后的回执都撤销。更早的指纹会留住，没有回执的旧进度不动。"""
    if not receipts:
        return lanes, receipts, 0
    found = set(present)
    kept: list[dict] = []
    dropped: list[dict] = []
    gap = False
    for item in receipts:
        if not gap and item["id"] in found:
            kept.append(item)
        else:
            gap = True
            dropped.append(item)
    if not dropped:
        return lanes, receipts, 0
    updated = {key: dict(values) for key, values in lanes.items()}
    removed: set[tuple[str, str]] = set()
    for item in reversed(dropped):
        lane = updated.get(item["lane"])
        if lane is None:
            continue
        for message_id_value, fingerprint_value in item["items"].items():
            if lane.get(message_id_value) == fingerprint_value:
                lane.pop(message_id_value, None)
                removed.add((item["lane"], message_id_value))
    for item in kept:
        lane = updated.setdefault(item["lane"], {})
        for message_id_value, fingerprint_value in item["items"].items():
            if (item["lane"], message_id_value) in removed:
                lane[message_id_value] = fingerprint_value
    return updated, kept, sum(len(item["items"]) for item in dropped)


class Book:
    def __init__(self, legacy_lanes: dict[str, dict[str, str]],
                 legacy_anomalies: dict[str, dict[str, str]],
                 servers: dict[str, Destination]) -> None:
        self.legacy_lanes = legacy_lanes
        self.legacy_anomalies = legacy_anomalies
        self.servers = servers


def _parse_receipts(value: object) -> list[dict]:
    if not isinstance(value, list):
        raise ProgressError("bad")
    parsed: list[dict] = []
    for item in value:
        if not isinstance(item, dict):
            raise ProgressError("bad")
        receipt_id = item.get("id")
        lane = item.get("lane")
        recorded = item.get("items")
        if not credential_ok(receipt_id) or not isinstance(lane, str) or not isinstance(recorded, dict):
            raise ProgressError("bad")
        pairs: dict[str, str] = {}
        for message_id_value, fingerprint_value in recorded.items():
            if not isinstance(message_id_value, str) or not isinstance(fingerprint_value, str):
                raise ProgressError("bad")
            pairs[message_id_value] = fingerprint_value
        parsed.append({"id": receipt_id, "lane": lane, "items": pairs})
    return parsed


def _parse_string_map(value: object) -> dict[str, dict[str, str]]:
    if not isinstance(value, dict):
        raise ProgressError("bad")
    parsed: dict[str, dict[str, str]] = {}
    for key, lane in value.items():
        if not isinstance(key, str) or not isinstance(lane, dict):
            raise ProgressError("bad")
        item: dict[str, str] = {}
        for row_key, row_value in lane.items():
            if not isinstance(row_key, str) or not isinstance(row_value, str):
                raise ProgressError("bad")
            item[row_key] = row_value
        parsed[key] = item
    return parsed


def _read_book(path: Path) -> tuple[Book, str]:
    if not path.is_file():
        raise ProgressError("missing")
    try:
        root = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ProgressError("bad") from exc
    if not isinstance(root, dict):
        raise ProgressError("bad")
    if root.get("version") == 2:
        legacy = root.get("legacy", {})
        if not isinstance(legacy, dict):
            raise ProgressError("bad")
        servers_raw = root.get("servers")
        if not isinstance(servers_raw, dict):
            raise ProgressError("bad")
        servers: dict[str, Destination] = {}
        for identity, item in servers_raw.items():
            if not isinstance(identity, str) or not isinstance(item, dict):
                raise ProgressError("bad")
            origin = item.get("origin")
            if not isinstance(origin, str) or not origin:
                raise ProgressError("bad")
            archive_id = item.get("archive_id", "")
            if not isinstance(archive_id, str):
                raise ProgressError("bad")
            servers[identity] = Destination(
                origin,
                _parse_string_map(item.get("lanes")),
                _parse_string_map(item.get("anomalies", {})),
                archive_id,
                _parse_receipts(item.get("receipts", [])),
            )
        book = Book(
            _parse_string_map(legacy.get("lanes", {})),
            _parse_string_map(legacy.get("anomalies", {})),
            servers,
        )
        return book, "current"
    if "lanes" in root:
        lanes, anomalies = _read_document(path)
        return Book(lanes, anomalies, {}), "legacy"
    raise ProgressError("bad")


def save_book(path: Path, book: Book, keep_backup: bool = True) -> None:
    """写入第二版进度。其他服务器和旧版 legacy 原样保留，不先删除正在使用的文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 2,
        "legacy": {"lanes": book.legacy_lanes, "anomalies": book.legacy_anomalies},
        "servers": {
            identity: {
                "origin": item.origin,
                "archive_id": item.archive_id,
                "lanes": item.lanes,
                "anomalies": item.anomalies,
                "receipts": item.receipts,
            }
            for identity, item in book.servers.items()
        },
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    if keep_backup and path.exists():
        try:
            _read_book(path)
        except ProgressError:
            pass
        else:
            backup = path.with_name(path.name + ".bak")
            backup_tmp = path.with_name(path.name + ".bak.tmp")
            with path.open("rb") as source, backup_tmp.open("wb") as handle:
                shutil.copyfileobj(source, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(backup_tmp, backup)
    os.replace(temporary, path)


def load_book(path: Path) -> tuple[Book | None, str]:
    """第二版按服务器读取。没有版本号的旧文件只进入 legacy，不绑定到当前地址。"""
    backup = path.with_name(path.name + ".bak")
    if not path.exists() and not backup.exists():
        return Book({}, {}, {}), "empty"
    try:
        book, kind = _read_book(path)
    except ProgressError:
        book = None
        kind = ""
    else:
        return book, "legacy" if kind == "legacy" else "ok"
    try:
        book, _kind = _read_book(backup)
    except ProgressError:
        return None, "corrupt"
    save_book(path, book, keep_backup=False)
    return book, "restored"
