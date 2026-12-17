"""用户自建的存档服务器。"""

from __future__ import annotations

import json
import mimetypes
import secrets
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from memory_symbiosis import PRODUCT_VERSION
from memory_symbiosis.messages import display_time, phrase, visible_text
from memory_symbiosis.model import MemoryMessage
from memory_symbiosis.privacy import protect_private_data, tighten_sqlite_sidecars, write_private_bytes


SCHEMA_VERSION = 3
LANE_PAGE_SIZE = 50
MAX_SYNC_BYTES = 1024 * 1024
MAX_LOGIN_BYTES = 4096


def open_archive(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    backup = path.with_suffix(".sqlite.before-migrate")
    if path.exists() and not backup.exists():
        write_private_bytes(backup, path.read_bytes())
    connection = sqlite3.connect(path, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    current = connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='meta'"
    ).fetchone()
    version = 0
    if current:
        row = connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        version = int(row["value"]) if row else 0
    if version < 1:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS messages (
                app_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                role_id TEXT NOT NULL,
                role_name TEXT NOT NULL,
                message_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                text TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                image_status TEXT NOT NULL,
                image_sha TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (app_id, account_id, role_id, message_id)
            );
            CREATE TABLE IF NOT EXISTS revisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                app_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                role_id TEXT NOT NULL,
                message_id TEXT NOT NULL,
                old_fingerprint TEXT NOT NULL,
                new_fingerprint TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS media (
                sha TEXT PRIMARY KEY,
                bytes BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sync_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                app_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                role_id TEXT NOT NULL,
                mode TEXT NOT NULL,
                new_count INTEGER NOT NULL,
                updated_count INTEGER NOT NULL,
                duplicate_count INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
            );
            """
        )
        connection.execute(
            "INSERT INTO meta(key, value) VALUES('schema_version', '1') ON CONFLICT(key) DO UPDATE SET value='1'"
        )
        version = 1
    if version < 2:
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(sync_log)")}
        if "product_version" not in columns:
            connection.execute("ALTER TABLE sync_log ADD COLUMN product_version TEXT NOT NULL DEFAULT ''")
        connection.execute("UPDATE meta SET value='2' WHERE key='schema_version'")
        version = 2
    if version < 3:
        connection.execute(
            """CREATE INDEX IF NOT EXISTS messages_lane_sent
               ON messages (app_id, account_id, role_id, sent_at, message_id)"""
        )
        connection.execute(
            """CREATE INDEX IF NOT EXISTS revisions_lane_message
               ON revisions (app_id, account_id, role_id, message_id)"""
        )
        connection.execute("UPDATE meta SET value='3' WHERE key='schema_version'")
    connection.commit()
    ensure_archive_id(connection)
    ensure_sync_receipts(connection)
    protect_private_data(path.parent, path.name)
    return connection


def archive_id_ok(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def ensure_archive_id(connection: sqlite3.Connection) -> str:
    """档案身份只生成一次，跟数据库文件走。重建空库会得到新的身份。"""
    row = connection.execute("SELECT value FROM meta WHERE key='archive_id'").fetchone()
    if row is not None and archive_id_ok(row["value"]):
        return str(row["value"])
    identity = secrets.token_hex(32)
    connection.execute(
        "INSERT INTO meta(key, value) VALUES('archive_id', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (identity,),
    )
    connection.commit()
    return identity


def ensure_sync_receipts(connection: sqlite3.Connection) -> None:
    """每批成功写入都留下凭证。凭证和聊天在同一个数据库里，恢复旧备份时会一起回到当时的状态。"""
    connection.execute(
        """CREATE TABLE IF NOT EXISTS sync_receipts (
            receipt_id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        )"""
    )
    connection.commit()


def connect_archive(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, timeout=30, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA busy_timeout=30000")
    tighten_sqlite_sidecars(path)
    return connection


def apply_batch(connection: sqlite3.Connection, body: dict) -> dict:
    app_id = str(body["app_id"])
    account_id = str(body["account_id"])
    role_id = str(body["role_id"])
    role_name = str(body.get("role_name") or role_id)
    mode = str(body["mode"])
    messages = body.get("messages") or []
    acked = []
    new_count = updated_count = duplicate_count = 0
    receipt_id = secrets.token_hex(32)
    with connection:
        for item in messages:
            message_id = str(item["message_id"])
            fingerprint = str(item["fingerprint"])
            image_status = str(item["image_status"])
            image_sha = str(item.get("image_sha") or "")
            image_hex = item.get("image_hex") or ""
            image_bytes = bytes.fromhex(image_hex) if image_status == "present" else None
            checked = MemoryMessage(
                message_id=message_id,
                sender=str(item["sender"]),
                sent_at=str(item["sent_at"]),
                text=str(item["text"]),
                image_status=image_status,
                image_bytes=image_bytes,
                deleted=bool(item.get("deleted") or False),
            )
            if checked.fingerprint() != fingerprint or checked.image_sha != image_sha:
                raise ValueError("FINGERPRINT")
            if image_status == "present":
                if not image_hex or not image_sha:
                    raise ValueError("IMAGE_REQUIRED")
                blob = image_bytes or b""
                connection.execute(
                    "INSERT INTO media(sha, bytes) VALUES(?, ?) ON CONFLICT(sha) DO NOTHING",
                    (image_sha, blob),
                )
            existing = connection.execute(
                """SELECT fingerprint FROM messages
                   WHERE app_id=? AND account_id=? AND role_id=? AND message_id=?""",
                (app_id, account_id, role_id, message_id),
            ).fetchone()
            if existing and existing["fingerprint"] == fingerprint:
                duplicate_count += 1
            elif existing:
                connection.execute(
                    """INSERT INTO revisions(app_id, account_id, role_id, message_id, old_fingerprint, new_fingerprint)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (app_id, account_id, role_id, message_id, existing["fingerprint"], fingerprint),
                )
                connection.execute(
                    """UPDATE messages SET sender=?, sent_at=?, text=?, fingerprint=?, image_status=?, image_sha=?, role_name=?
                       WHERE app_id=? AND account_id=? AND role_id=? AND message_id=?""",
                    (item["sender"], item["sent_at"], item["text"], fingerprint, image_status, image_sha, role_name,
                     app_id, account_id, role_id, message_id),
                )
                updated_count += 1
            else:
                connection.execute(
                    """INSERT INTO messages(app_id, account_id, role_id, role_name, message_id, sender, sent_at, text,
                       fingerprint, image_status, image_sha) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (app_id, account_id, role_id, role_name, message_id, item["sender"], item["sent_at"], item["text"],
                     fingerprint, image_status, image_sha),
                )
                new_count += 1
            acked.append(message_id)
        connection.execute(
            """INSERT INTO sync_log(app_id, account_id, role_id, mode, new_count, updated_count, duplicate_count, product_version)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (app_id, account_id, role_id, mode, new_count, updated_count, duplicate_count, PRODUCT_VERSION),
        )
        connection.execute("INSERT INTO sync_receipts(receipt_id) VALUES (?)", (receipt_id,))
    return {
        "ok": True,
        "acked_ids": acked,
        "new_count": new_count,
        "updated_count": updated_count,
        "duplicate_count": duplicate_count,
        "receipt_id": receipt_id,
    }


def forget_roles(connection: sqlite3.Connection, body: dict) -> dict:
    app_id = str(body["app_id"])
    account_id = str(body["account_id"])
    role_ids = body.get("role_ids") or []
    if not isinstance(role_ids, list) or not role_ids or len(role_ids) > 50:
        raise ValueError("roles")
    removed = 0
    for role_id in role_ids:
        role_id = str(role_id)
        if not role_id or len(role_id) > 180 or "\x00" in role_id:
            raise ValueError("role")
        connection.execute(
            "DELETE FROM revisions WHERE app_id=? AND account_id=? AND role_id=?",
            (app_id, account_id, role_id),
        )
        connection.execute(
            "DELETE FROM sync_log WHERE app_id=? AND account_id=? AND role_id=?",
            (app_id, account_id, role_id),
        )
        cursor = connection.execute(
            "DELETE FROM messages WHERE app_id=? AND account_id=? AND role_id=?",
            (app_id, account_id, role_id),
        )
        removed += cursor.rowcount
    connection.commit()
    return {"ok": True, "removed": removed}


def _esc(value: object) -> str:
    return (str(value)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;"))


def render_home(connection: sqlite3.Connection) -> str:
    lanes = connection.execute(
        """SELECT app_id, account_id, MIN(role_id) AS role_id, role_name, COUNT(*) AS total
           FROM messages GROUP BY app_id, account_id, role_name ORDER BY role_name"""
    ).fetchall()
    cards = []
    for lane in lanes:
        last = connection.execute(
            """SELECT mode, new_count, updated_count, created_at FROM sync_log
               WHERE app_id=? AND account_id=? AND role_id IN (
                 SELECT role_id FROM messages WHERE app_id=? AND account_id=? AND role_name=?
               ) ORDER BY id DESC LIMIT 1""",
            (lane["app_id"], lane["account_id"], lane["app_id"], lane["account_id"], lane["role_name"]),
        ).fetchone()
        if last is None:
            status = "还没有同步"
            fresh = "0"
            when = "—"
        else:
            status = "已成功保存" if last["new_count"] or last["updated_count"] or last["mode"] else "已成功保存"
            if last["new_count"] == 0 and last["updated_count"] == 0:
                status = phrase("unchanged")
            elif last["new_count"]:
                status = phrase("saved", count=last["new_count"])
            else:
                status = phrase("updated", count=last["updated_count"])
            fresh = str(last["new_count"])
            when = last["created_at"]
        href = (
            "/lane?app=" + quote(str(lane["app_id"]), safe="")
            + "&account=" + quote(str(lane["account_id"]), safe="")
            + "&name=" + quote(str(lane["role_name"]), safe="")
        )
        cards.append(
            f"""<a class="card" href="{_esc(href)}" data-app="{_esc(lane['app_id'])}" data-account="{_esc(lane['account_id'])}" data-role="{_esc(lane['role_id'])}" data-name="{_esc(lane['role_name'])}">
              <div class="name">{_esc(lane['role_name'])}</div>
              <div class="meta lane-total">已保存 {_esc(lane['total'])} 条</div>
              <div class="status">{_esc(status)}</div>
              <div class="meta">最近同步 {_esc(when)} · 本次新增 {_esc(fresh)} 条</div>
            </a>"""
        )
    body = "\n".join(cards) or "<p class='empty'>还没有保存过的回忆。在手机上点一次同步之后，这里会显示。</p>"
    return _page("我的 AI 聊天档案", f"<h1>我的 AI 聊天档案</h1><div class='grid' data-watch='home'>{body}</div>{_HOME_WATCH}")


def render_lane(connection: sqlite3.Connection, app_id: str, account_id: str, role_id: str,
                 before_sent: str = "", before_id: str = "", name: str = "") -> str:
    by_name = bool(name) and not role_id
    if by_name:
        key = (app_id, account_id, name)
        named = connection.execute(
            "SELECT role_name FROM messages WHERE app_id=? AND account_id=? AND role_name=? LIMIT 1",
            key,
        ).fetchone()
        title = name
    else:
        key = (app_id, account_id, role_id)
        named = connection.execute(
            "SELECT role_name FROM messages WHERE app_id=? AND account_id=? AND role_id=? LIMIT 1",
            key,
        ).fetchone()
        title = named["role_name"] if named else ""
    if named is None:
        return _page("聊天", "<p class='empty'>这条时间线里还没有聊天。</p><p><a href='/'>返回</a></p>")
    total = connection.execute(
        "SELECT COUNT(*) AS n FROM messages WHERE "
        + ("app_id=? AND account_id=? AND role_name=?" if by_name else "app_id=? AND account_id=? AND role_id=?"),
        key,
    ).fetchone()["n"]
    params: list[object] = [app_id, account_id, name if by_name else role_id]
    where = "app_id=? AND account_id=? AND " + ("role_name=?" if by_name else "role_id=?")
    if before_sent:
        where += " AND (sent_at < ? OR (sent_at = ? AND message_id < ?))"
        params.extend([before_sent, before_sent, before_id])
    params.append(LANE_PAGE_SIZE + 1)
    found = connection.execute(
        f"""SELECT * FROM messages WHERE {where}
            ORDER BY sent_at DESC, message_id DESC LIMIT ?""",
        params,
    ).fetchall()
    has_earlier = len(found) > LANE_PAGE_SIZE
    rows = list(reversed(found[:LANE_PAGE_SIZE]))
    revised_ids: set[str] = set()
    if rows:
        marks = ",".join("?" for _ in rows)
        if by_name:
            revised_rows = connection.execute(
                f"""SELECT revisions.message_id AS message_id FROM revisions
                    JOIN messages ON messages.app_id=revisions.app_id
                     AND messages.account_id=revisions.account_id
                     AND messages.role_id=revisions.role_id
                     AND messages.message_id=revisions.message_id
                    WHERE revisions.app_id=? AND revisions.account_id=? AND messages.role_name=?
                      AND revisions.message_id IN ({marks})
                    GROUP BY revisions.message_id""",
                (app_id, account_id, name, *[row["message_id"] for row in rows]),
            )
        else:
            revised_rows = connection.execute(
                f"""SELECT message_id FROM revisions
                    WHERE app_id=? AND account_id=? AND role_id=? AND message_id IN ({marks})
                    GROUP BY message_id""",
                (app_id, account_id, role_id, *[row["message_id"] for row in rows]),
            )
        revised_ids = {row["message_id"] for row in revised_rows}
    if by_name:
        last = connection.execute(
            """SELECT new_count, created_at FROM sync_log
               WHERE app_id=? AND account_id=? AND role_id IN (
                 SELECT role_id FROM messages WHERE app_id=? AND account_id=? AND role_name=?
               ) ORDER BY id DESC LIMIT 1""",
            (app_id, account_id, app_id, account_id, name),
        ).fetchone()
        revision = connection.execute(
            """SELECT COALESCE(MAX(id), 0) AS n FROM revisions
               WHERE app_id=? AND account_id=? AND role_id IN (
                 SELECT role_id FROM messages WHERE app_id=? AND account_id=? AND role_name=?
               )""",
            (app_id, account_id, app_id, account_id, name),
        ).fetchone()["n"]
    else:
        last = connection.execute(
            """SELECT new_count, created_at FROM sync_log
               WHERE app_id=? AND account_id=? AND role_id=? ORDER BY id DESC LIMIT 1""",
            key,
        ).fetchone()
        revision = connection.execute(
            "SELECT COALESCE(MAX(id), 0) AS n FROM revisions WHERE app_id=? AND account_id=? AND role_id=?",
            key,
        ).fetchone()["n"]
    newest = rows[-1] if rows else None
    watch = (
        f"<div id='watch-root' data-watch='lane' data-latest='{'0' if before_sent else '1'}' "
        f"data-primed='{'1' if newest else '0'}' data-app='{_esc(app_id)}' data-account='{_esc(account_id)}' "
        f"data-role='{_esc('' if by_name else role_id)}' data-name='{_esc(name if by_name else '')}' "
        f"data-after-sent='{_esc(newest['sent_at']) if newest else ''}' "
        f"data-after-id='{_esc(newest['message_id']) if newest else ''}' data-total='{_esc(total)}' "
        f"data-revision='{_esc(revision)}'></div>"
    )
    blocks = [
        watch,
        "<p><a href='/'>返回我的档案</a></p>",
        f"<h1>{_esc(title)}</h1>",
        f"<p id='lane-meta' class='meta'>已保存 {_esc(total)} 条 · 最近同步 {_esc(last['created_at']) if last else '—'} · 本次新增 {_esc(last['new_count']) if last else 0} 条</p>",
    ]
    if has_earlier and rows:
        oldest = rows[0]
        href = (
            "/lane?app=" + quote(app_id, safe="")
            + "&account=" + quote(account_id, safe="")
            + ("&name=" + quote(name, safe="") if by_name else "&role=" + quote(role_id, safe=""))
            + "&before_sent=" + quote(str(oldest["sent_at"]), safe="")
            + "&before_id=" + quote(str(oldest["message_id"]), safe="")
        )
        blocks.append(f"<p><a class='earlier' href=\"{_esc(href)}\">加载更早的回忆</a></p>")
    bubbles = []
    for row in rows:
        who = "我" if row["sender"] == "me" else _esc(title)
        image = ""
        if row["image_status"] == "present" and row["image_sha"]:
            image = f"<img alt='聊天图片' src='/media/{_esc(row['image_sha'])}'>"
        elif row["image_status"] == "missing":
            image = f"<p class='missing'>{_esc(phrase('missing_image'))}</p>"
        note = "<p class='meta'>这条后来有改过</p>" if row["message_id"] in revised_ids else ""
        bubbles.append(
            f"<article class='bubble { _esc(row['sender']) }' data-message-id='{_esc(row['message_id'])}'><div class='who'>{who}</div>"
            f"<p>{_esc(visible_text(row['text']))}</p>{image}{note}"
            f"<time datetime='{_esc(row['sent_at'])}'>{_esc(display_time(str(row['sent_at'])))}</time></article>"
        )
    blocks.append("<div id='bubbles'>\n" + "\n".join(bubbles) + "\n</div>")
    blocks.append("<p id='fresh-note' class='meta'></p>")
    blocks.append(_LANE_WATCH)
    return _page(str(title), "\n".join(blocks))


def watch_payload(connection: sqlite3.Connection, query: dict) -> dict:
    """网页显示层读取新消息。不写入档案。"""
    app_id = query.get("app", [""])[0]
    account_id = query.get("account", [""])[0]
    role_id = query.get("role", [""])[0]
    name = query.get("name", [""])[0]
    by_name = bool(name) and not role_id
    if not app_id:
        lanes = connection.execute(
            """SELECT app_id, account_id, MIN(role_id) AS role_id, role_name, COUNT(*) AS total
               FROM messages GROUP BY app_id, account_id, role_name ORDER BY role_name"""
        ).fetchall()
        return {
            "ok": True,
            "lanes": [
                {
                    "app": lane["app_id"],
                    "account": lane["account_id"],
                    "role": lane["role_id"],
                    "role_name": lane["role_name"],
                    "total": lane["total"],
                    "label": f"已保存 {lane['total']} 条",
                }
                for lane in lanes
            ],
        }
    scope_sql = "app_id=? AND account_id=? AND role_name=?" if by_name else "app_id=? AND account_id=? AND role_id=?"
    scope = (app_id, account_id, name if by_name else role_id)
    total = connection.execute(
        f"SELECT COUNT(*) AS n FROM messages WHERE {scope_sql}",
        scope,
    ).fetchone()["n"]
    after_sent = query.get("after_sent", [""])[0]
    after_id = query.get("after_id", [""])[0]
    since_empty = query.get("since_empty", [""])[0] == "1"
    if after_sent:
        found = connection.execute(
            f"""SELECT * FROM messages
               WHERE {scope_sql}
                 AND (sent_at > ? OR (sent_at = ? AND message_id > ?))
               ORDER BY sent_at ASC, message_id ASC LIMIT ?""",
            (*scope, after_sent, after_sent, after_id, LANE_PAGE_SIZE),
        ).fetchall()
    elif since_empty:
        found = list(reversed(connection.execute(
            f"""SELECT * FROM messages
               WHERE {scope_sql}
               ORDER BY sent_at DESC, message_id DESC LIMIT ?""",
            (*scope, LANE_PAGE_SIZE),
        ).fetchall()))
    else:
        found = []
    messages = []
    for row in found:
        image = "none"
        if row["image_status"] == "missing":
            image = "missing"
        elif row["image_status"] == "present":
            blob = connection.execute("SELECT 1 FROM media WHERE sha=?", (row["image_sha"],)).fetchone()
            image = "present" if blob is not None else "missing"
        author = "我" if row["sender"] == "me" else row["role_name"]
        messages.append({
            "message_id": row["message_id"],
            "sender": row["sender"],
            "author": author,
            "sent_at": row["sent_at"],
            "sent_at_text": display_time(str(row["sent_at"])),
            "text": visible_text(row["text"]),
            "image": image,
        })
    updated: list[dict] = []
    revision_cursor = 0
    raw_revision = query.get("since_revision", [""])[0]
    if str(raw_revision).isdigit():
        revision_cursor = int(raw_revision)
        if by_name:
            revised = connection.execute(
                """SELECT revisions.id AS revision_id, messages.message_id, messages.sender, messages.role_name,
                          messages.sent_at, messages.text, messages.image_status, messages.image_sha
                   FROM revisions JOIN messages
                     ON messages.app_id=revisions.app_id AND messages.account_id=revisions.account_id
                    AND messages.role_id=revisions.role_id AND messages.message_id=revisions.message_id
                   WHERE revisions.app_id=? AND revisions.account_id=? AND messages.role_name=? AND revisions.id>?
                   ORDER BY revisions.id ASC LIMIT ?""",
                (app_id, account_id, name, revision_cursor, LANE_PAGE_SIZE),
            ).fetchall()
        else:
            revised = connection.execute(
                """SELECT revisions.id AS revision_id, messages.message_id, messages.sender, messages.role_name,
                          messages.sent_at, messages.text, messages.image_status, messages.image_sha
                   FROM revisions JOIN messages
                     ON messages.app_id=revisions.app_id AND messages.account_id=revisions.account_id
                    AND messages.role_id=revisions.role_id AND messages.message_id=revisions.message_id
                   WHERE revisions.app_id=? AND revisions.account_id=? AND revisions.role_id=? AND revisions.id>?
                   ORDER BY revisions.id ASC LIMIT ?""",
                (app_id, account_id, role_id, revision_cursor, LANE_PAGE_SIZE),
            ).fetchall()
        for row in revised:
            image = "none"
            if row["image_status"] == "missing":
                image = "missing"
            elif row["image_status"] == "present":
                blob = connection.execute("SELECT 1 FROM media WHERE sha=?", (row["image_sha"],)).fetchone()
                image = "present" if blob is not None else "missing"
            author = "我" if row["sender"] == "me" else row["role_name"]
            updated.append({
                "message_id": row["message_id"],
                "sender": row["sender"],
                "author": author,
                "sent_at": row["sent_at"],
                "sent_at_text": display_time(str(row["sent_at"])),
                "text": visible_text(row["text"]),
                "image": image,
                "revision_id": row["revision_id"],
            })
        if revised:
            revision_cursor = int(revised[-1]["revision_id"])
    return {"ok": True, "total": total, "messages": messages, "updated": updated, "revision_cursor": revision_cursor}


_HOME_WATCH = """
<script>
setInterval(function () {
  var y = window.scrollY;
  fetch("/api/watch", {credentials: "same-origin"}).then(function (res) {
    if (!res.ok) return null;
    return res.json();
  }).then(function (body) {
    if (!body || !body.ok || !body.lanes) return;
    var grid = document.querySelector(".grid");
    body.lanes.forEach(function (lane) {
      var found = null;
      document.querySelectorAll("a.card").forEach(function (card) {
        var cardName = card.getAttribute("data-name") || "";
        var same = card.getAttribute("data-app") === lane.app && card.getAttribute("data-account") === lane.account && (cardName ? cardName === (lane.role_name || "") : card.getAttribute("data-role") === lane.role);
        if (same) {
          found = card;
          var node = card.querySelector(".lane-total");
          if (node) node.textContent = lane.label;
        }
      });
      if (!found && grid) {
        var empty = grid.querySelector(".empty");
        if (empty) empty.remove();
        var card = document.createElement("a");
        card.className = "card";
        card.href = "/lane?app=" + encodeURIComponent(lane.app || "") + "&account=" + encodeURIComponent(lane.account || "") + "&name=" + encodeURIComponent(lane.role_name || "");
        card.setAttribute("data-app", lane.app || "");
        card.setAttribute("data-account", lane.account || "");
        card.setAttribute("data-role", lane.role || "");
        card.setAttribute("data-name", lane.role_name || "");
        var name = document.createElement("div");
        name.className = "name";
        name.textContent = lane.role_name || "";
        var total = document.createElement("div");
        total.className = "meta lane-total";
        total.textContent = lane.label || "";
        card.appendChild(name);
        card.appendChild(total);
        grid.appendChild(card);
      }
    });
    window.scrollTo(0, y);
  }).catch(function () {});
}, 4000);
</script>
"""

_LANE_WATCH = """
<script>
(function () {
  var root = document.getElementById("watch-root");
  var box = document.getElementById("bubbles");
  if (!root || !box) return;
  var latest = root.getAttribute("data-latest") === "1";
  var afterSent = root.getAttribute("data-after-sent") || "";
  var afterId = root.getAttribute("data-after-id") || "";
  function nearBottom() {
    return document.documentElement.scrollHeight - window.scrollY - window.innerHeight < 80;
  }
  function applyUpdated(list) {
    (list || []).forEach(function (item) {
      var nodes = box.querySelectorAll("article");
      for (var i = 0; i < nodes.length; i++) {
        if (nodes[i].getAttribute("data-message-id") !== String(item.message_id || "")) continue;
        var paragraph = nodes[i].querySelector("p");
        if (paragraph) paragraph.textContent = item.text || "";
        var time = nodes[i].querySelector("time");
        if (time) {
          time.setAttribute("datetime", item.sent_at || "");
          time.textContent = item.sent_at_text || item.sent_at || "";
        }
        if (!nodes[i].querySelector(".revised-note")) {
          var mark = document.createElement("p");
          mark.className = "meta revised-note";
          mark.textContent = "这条后来有改过";
          if (time) nodes[i].insertBefore(mark, time);
          else nodes[i].appendChild(mark);
        }
      }
    });
  }
  function tick() {
    var query = "/api/watch?app=" + encodeURIComponent(root.getAttribute("data-app") || "")
      + "&account=" + encodeURIComponent(root.getAttribute("data-account") || "");
    var laneName = root.getAttribute("data-name") || "";
    if (laneName) query += "&name=" + encodeURIComponent(laneName);
    else query += "&role=" + encodeURIComponent(root.getAttribute("data-role") || "");
    query += "&since_revision=" + encodeURIComponent(root.getAttribute("data-revision") || "0");
    if (afterSent) query += "&after_sent=" + encodeURIComponent(afterSent) + "&after_id=" + encodeURIComponent(afterId);
    else if (latest && root.getAttribute("data-primed") !== "1") query += "&since_empty=1";
    fetch(query, {credentials: "same-origin"}).then(function (res) {
      if (!res.ok) return null;
      return res.json();
    }).then(function (body) {
      if (!body || !body.ok) return;
      var stay = !nearBottom();
      var y = window.scrollY;
      if (body.revision_cursor !== undefined && body.revision_cursor !== null) {
        root.setAttribute("data-revision", String(body.revision_cursor));
      }
      applyUpdated(body.updated || []);
      var note = document.getElementById("fresh-note");
      if (!latest) {
        if (note && body.total > Number(root.getAttribute("data-total") || "0")) {
          note.textContent = "有新的回忆。返回最新一页就能看到，这一页的位置不变。";
        }
        if (stay) window.scrollTo(0, y);
        return;
      }
      var messages = body.messages || [];
      if (!messages.length) {
        if (stay) window.scrollTo(0, y);
        return;
      }
      messages.forEach(function (item) {
        var article = document.createElement("article");
        article.className = "bubble " + (item.sender === "me" ? "me" : "companion");
        article.setAttribute("data-message-id", item.message_id || "");
        var who = document.createElement("div");
        who.className = "who";
        who.textContent = item.author || "";
        var paragraph = document.createElement("p");
        paragraph.textContent = item.text || "";
        article.appendChild(who);
        article.appendChild(paragraph);
        if (item.image === "missing") {
          var missing = document.createElement("p");
          missing.className = "missing";
          missing.textContent = "这张图片当时没有保存下来。";
          article.appendChild(missing);
        } else if (item.image === "present") {
          var held = document.createElement("p");
          held.className = "meta";
          held.textContent = "有一张图片。";
          article.appendChild(held);
        }
        var time = document.createElement("time");
        time.setAttribute("datetime", item.sent_at || "");
        time.textContent = item.sent_at_text || item.sent_at || "";
        article.appendChild(time);
        box.appendChild(article);
        afterSent = item.sent_at || afterSent;
        afterId = item.message_id || afterId;
      });
      root.setAttribute("data-primed", "1");
      root.setAttribute("data-after-sent", afterSent);
      root.setAttribute("data-after-id", afterId);
      root.setAttribute("data-total", String(body.total));
      var meta = document.getElementById("lane-meta");
      if (meta) meta.textContent = "已保存 " + body.total + " 条";
      if (stay) window.scrollTo(0, y);
    }).catch(function () {});
  }
  setInterval(tick, 4000);
})();
</script>
"""


def render_login(failed: bool = False) -> str:
    note = "<p class='status'>口令不正确。请再试一次。</p>" if failed else ""
    return _page("登录", f"""
      <h1>看我的回忆</h1>
      <p class='meta'>请输入安装服务器时得到的连接口令。口令不会出现在网址里。</p>
      {note}
      <form method="post" action="/login">
        <p><input type="password" name="password" placeholder="连接口令" autocomplete="current-password"></p>
        <p><button type="submit">进入我的档案</button></p>
      </form>
    """)


def _page(title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{_esc(title)}</title>
  <style>
    body {{ margin: 0; font-family: "Segoe UI", "PingFang SC", sans-serif; background: #f4f8fc; color: #1f3a5f; }}
    main {{ max-width: 760px; margin: 0 auto; padding: 28px 18px 48px; }}
    h1 {{ font-weight: 600; font-size: 28px; margin: 0 0 18px; }}
    a {{ color: #2f6f9f; text-decoration: none; }}
    .grid {{ display: grid; gap: 14px; }}
    .card {{ display: block; background: #fff; border-radius: 18px; padding: 18px; box-shadow: 0 8px 24px rgba(47,111,159,.08); }}
    .name {{ font-size: 20px; font-weight: 600; }}
    .meta {{ color: #5d7894; font-size: 14px; margin-top: 6px; }}
    .status {{ margin-top: 10px; color: #246b8f; }}
    .empty {{ background: #fff; border-radius: 18px; padding: 18px; }}
    article {{ background: #fff; border-radius: 16px; padding: 14px 16px; margin: 12px 0; }}
    article.me {{ background: #e7f2fb; }}
    .who {{ font-size: 13px; color: #5d7894; }}
    time {{ display: block; color: #7d93a8; font-size: 12px; margin-top: 8px; }}
    img {{ max-width: 100%; border-radius: 12px; margin-top: 8px; }}
    input {{ width: 100%; box-sizing: border-box; border: 1px solid #d7e7f7; border-radius: 12px; padding: 12px; font-size: 16px; }}
    button {{ background: #2f6f9f; color: white; border: 0; border-radius: 12px; padding: 12px 18px; font-size: 16px; }}
    .missing {{ color: #8a6270; background: #f8eef1; border-radius: 10px; padding: 8px 10px; }}
    a.earlier {{ display: block; text-align: center; background: #fff; border-radius: 14px; padding: 16px; margin: 8px 0 16px; font-size: 16px; }}
  </style>
</head>
<body><main>{body}</main></body>
</html>"""


class ArchiveServer:
    def __init__(self, data_dir: Path, token: str, host: str = "127.0.0.1", port: int = 8765) -> None:
        self.data_dir = data_dir
        self.token = token
        self.host = host
        self.port = port
        self.db_path = data_dir / "archive.sqlite"
        starter = open_archive(self.db_path)
        starter.close()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._sessions: dict[str, float] = {}
        self._lock = threading.Lock()
        self._db_lock = threading.Lock()

    def start(self) -> None:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args) -> None:
                return

            def _bearer_ok(self) -> bool:
                header = self.headers.get("Authorization", "")
                return secrets.compare_digest(header, f"Bearer {server.token}")

            def _session_ok(self) -> bool:
                raw = self.headers.get("Cookie", "")
                found = ""
                for part in raw.split(";"):
                    name, _, value = part.strip().partition("=")
                    if name == "ms_session":
                        found = value
                if not found:
                    return False
                with server._lock:
                    expiry = server._sessions.get(found, 0)
                    if expiry < time.time():
                        server._sessions.pop(found, None)
                        return False
                return True

            def _send(self, code: int, body: bytes, content_type: str, cookie: str | None = None) -> None:
                self._replied = True
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                if cookie:
                    self.send_header("Set-Cookie", cookie)
                self.end_headers()
                self.wfile.write(body)

            def _deny(self) -> None:
                self._send(401, render_login().encode("utf-8"), "text/html; charset=utf-8")

            def do_GET(self) -> None:
                try:
                    self._get()
                except Exception:
                    self._fail()

            def do_POST(self) -> None:
                try:
                    self._post()
                except Exception:
                    self._fail()

            def _fail(self) -> None:
                if getattr(self, "_replied", False):
                    return
                try:
                    self._send(500, json.dumps({"ok": False, "error": "store"}).encode(), "application/json")
                except Exception:
                    return

            def _discard(self, length: int, ceiling: int) -> None:
                if length > ceiling:
                    return
                remaining = length
                while remaining:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        return
                    remaining -= len(chunk)

            def _content_length(self) -> int | None:
                raw = self.headers.get("Content-Length", "0")
                try:
                    value = int(raw)
                except ValueError:
                    return None
                if value < 0:
                    return None
                return value

            def _get(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path == "/health":
                    self._send(200, b"ok", "text/plain")
                    return
                if parsed.path == "/login":
                    self._send(200, render_login().encode("utf-8"), "text/html; charset=utf-8")
                    return
                if parse_qs(parsed.query).get("token") or parse_qs(parsed.query).get("password"):
                    self._deny()
                    return
                if parsed.path == "/api/watch":
                    if not self._session_ok():
                        self._send(401, json.dumps({"ok": False, "error": "unauthorized"}).encode(), "application/json")
                        return
                    query = parse_qs(parsed.query)
                    payload = server.read(lambda connection: watch_payload(connection, query))
                    self._send(200, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json")
                    return
                if parsed.path == "/api/archive":
                    if not self._bearer_ok():
                        self._send(401, json.dumps({"ok": False, "error": "unauthorized"}).encode(), "application/json")
                        return
                    identity = server.read(
                        lambda connection: connection.execute(
                            "SELECT value FROM meta WHERE key='archive_id'"
                        ).fetchone()["value"]
                    )
                    self._send(200, json.dumps({"ok": True, "archive_id": identity}).encode(), "application/json")
                    return
                if not self._session_ok():
                    self._deny()
                    return
                if parsed.path == "/":
                    page = server.read(render_home).encode("utf-8")
                    self._send(200, page, "text/html; charset=utf-8")
                    return
                if parsed.path == "/lane":
                    query = parse_qs(parsed.query)
                    app_id = query.get("app", [""])[0]
                    account_id = query.get("account", [""])[0]
                    role_id = query.get("role", [""])[0]
                    name = query.get("name", [""])[0]
                    before_sent = query.get("before_sent", [""])[0]
                    before_id = query.get("before_id", [""])[0]
                    page = server.read(lambda connection: render_lane(
                        connection, app_id, account_id, role_id, before_sent, before_id, name,
                    )).encode("utf-8")
                    self._send(200, page, "text/html; charset=utf-8")
                    return
                if parsed.path.startswith("/media/"):
                    sha = parsed.path.removeprefix("/media/")
                    row = server.read(lambda connection: connection.execute("SELECT bytes FROM media WHERE sha=?", (sha,)).fetchone())
                    if row is None:
                        self._send(404, "没有这张图片".encode("utf-8"), "text/plain; charset=utf-8")
                        return
                    kind = mimetypes.guess_type("x.png")[0] or "application/octet-stream"
                    self._send(200, row["bytes"], kind)
                    return
                self._send(404, "没有这一页".encode("utf-8"), "text/plain; charset=utf-8")

            def _post(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path == "/login":
                    length = self._content_length()
                    if length is None:
                        self._send(400, "口令无法识别".encode("utf-8"), "text/plain; charset=utf-8")
                        return
                    if length > MAX_LOGIN_BYTES:
                        self._discard(length, MAX_LOGIN_BYTES * 2)
                        self._send(413, "口令太长".encode("utf-8"), "text/plain; charset=utf-8")
                        return
                    form = parse_qs(self.rfile.read(length).decode("utf-8"))
                    password = form.get("password", [""])[0]
                    if not secrets.compare_digest(password, server.token):
                        self._send(401, render_login(True).encode("utf-8"), "text/html; charset=utf-8")
                        return
                    session = secrets.token_urlsafe(32)
                    with server._lock:
                        server._sessions[session] = time.time() + 14 * 24 * 3600
                    secure = self.headers.get("X-Forwarded-Proto", "").lower() == "https"
                    cookie = "ms_session=%s; HttpOnly; SameSite=Lax; Path=/%s" % (session, "; Secure" if secure else "")
                    self._replied = True
                    self.send_response(303)
                    self.send_header("Set-Cookie", cookie)
                    self.send_header("Location", "/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if parsed.path == "/api/receipts":
                    if not self._bearer_ok():
                        self._send(401, json.dumps({"ok": False, "error": "unauthorized"}).encode(), "application/json")
                        return
                    length = self._content_length()
                    if length is None:
                        self._send(400, json.dumps({"ok": False}).encode(), "application/json")
                        return
                    if length > MAX_SYNC_BYTES:
                        self._discard(length, MAX_SYNC_BYTES * 2)
                        self._send(413, json.dumps({"ok": False, "error": "too_large"}).encode(), "application/json")
                        return
                    try:
                        body = json.loads(self.rfile.read(length).decode("utf-8"))
                        requested = body.get("receipt_ids")
                    except (UnicodeError, json.JSONDecodeError):
                        self._send(400, json.dumps({"ok": False}).encode(), "application/json")
                        return
                    if not isinstance(requested, list) or len(requested) > 10000 or any(not archive_id_ok(item) for item in requested):
                        self._send(400, json.dumps({"ok": False}).encode(), "application/json")
                        return
                    if not requested:
                        self._send(200, json.dumps({"ok": True, "present": []}).encode(), "application/json")
                        return
                    marks = ",".join("?" for _ in requested)
                    found = server.read(lambda connection: {
                        row["receipt_id"]
                        for row in connection.execute(
                            f"SELECT receipt_id FROM sync_receipts WHERE receipt_id IN ({marks})",
                            requested,
                        )
                    })
                    present = [item for item in requested if item in found]
                    self._send(200, json.dumps({"ok": True, "present": present}).encode(), "application/json")
                    return
                if parsed.path == "/api/forget":
                    if not self._bearer_ok():
                        self._send(401, json.dumps({"ok": False, "error": "unauthorized"}).encode(), "application/json")
                        return
                    length = self._content_length()
                    if length is None:
                        self._send(400, json.dumps({"ok": False}).encode(), "application/json")
                        return
                    if length > 64 * 1024:
                        self._discard(length, 128 * 1024)
                        self._send(413, json.dumps({"ok": False, "error": "too_large"}).encode(), "application/json")
                        return
                    try:
                        receipt = server.forget(json.loads(self.rfile.read(length).decode("utf-8")))
                    except (ValueError, KeyError, json.JSONDecodeError):
                        self._send(400, json.dumps({"ok": False}).encode(), "application/json")
                        return
                    except sqlite3.Error:
                        self._send(500, json.dumps({"ok": False, "error": "store"}).encode(), "application/json")
                        return
                    self._send(200, json.dumps(receipt).encode(), "application/json")
                    return
                if self.path != "/api/sync":
                    self._send(404, b"{}", "application/json")
                    return
                if not self._bearer_ok():
                    self._send(401, json.dumps({"ok": False, "error": "unauthorized"}).encode(), "application/json")
                    return
                length = self._content_length()
                if length is None:
                    self._send(400, json.dumps({"ok": False}).encode(), "application/json")
                    return
                if length > MAX_SYNC_BYTES:
                    self._discard(length, MAX_SYNC_BYTES * 2)
                    self._send(413, json.dumps({"ok": False, "error": "too_large"}).encode(), "application/json")
                    return
                raw = self.rfile.read(length)
                try:
                    receipt = server.apply_sync(json.loads(raw.decode("utf-8")))
                except (ValueError, KeyError, json.JSONDecodeError):
                    self._send(400, json.dumps({"ok": False}).encode(), "application/json")
                    return
                except sqlite3.Error:
                    self._send(500, json.dumps({"ok": False, "error": "store"}).encode(), "application/json")
                    return
                self._send(200, json.dumps(receipt).encode(), "application/json")

        self._httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def read(self, action):
        with self._db_lock:
            connection = connect_archive(self.db_path)
            try:
                return action(connection)
            finally:
                connection.close()

    def forget(self, body: dict) -> dict:
        with self._db_lock:
            connection = connect_archive(self.db_path)
            try:
                return forget_roles(connection, body)
            finally:
                connection.close()

    def apply_sync(self, body: dict) -> dict:
        with self._db_lock:
            connection = connect_archive(self.db_path)
            try:
                return apply_batch(connection, body)
            finally:
                connection.close()

    def stop(self) -> None:
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
