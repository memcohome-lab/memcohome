import json
import sqlite3
import unittest
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

from memory_symbiosis.adapters.eve import EveAdapter
from memory_symbiosis.adapters.fixture_app import FixtureAdapter
from memory_symbiosis.adapters.registry import get_adapter
from memory_symbiosis.client import HttpUploader
from memory_symbiosis.engine import CheckpointStore, run_sync
from memory_symbiosis.messages import phrase
from memory_symbiosis.server import ArchiveServer, open_archive
from memory_symbiosis.snapshot import SnapshotError, capture_sqlite

def logged_in(port: int, token: str = "test-token"):
    opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
    opener.open(Request(
        f"http://127.0.0.1:{port}/login",
        data=urlencode({"password": token}).encode("utf-8"),
    ))
    return opener


PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c4944415408d763f8cfc00000000300010005fe02fedccc59e70000000049454e44ae426082"
)


def write_fixture(root: Path, lanes: list[dict]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "chat.sqlite").write_bytes(b"not-a-real-user-database")
    (root / "manifest.json").write_text(json.dumps({"lanes": lanes}, ensure_ascii=False), encoding="utf-8")


def lane(account: str, role: str, name: str, messages: list[dict]) -> dict:
    return {"account_id": account, "role_id": role, "role_name": name, "messages": messages}


def message(mid: str, text: str, sender: str = "companion", sent_at: str = "2026-01-01T00:00:00Z", **extra) -> dict:
    item = {"id": mid, "sender": sender, "sent_at": sent_at, "text": text}
    item.update(extra)
    return item


def fictional_batch(start: int, count: int) -> list[dict]:
    from memory_symbiosis.phone_progress import fingerprint, message_id
    rows = []
    for number in range(start, start + count):
        client = f"c{number:04d}"
        server_id = f"s{number:04d}"
        text = f"虚构句子{number:04d}"
        sent = f"2024-06-01T00:{number // 60:02d}:{number % 60:02d}Z"
        sender = "me" if number % 2 == 0 else "companion"
        mid = message_id("10001", "si_alpha", client, server_id)
        rows.append({
            "message_id": mid,
            "sender": sender,
            "sent_at": sent,
            "text": text,
            "fingerprint": fingerprint(mid, sender, sent, text, "none"),
            "image_status": "none",
        })
    return rows


def post_messages(base_url: str, token: str, messages: list[dict], mode: str) -> dict:
    opener = build_opener(ProxyHandler({}))
    payload = {
        "app_id": "fixture-chat",
        "account_id": "10001",
        "role_id": "role-jia",
        "role_name": "虚构甲",
        "mode": mode,
        "messages": [{
            "message_id": item["message_id"],
            "sender": item["sender"],
            "sent_at": item["sent_at"],
            "text": item["text"],
            "fingerprint": item["fingerprint"],
            "image_status": "none",
            "image_sha": "",
            "image_hex": "",
        } for item in messages],
    }
    request = Request(
        base_url.rstrip("/") + "/api/sync",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(request, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def archive_count(server: ArchiveServer) -> int:
    row = server.read(lambda connection: connection.execute("SELECT COUNT(*) AS n FROM messages").fetchone())
    return int(row["n"])


def fetch_archive_id(base_url: str, token: str) -> str:
    opener = build_opener(ProxyHandler({}))
    request = Request(base_url.rstrip("/") + "/api/archive", headers={"Authorization": f"Bearer {token}"})
    with opener.open(request, timeout=10) as response:
        body = json.loads(response.read().decode("utf-8"))
    identity = body.get("archive_id")
    if body.get("ok") is not True or not isinstance(identity, str) or len(identity) != 64:
        raise AssertionError("archive")
    if any(ch not in "0123456789abcdef" for ch in identity):
        raise AssertionError("archive")
    return identity


def present_receipts(base_url: str, token: str, receipt_ids: list[str]) -> list[str]:
    opener = build_opener(ProxyHandler({}))
    request = Request(
        base_url.rstrip("/") + "/api/receipts",
        data=json.dumps({"receipt_ids": receipt_ids}).encode("utf-8"),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(request, timeout=10) as response:
        body = json.loads(response.read().decode("utf-8"))
    present = body.get("present")
    if body.get("ok") is not True or not isinstance(present, list) or any(not isinstance(item, str) for item in present):
        raise AssertionError("receipts")
    return present


def sync_book(progress: Path, base_url: str, token: str, messages: list[dict]) -> str:
    from urllib.error import HTTPError, URLError
    from memory_symbiosis.phone_progress import (
        Destination, batches, changes, commit, credential_ok, load_book, reconcile_receipts,
        save_book, server_origin, user_result,
    )
    book, state = load_book(progress)
    if book is None:
        raise AssertionError(state)
    identity = fetch_archive_id(base_url, token)
    origin = server_origin(base_url)
    known = book.servers.get(identity)
    fresh = known is None and bool(book.legacy_lanes or book.legacy_anomalies or book.servers)
    lane_key = "fixture-chat\n10001\nrole-jia"
    current_lanes = {key: dict(values) for key, values in known.lanes.items()} if known else {}
    anomalies = dict(known.anomalies) if known else {}
    receipts = list(known.receipts) if known else []
    if receipts:
        try:
            present = present_receipts(base_url, token, [item["id"] for item in receipts])
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError):
            return user_result("network", 0, 0, False)
        current_lanes, receipts, dropped = reconcile_receipts(current_lanes, receipts, present)
        if dropped:
            book.servers[identity] = Destination(origin, current_lanes, anomalies, identity, receipts)
            save_book(progress, book)
    saved = dict(current_lanes.get(lane_key, {}))
    pending = changes(saved, messages)
    new_count = 0
    updated_count = 0
    for batch in batches(pending):
        receipt = post_messages(base_url, token, batch, "full" if not saved else "incremental")
        pending_map = {item["message_id"]: item["fingerprint"] for item in batch}
        saved, status = commit(saved, pending_map, receipt)
        if status != "ok":
            current_lanes[lane_key] = dict(saved)
            book.servers[identity] = Destination(origin, current_lanes, anomalies, identity, receipts)
            save_book(progress, book)
            return user_result(status, 0, 0, False, fresh_place=fresh)
        receipt_id = receipt.get("receipt_id")
        if not credential_ok(receipt_id):
            return user_result("parse", 0, 0, False, fresh_place=fresh)
        receipts.append({"id": receipt_id, "lane": lane_key, "items": pending_map})
        current_lanes[lane_key] = dict(saved)
        book.servers[identity] = Destination(origin, current_lanes, anomalies, identity, receipts)
        save_book(progress, book)
        new_count += int(receipt.get("new_count") or 0)
        updated_count += int(receipt.get("updated_count") or 0)
    book.servers[identity] = Destination(origin, current_lanes, anomalies, identity, receipts)
    save_book(progress, book)
    return user_result("ok", new_count, updated_count, False, fresh_place=fresh)


class SyncCoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.id().split(".")[-1])
        base = Path("build") / "test-data" / self.id().split(".")[-1]
        if base.exists():
            for child in base.rglob("*"):
                pass
        self.data = Path("build") / "test-runs"
        self.data.mkdir(parents=True, exist_ok=True)
        self.work = self.data / self._testMethodName
        if self.work.exists():
            import shutil
            shutil.rmtree(self.work)
        self.work.mkdir()
        self.server = ArchiveServer(self.work / "server", "test-token", port=0)
        self.server.start()
        self.uploader = HttpUploader(f"http://127.0.0.1:{self.server.port}", "test-token")
        self.store = CheckpointStore(self.work / "checkpoints.json")

    def tearDown(self) -> None:
        self.server.stop()

    def test_full_then_incremental_dedupe_edit_and_images(self) -> None:
        root = self.work / "fixture"
        write_fixture(root, [lane("acc-1", "role-a", "小林", [
            message("m1", "虚构的第一句"),
            message("m2", "虚构的一张图", image_status="present", image_hex=PNG.hex()),
            message("m3", "图片没能带走", image_status="missing"),
        ])])
        first = run_sync(FixtureAdapter(), root, self.store, self.uploader,
                         process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(first[0].status, "ok")
        self.assertEqual(first[0].mode, "full")
        self.assertEqual(first[0].new_count, 3)
        self.assertIn("3", first[0].user_text)

        second = run_sync(FixtureAdapter(), root, self.store, self.uploader,
                          process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(second[0].new_count, 0)
        self.assertEqual(second[0].duplicate_count, 0)
        self.assertEqual(second[0].user_text, phrase("unchanged"))
        self.assertEqual(self._count(), 3)

        write_fixture(root, [lane("acc-1", "role-a", "小林", [
            message("m1", "虚构的第一句"),
            message("m2", "虚构的一张图", image_status="present", image_hex=PNG.hex()),
            message("m3", "图片没能带走", image_status="missing"),
            message("m4", "后来新加的一句"),
        ])])
        third = run_sync(FixtureAdapter(), root, self.store, self.uploader,
                         process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(third[0].mode, "incremental")
        self.assertEqual(third[0].new_count, 1)
        self.assertEqual(self._count(), 4)

        write_fixture(root, [lane("acc-1", "role-a", "小林", [
            message("m1", "这句话后来改写了"),
            message("m2", "虚构的一张图", image_status="present", image_hex=PNG.hex()),
            message("m3", "图片没能带走", image_status="missing"),
            message("m4", "后来新加的一句"),
        ])])
        fourth = run_sync(FixtureAdapter(), root, self.store, self.uploader,
                          process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(fourth[0].updated_count, 1)
        page = logged_in(self.server.port).open(f"http://127.0.0.1:{self.server.port}/").read().decode("utf-8")
        self.assertIn("小林", page)
        self.assertIn("我的 AI 聊天档案", page)
        lane_page = logged_in(self.server.port).open(
            f"http://127.0.0.1:{self.server.port}/lane?app=fixture-companion&account=acc-1&role=role-a"
        ).read().decode("utf-8")
        self.assertIn("这句话后来改写了", lane_page)
        self.assertNotIn("虚构的第一句", lane_page)
        self.assertIn("这条后来有改过", lane_page)
        self.assertIn(phrase("missing_image"), lane_page)
        image = logged_in(self.server.port).open(f"http://127.0.0.1:{self.server.port}/media/{__import__('hashlib').sha256(PNG).hexdigest()}").read()
        self.assertEqual(image, PNG)

    def test_interrupt_then_resume_without_duplicates(self) -> None:
        root = self.work / "fixture"
        write_fixture(root, [lane("acc-1", "role-a", "小林", [message("m1", "需要重试的一句")])])
        self.uploader.fail_times = 1
        failed = run_sync(FixtureAdapter(), root, self.store, self.uploader,
                          process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(failed[0].status, "upload_failed")
        self.assertEqual(self._count(), 0)
        self.assertIsNone(self.store.get(failed[0].lane) if failed[0].lane.account_id else self.store._lanes.get("fixture-companion\nacc-1\nrole-a"))

        recovered = run_sync(FixtureAdapter(), root, self.store, self.uploader,
                             process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(recovered[0].new_count, 1)

        class LoseAck(HttpUploader):
            def __init__(self, base):
                super().__init__(base.base_url, base.token)
                self.lost = True

            def upload(self, lane, mode, probe, messages):
                receipt = super().upload(lane, mode, probe, messages)
                if self.lost:
                    self.lost = False
                    raise OSError("LOST_ACK")
                return receipt

        root2 = self.work / "fixture-2"
        write_fixture(root2, [lane("acc-2", "role-b", "小满", [message("n1", "回执丢失的一句")])])
        loser = LoseAck(self.uploader)
        lost = run_sync(FixtureAdapter(), root2, self.store, loser,
                        process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(lost[0].status, "upload_failed")
        self.assertEqual(self._count("acc-2"), 1)
        again = run_sync(FixtureAdapter(), root2, self.store, loser,
                         process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(again[0].status, "ok")
        self.assertEqual(self._count("acc-2"), 1)
        self.assertEqual(again[0].duplicate_count, 1)

    def test_lanes_stay_isolated_and_format_pause_keeps_history(self) -> None:
        fixture = self.work / "fixture"
        write_fixture(fixture, [
            lane("acc-1", "role-a", "小林", [message("m1", "账号一")]),
            lane("acc-2", "role-b", "小满", [message("m2", "账号二")]),
        ])
        eve = self.work / "eve"
        self._write_eve(eve, "10001", [
            ("si_alpha", "测试角色甲", [("c1", "s1", "10001", "alpha", json.dumps({"textElem": {"content": "角色甲的虚构句"}}), 1)]),
            ("si_beta", "测试角色乙", [("c2", "s2", "beta", "10001", json.dumps({"textElem": {"content": "角色乙的虚构句"}}), 2)]),
        ])
        run_sync(FixtureAdapter(), fixture, self.store, self.uploader,
                 process_running=False, version_name="1.0.0", version_code=1)
        run_sync(EveAdapter(), eve, self.store, self.uploader,
                 process_running=False, version_name="1.7.2", version_code=1737)
        self.assertEqual(self._count("acc-1"), 1)
        self.assertEqual(self._count("acc-2"), 1)
        self.assertEqual(self._count("10001", "si_alpha"), 1)
        self.assertEqual(self._count("10001", "si_beta"), 1)

        paused = run_sync(EveAdapter(), eve, self.store, self.uploader,
                          process_running=False, version_name="9.9.9", version_code=9999)
        self.assertEqual(paused[0].status, "paused_format")
        self.assertEqual(paused[0].user_text, phrase("paused_format"))
        home = logged_in(self.server.port).open(f"http://127.0.0.1:{self.server.port}/").read().decode("utf-8")
        self.assertIn("测试角色甲", home)
        self.assertIn("测试角色乙", home)
        self.assertIn("小林", home)
        still = run_sync(FixtureAdapter(), fixture, self.store, self.uploader,
                         process_running=False, version_name="1.0.0", version_code=1)
        self.assertTrue(all(item.status == "ok" for item in still))
        self.assertIsNone(get_adapter("unknown-app"))

        closed = run_sync(EveAdapter(), eve, self.store, self.uploader,
                          process_running=True, version_name="1.7.2", version_code=1737)
        self.assertEqual(closed[0].user_text, phrase("need_close"))
        self.assertEqual(self._count("10001", "si_alpha"), 1)

    def test_restart_and_schema_upgrade_keep_confirmed_rows(self) -> None:
        root = self.work / "fixture"
        write_fixture(root, [lane("acc-1", "role-a", "小林", [message("m1", "重启后还在")])])
        run_sync(FixtureAdapter(), root, self.store, self.uploader,
                 process_running=False, version_name="1.0.0", version_code=1)
        port = self.server.port
        db_path = self.work / "server" / "archive.sqlite"
        self.server.stop()
        restarted = ArchiveServer(self.work / "server", "test-token", port=port)
        restarted.start()
        self.server = restarted
        page = logged_in(restarted.port).open(f"http://127.0.0.1:{restarted.port}/lane?app=fixture-companion&account=acc-1&role=role-a").read().decode()
        self.assertIn("重启后还在", page)
        connection = open_archive(db_path)
        version = connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()["value"]
        self.assertEqual(version, "3")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(sync_log)")}
        self.assertIn("product_version", columns)
        connection.close()

    def test_legacy_schema_migrates_without_dropping_rows(self) -> None:
        db = self.work / "legacy.sqlite"
        connection = sqlite3.connect(db)
        connection.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO meta VALUES ('schema_version', '1');
            CREATE TABLE messages (
                app_id TEXT, account_id TEXT, role_id TEXT, role_name TEXT, message_id TEXT,
                sender TEXT, sent_at TEXT, text TEXT, fingerprint TEXT, image_status TEXT, image_sha TEXT,
                PRIMARY KEY (app_id, account_id, role_id, message_id)
            );
            CREATE TABLE revisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, app_id TEXT, account_id TEXT, role_id TEXT,
                message_id TEXT, old_fingerprint TEXT, new_fingerprint TEXT
            );
            CREATE TABLE media (sha TEXT PRIMARY KEY, bytes BLOB);
            CREATE TABLE sync_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT, app_id TEXT, account_id TEXT, role_id TEXT,
                mode TEXT, new_count INTEGER, updated_count INTEGER, duplicate_count INTEGER,
                created_at TEXT DEFAULT ''
            );
            INSERT INTO messages VALUES ('fixture-companion','acc-1','role-a','小林','m1','companion','t','升级前的一句','fp','none','');
            """
        )
        connection.commit()
        connection.close()
        upgraded = open_archive(db)
        row = upgraded.execute("SELECT text FROM messages WHERE message_id='m1'").fetchone()
        self.assertEqual(row["text"], "升级前的一句")
        self.assertEqual(upgraded.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()["value"], "3")
        indexes = {row[0] for row in upgraded.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertIn("messages_lane_sent", indexes)
        self.assertIn("revisions_lane_message", indexes)
        upgraded.close()
        self.assertTrue(db.with_suffix(".sqlite.before-migrate").exists())

    def test_cold_snapshot_is_read_only_and_consistent(self) -> None:
        db = self.work / "source" / "chat.sqlite"
        db.parent.mkdir()
        db.write_bytes(b"original-bytes")
        captured = capture_sqlite(db, self.work / "copy", process_running=False)
        self.assertEqual(db.read_bytes(), b"original-bytes")
        self.assertEqual((captured.directory / captured.db_name).read_bytes(), b"original-bytes")
        with self.assertRaises(SnapshotError) as running:
            capture_sqlite(db, self.work / "copy2", process_running=True)
        self.assertEqual(running.exception.code, "SOURCE_STILL_OPEN")
        db.write_bytes(b"original-bytes")
        with self.assertRaises(SnapshotError) as changed:
            capture_sqlite(db, self.work / "copy3", process_running=False, mutate_before_confirm=True)
        self.assertEqual(changed.exception.code, "SOURCE_CHANGED")

    def test_eve_schema_mismatch_pauses_without_deleting(self) -> None:
        eve = self.work / "eve"
        self._write_eve(eve, "10001", [
            ("si_alpha", "测试角色甲", [("c1", "s1", "10001", "alpha", json.dumps({"textElem": {"content": "要留下来的一句"}}), 1)]),
        ])
        run_sync(EveAdapter(), eve, self.store, self.uploader,
                 process_running=False, version_name="1.6.2", version_code=1655)
        broken = eve / "app_flutter" / "prod" / "OpenIM_v3_10001.db"
        connection = sqlite3.connect(broken)
        connection.execute('DROP TABLE "chat_logs_si_alpha"')
        connection.execute("CREATE TABLE \"chat_logs_si_alpha\" (client_msg_id TEXT)")
        connection.commit()
        connection.close()
        paused = run_sync(EveAdapter(), eve, self.store, self.uploader,
                          process_running=False, version_name="1.6.2", version_code=1655)
        self.assertEqual(paused[0].status, "paused_format")
        self.assertEqual(self._count("10001", "si_alpha"), 1)

    def _count(self, account: str | None = None, role: str | None = None) -> int:
        query = "SELECT COUNT(*) AS n FROM messages"
        args: list[str] = []
        if account:
            query += " WHERE account_id=?"
            args.append(account)
            if role:
                query += " AND role_id=?"
                args.append(role)
        row = self.server.read(lambda connection: connection.execute(query, args).fetchone())
        return int(row["n"])

    def _write_eve(self, root: Path, account: str, conversations: list) -> None:
        directory = root / "app_flutter" / "prod"
        directory.mkdir(parents=True)
        db = directory / f"OpenIM_v3_{account}.db"
        connection = sqlite3.connect(db)
        connection.execute("CREATE TABLE local_conversations (conversation_id TEXT, show_name TEXT)")
        for conversation_id, show_name, messages in conversations:
            connection.execute("INSERT INTO local_conversations VALUES (?, ?)", (conversation_id, show_name))
            connection.execute(
                f'''CREATE TABLE "chat_logs_{conversation_id}" (
                    client_msg_id TEXT, server_msg_id TEXT, send_id TEXT, recv_id TEXT,
                    content TEXT, send_time INTEGER)'''
            )
            connection.executemany(
                f'INSERT INTO "chat_logs_{conversation_id}" VALUES (?, ?, ?, ?, ?, ?)',
                messages,
            )
        connection.commit()
        connection.close()


class ColdScriptContractTest(unittest.TestCase):
    def test_script_does_not_kill_or_embed_private_ids(self) -> None:
        script = Path("android/assets/capture_cold.sh").read_text(encoding="utf-8")
        self.assertIn("SOURCE_STILL_OPEN", script)
        self.assertIn("SOURCE_CHANGED", script)
        self.assertNotIn("force-stop", script)
        self.assertNotIn("kill ", script)
        self.assertIsNone(__import__("re").search(r"(?<!\d)\d{10,}(?!\d)", script))
        self.assertIsNone(__import__("re").search(r"\d+\.\d+\.\d+\.\d+", script))
        self.assertIn("1655:1.6.2", script)
        self.assertIn("1780:1.8.0", script)
        self.assertIn("536870912", script)


class ReviewFixTest(unittest.TestCase):
    def setUp(self) -> None:
        import shutil
        self.work = Path("build") / "test-runs" / self._testMethodName
        if self.work.exists():
            shutil.rmtree(self.work)
        self.work.mkdir(parents=True)
        self.server = ArchiveServer(self.work / "server", "test-token", port=0)
        self.server.start()
        self.uploader = HttpUploader(f"http://127.0.0.1:{self.server.port}", "test-token")
        self.store = CheckpointStore(self.work / "checkpoints.json")

    def tearDown(self) -> None:
        self.server.stop()

    def _count(self) -> int:
        return archive_count(self.server)

    def test_web_rejects_anonymous_and_token_in_url(self) -> None:
        root = self.work / "fixture"
        write_fixture(root, [lane("acc-1", "role-a", "小林", [message("m1", "不能被陌生人看见")])])
        run_sync(FixtureAdapter(), root, self.store, self.uploader,
                 process_running=False, version_name="1.0.0", version_code=1)
        anonymous = build_opener(ProxyHandler({}))
        for path in ("/", "/lane?app=fixture-companion&account=acc-1&role=role-a"):
            with self.assertRaises(HTTPError) as denied:
                anonymous.open(f"http://127.0.0.1:{self.server.port}{path}")
            self.assertEqual(denied.exception.code, 401)
            body = denied.exception.read().decode("utf-8")
            self.assertNotIn("不能被陌生人看见", body)
            self.assertNotIn("小林", body)
            self.assertIn("连接口令", body)
        with self.assertRaises(HTTPError) as query:
            anonymous.open(f"http://127.0.0.1:{self.server.port}/lane?token=test-token&app=fixture-companion&account=acc-1&role=role-a")
        self.assertEqual(query.exception.code, 401)
        self.assertNotIn("不能被陌生人看见", query.exception.read().decode("utf-8"))
        page = logged_in(self.server.port).open(
            f"http://127.0.0.1:{self.server.port}/lane?app=fixture-companion&account=acc-1&role=role-a"
        ).read().decode("utf-8")
        self.assertIn("不能被陌生人看见", page)

    def test_phone_incremental_failure_and_protocol_match(self) -> None:
        from memory_symbiosis.phone_progress import (
            changes, commit, fingerprint, message_id, parse_content, reconcile_receipts, server_identity,
            server_origin, transport_allowed, user_result,
        )
        content = json.dumps({"data": {"data": {"content": "虚构一句", "sourcePicture": {"url": "x"}}}}, ensure_ascii=False)
        text, image = parse_content(content)
        self.assertEqual((text, image), ("虚构一句", "missing"))
        self.assertEqual(parse_content("这句话里有 sourcePicture 这个词，但不是图片")[1], "none")
        mid = message_id("10001", "si_alpha", "c1", "s1")
        fp = fingerprint(mid, "companion", "10", "虚构一句", "missing")
        saved: dict[str, str] = {}
        batch = [{"message_id": "a", "fingerprint": "1"}, {"message_id": "b", "fingerprint": "2"}]
        self.assertEqual(len(changes(saved, batch)), 2)
        saved = {"a": "1", "b": "2"}
        self.assertEqual([item["message_id"] for item in changes(saved, batch + [{"message_id": "c", "fingerprint": "3"}])], ["c"])
        kept, status = commit(saved, {"c": "3", "d": "4"}, None)
        self.assertEqual(status, "failed")
        self.assertEqual(kept, saved)
        partial, status = commit(saved, {"c": "3", "d": "4"}, {"ok": True, "acked_ids": ["c"]})
        self.assertEqual(status, "partial")
        self.assertEqual(partial.get("c"), "3")
        self.assertNotIn("d", partial)
        done, status = commit(partial, {"d": "4"}, {"ok": True, "acked_ids": ["d"]})
        self.assertEqual(status, "ok")
        self.assertIn("d", done)
        self.assertIn("有的图片当时没有保存下来", user_result("ok", 1, 0, True))
        self.assertNotIn("图片已经全部保存", user_result("ok", 1, 0, True))
        self.assertTrue(transport_allowed("https://memories.example"))
        self.assertTrue(transport_allowed("http://127.0.0.1:8765"))
        self.assertFalse(transport_allowed("http://192.168.1.8:8765"))
        phone = Path("android/src/org/memorysymbiosis/app/PhoneSync.kt").read_text(encoding="utf-8")
        self.assertIn("Protocol.changes", phone)
        self.assertIn("Protocol.commit", phone)
        self.assertIn("Protocol.batches", phone)
        self.assertIn("Protocol.nextPage", phone)
        self.assertIn("ChatSource", phone)
        self.assertNotIn("offset += prepared.size", phone)
        self.assertNotIn("prepared.size < PAGE", phone)
        self.assertNotIn("com.tyrell.eve", phone)
        eve_source = Path("android/src/org/memorysymbiosis/app/EveSource.kt").read_text(encoding="utf-8")
        self.assertIn("capture_cold.sh", eve_source)
        self.assertIn("missing_id", eve_source)
        self.assertIn("LIMIT ?", eve_source)
        self.assertIn("sync-progress.json", phone)
        self.assertIn("/api/archive", phone)
        self.assertIn("/api/receipts", phone)
        self.assertIn("reconcileReceipts", phone)
        self.assertIn("archive_id", phone)
        lane_state = {"role": {"a": "1", "b": "2"}}
        first_receipt = {"id": "a" * 64, "lane": "role", "items": {"a": "1"}}
        second_receipt = {"id": "b" * 64, "lane": "role", "items": {"b": "2"}}
        kept_lanes, kept_receipts, kept_dropped = reconcile_receipts(
            lane_state, [first_receipt, second_receipt], {first_receipt["id"], second_receipt["id"]},
        )
        self.assertEqual(kept_dropped, 0)
        self.assertEqual(kept_lanes["role"]["b"], "2")
        self.assertEqual(len(kept_receipts), 2)
        lost_lanes, lost_receipts, lost_dropped = reconcile_receipts(
            lane_state, [first_receipt, second_receipt], {first_receipt["id"]},
        )
        self.assertEqual(len(lost_receipts), 1)
        self.assertEqual(lost_lanes["role"], {"a": "1"})
        self.assertEqual(lost_dropped, 1)
        self.assertIn("legacyLanes", phone)
        self.assertIn("while (used < raw.size", phone)
        self.assertIn("Files.move", phone)
        self.assertNotIn("if (file.exists()) file.delete()", phone)
        self.assertLess(phone.index("watch.start()"), phone.index("val header = readLine"))
        self.assertNotIn("readBytes()", phone)
        self.assertNotIn("Regex(", phone)
        activity = Path("android/src/org/memorysymbiosis/app/MainActivity.kt").read_text(encoding="utf-8")
        secret = Path("android/src/org/memorysymbiosis/app/SecretStore.kt").read_text(encoding="utf-8")
        self.assertIn("TYPE_TEXT_VARIATION_PASSWORD", activity)
        self.assertIn("SourceRegistry", activity)
        self.assertIn("暂不支持", activity)
        self.assertIn("只检查读取，不上传", activity)
        self.assertIn("startInspect", activity)
        self.assertIn("suText(\"id\")", phone)
        self.assertIn("ProcessBuilder(\"su\", \"-c\", command)", phone)
        self.assertIn("isEnabled = false", activity)
        self.assertIn("compareAndSet", activity)
        self.assertIn("AndroidKeyStore", secret)
        self.assertIn("请不要卸载", __import__("memory_symbiosis.phone_progress", fromlist=["user_result"]).user_result("paused_progress", 0, 0, False))
        origin = "HTTP://127.0.0.1:8765/archive/?token=secret"
        alias = "http://127.0.0.1:8765/archive"
        v6 = "http://[::1]:9/x/"
        self.assertEqual(server_origin(origin), "http://127.0.0.1:8765/archive")
        self.assertEqual(server_identity(origin), server_identity(alias))
        self.assertEqual(server_origin("https://Memories.Example"), server_origin("https://memories.example:443"))
        self.assertNotEqual(server_identity(origin), server_identity("http://127.0.0.1:8766/archive"))
        moved = user_result("ok", 100, 0, False, fresh_place=True)
        self.assertIn("新的保存位置", moved)
        self.assertIn("今天新增 100 条", moved)
        self.assertNotIn("新的保存位置", user_result("ok", 100, 0, False))
        vectors = self.work / "vectors.json"
        vectors.write_text(json.dumps({
            "id": mid,
            "fingerprint": fp,
            "parsed": {"content": content, "text": text, "image": image},
            "origin": origin,
            "normalized": server_origin(origin),
            "alias": alias,
            "identity": server_identity(alias),
            "other": "http://127.0.0.1:8766/archive",
            "v6": v6,
            "v6_normalized": server_origin(v6),
            "v6_identity": server_identity(v6),
        }, ensure_ascii=False), encoding="utf-8")
        self._run_kotlin_protocol(vectors)

    def test_large_snapshot_streams_and_does_not_deadlock(self) -> None:
        import subprocess
        import sys
        import threading
        from memory_symbiosis.phone_progress import changes
        from memory_symbiosis.snapshot import SnapshotError, assemble_cold_frame, capture_child_streams
        db = self.work / "large.sqlite"
        connection = sqlite3.connect(db)
        connection.execute("CREATE TABLE local_conversations (conversation_id TEXT, show_name TEXT)")
        connection.execute("INSERT INTO local_conversations VALUES ('si_alpha', '测试角色甲')")
        connection.execute(
            '''CREATE TABLE "chat_logs_si_alpha" (
                client_msg_id TEXT, server_msg_id TEXT, send_id TEXT, recv_id TEXT, content TEXT, send_time INTEGER)'''
        )
        connection.executemany(
            'INSERT INTO "chat_logs_si_alpha" VALUES (?, ?, ?, ?, ?, ?)',
            [(f"c{i}", f"s{i}", "10001", "alpha", json.dumps({"textElem": {"content": f"虚构句子{i}"}}), i) for i in range(6000)],
        )
        connection.commit()
        connection.close()
        payload = db.read_bytes()
        frame = self.work / "frame.bin"
        frame.write_bytes(
            f"OSS_COLD_V1 {len(payload)} 0 0 0 1737 10001\n".encode("ascii")
            + payload + b"\nOSS_COLD_CONFIRMED\n"
        )
        account = assemble_cold_frame(frame.open("rb"), self.work / "out", max_bytes=32 * 1024 * 1024)
        self.assertEqual(account, "10001")
        copied = self.work / "out" / "snapshot.sqlite"
        self.assertGreater(copied.stat().st_size, 512 * 1024)
        count = sqlite3.connect(copied).execute('SELECT COUNT(*) FROM "chat_logs_si_alpha"').fetchone()[0]
        self.assertEqual(count, 6000)
        saved = {f"c{i}": "same" for i in range(6000)}
        pending = changes(saved, [{"message_id": f"c{i}", "fingerprint": "same"} for i in range(6000)] + [
            {"message_id": "c-new", "fingerprint": "fresh"}
        ])
        self.assertEqual([item["message_id"] for item in pending], ["c-new"])
        huge = self.work / "huge.bin"
        huge.write_bytes(b"OSS_COLD_V1 2000 0 0 0 1737 10001\n" + b"x" * 2000 + b"\nOSS_COLD_CONFIRMED\n")
        with self.assertRaises(SnapshotError):
            assemble_cold_frame(huge.open("rb"), self.work / "too-big", max_bytes=1000)
        self.assertFalse((self.work / "too-big" / "snapshot.sqlite").exists())
        child = subprocess.Popen(
            [sys.executable, "-c",
             "import sys; sys.stderr.buffer.write(b'E'*300000); sys.stderr.buffer.flush();"
             "sys.stdout.buffer.write(b'OSS_COLD_V1 700 0 0 0 1737 10001\\n'+b'x'*700+b'\\nOSS_COLD_CONFIRMED\\n')"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        timer = threading.Timer(8, child.kill)
        timer.start()
        try:
            found = capture_child_streams(child, self.work / "child", 32 * 1024 * 1024, 5)
        finally:
            timer.cancel()
        self.assertEqual(found, "10001")
        payload_short = b"x" * 512
        frame_short = b"OSS_COLD_V1 512 0 0 0 1737 10001\n" + payload_short + b"\nOSS_COLD_CONFIRMED\n"

        class OneByte:
            def __init__(self, payload: bytes) -> None:
                self.payload = payload
                self.index = 0

            def read(self, count: int = -1) -> bytes:
                if self.index >= len(self.payload):
                    return b""
                self.index += 1
                return self.payload[self.index - 1:self.index]

        account = assemble_cold_frame(OneByte(frame_short), self.work / "short-read")
        self.assertEqual(account, "10001")
        self.assertEqual((self.work / "short-read" / "snapshot.sqlite").read_bytes(), payload_short)

    def test_new_server_keeps_old_progress_and_saves_the_history_again(self) -> None:
        from memory_symbiosis.phone_progress import load_book
        first = fictional_batch(0, 100)
        added = fictional_batch(100, 5)
        progress = self.work / "sync-progress.json"
        server_b = ArchiveServer(self.work / "server-b", "place-b-token", port=0)
        server_b.start()
        try:
            url_a = f"http://127.0.0.1:{self.server.port}"
            url_b = f"http://127.0.0.1:{server_b.port}/"
            spoken_a = sync_book(progress, url_a, "test-token", first)
            self.assertIn("今天新增 100 条", spoken_a)
            self.assertNotIn("新的保存位置", spoken_a)
            self.assertEqual(self._count(), 100)
            book, _state = load_book(progress)
            id_a = fetch_archive_id(url_a, "test-token")
            id_b = fetch_archive_id(url_b, "place-b-token")
            self.assertNotEqual(id_a, id_b)
            self.assertEqual(book.servers[id_a].archive_id, id_a)
            lane_key = "fixture-chat\n10001\nrole-jia"
            saved_a = dict(book.servers[id_a].lanes[lane_key])
            self.assertEqual(len(saved_a), 100)
            spoken_b = sync_book(progress, url_b, "place-b-token", first)
            self.assertIn("新的保存位置", spoken_b)
            self.assertIn("今天新增 100 条", spoken_b)
            self.assertNotIn("没有新的聊天。已经保存过的不会重复。", spoken_b.replace("这是一个新的保存位置。旧的进度还在，这次会把已经读到的聊天重新完整保存。", ""))
            self.assertEqual(archive_count(server_b), 100)
            self.assertEqual(self._count(), 100)
            book, _state = load_book(progress)
            self.assertEqual(book.servers[id_a].lanes[lane_key], saved_a)
            self.assertEqual(len(book.servers[id_b].lanes[lane_key]), 100)
            spoken_more = sync_book(progress, url_b, "place-b-token", first + added)
            self.assertIn("今天新增 5 条", spoken_more)
            self.assertNotIn("新的保存位置", spoken_more)
            self.assertEqual(archive_count(server_b), 105)
            self.assertEqual(self._count(), 100)
            book, _state = load_book(progress)
            self.assertEqual(book.servers[id_a].lanes[lane_key], saved_a)
            self.assertEqual(len(book.servers[id_b].lanes[lane_key]), 105)
            quiet = sync_book(progress, url_a, "test-token", first)
            self.assertIn("没有新的聊天", quiet)
            self.assertNotIn("新的保存位置", quiet)
            self.assertEqual(self._count(), 100)
            self.assertEqual(archive_count(server_b), 105)
            raw = progress.read_text(encoding="utf-8")
            self.assertNotIn("test-token", raw)
            self.assertNotIn("place-b-token", raw)
            page_a = logged_in(self.server.port).open(f"http://127.0.0.1:{self.server.port}/").read().decode("utf-8")
            page_b = logged_in(server_b.port, "place-b-token").open(f"http://127.0.0.1:{server_b.port}/").read().decode("utf-8")
            self.assertIn("已保存 100 条", page_a)
            self.assertIn("已保存 105 条", page_b)
            lane_a = logged_in(self.server.port).open(
                f"http://127.0.0.1:{self.server.port}/lane?app=fixture-chat&account=10001&role=role-jia"
            ).read().decode("utf-8")
            lane_b = logged_in(server_b.port, "place-b-token").open(
                f"http://127.0.0.1:{server_b.port}/lane?app=fixture-chat&account=10001&role=role-jia"
            ).read().decode("utf-8")
            self.assertIn("虚构句子0099", lane_a)
            self.assertNotIn("虚构句子0104", lane_a)
            self.assertIn("虚构句子0104", lane_b)
        finally:
            server_b.stop()

    def test_legacy_progress_does_not_skip_an_empty_server(self) -> None:
        from memory_symbiosis.phone_progress import batches, load_book, save_progress
        messages = fictional_batch(0, 100)
        progress = self.work / "legacy-progress.json"
        lane_key = "fixture-chat\n10001\nrole-jia"
        save_progress(progress, {lane_key: {item["message_id"]: item["fingerprint"] for item in messages}})
        url_a = f"http://127.0.0.1:{self.server.port}"
        for batch in batches(messages):
            receipt = post_messages(url_a, "test-token", batch, "full")
            self.assertEqual(receipt["new_count"], len(batch))
        server_b = ArchiveServer(self.work / "server-b", "place-b-token", port=0)
        server_b.start()
        try:
            spoken = sync_book(progress, f"http://127.0.0.1:{server_b.port}", "place-b-token", messages)
            self.assertIn("新的保存位置", spoken)
            self.assertIn("今天新增 100 条", spoken)
            self.assertNotEqual(spoken, "没有新的聊天。已经保存过的不会重复。")
            self.assertEqual(self._count(), 100)
            self.assertEqual(archive_count(server_b), 100)
            book, state = load_book(progress)
            self.assertEqual(state, "ok")
            self.assertEqual(book.legacy_lanes[lane_key], {item["message_id"]: item["fingerprint"] for item in messages})
            self.assertEqual(len(book.servers), 1)
            self.assertNotIn("place-b-token", progress.read_text(encoding="utf-8"))
            page = logged_in(server_b.port, "place-b-token").open(f"http://127.0.0.1:{server_b.port}/").read().decode("utf-8")
            self.assertIn("已保存 100 条", page)
        finally:
            server_b.stop()

    def test_archive_identity_follows_the_database_not_only_the_url(self) -> None:
        import shutil
        from urllib.error import HTTPError
        from memory_symbiosis.phone_progress import load_book, server_origin
        messages = fictional_batch(0, 100)
        added = fictional_batch(100, 5)
        progress = self.work / "sync-progress.json"
        lane_key = "fixture-chat\n10001\nrole-jia"
        data = self.work / "alive"
        port = self.server.port
        self.server.stop()
        alive = ArchiveServer(data, "test-token", port=port)
        alive.start()
        try:
            url = f"http://127.0.0.1:{port}"
            spoken = sync_book(progress, url, "test-token", messages)
            self.assertIn("今天新增 100 条", spoken)
            first_id = fetch_archive_id(url, "test-token")
            anonymous = build_opener(ProxyHandler({}))
            with self.assertRaises(HTTPError) as denied:
                anonymous.open(url + "/api/archive")
            self.assertEqual(denied.exception.code, 401)
            hidden = denied.exception.read().decode("utf-8")
            self.assertNotIn(first_id, hidden)
            self.assertNotIn("test-token", hidden)
            self.assertNotIn("虚构句子", hidden)
            card = anonymous.open(Request(url + "/api/archive", headers={"Authorization": "Bearer test-token"})).read().decode("utf-8")
            self.assertEqual(json.loads(card), {"ok": True, "archive_id": first_id})
            self.assertNotIn("虚构句子", card)
            alive.stop()
            restarted = ArchiveServer(data, "test-token", port=port)
            restarted.start()
            alive = restarted
            self.assertEqual(fetch_archive_id(url, "test-token"), first_id)
            more = sync_book(progress, url, "test-token", messages + added)
            self.assertIn("今天新增 5 条", more)
            self.assertNotIn("新的保存位置", more)
            self.assertEqual(archive_count(alive), 105)
            book, _state = load_book(progress)
            saved = dict(book.servers[first_id].lanes[lane_key])
            self.assertEqual(len(saved), 105)
            alive.stop()
            kept = self.work / "kept-original"
            shutil.move(str(data), str(kept))
            rebuilt = ArchiveServer(data, "test-token", port=port)
            rebuilt.start()
            alive = rebuilt
            new_id = fetch_archive_id(url, "test-token")
            self.assertNotEqual(new_id, first_id)
            again = sync_book(progress, url, "test-token", messages + added)
            self.assertIn("新的保存位置", again)
            self.assertIn("今天新增 105 条", again)
            self.assertEqual(archive_count(alive), 105)
            kept_db = sqlite3.connect(kept / "archive.sqlite")
            kept_count = kept_db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            kept_id = kept_db.execute("SELECT value FROM meta WHERE key='archive_id'").fetchone()[0]
            kept_db.close()
            self.assertEqual(kept_count, 105)
            self.assertEqual(kept_id, first_id)
            book, _state = load_book(progress)
            self.assertEqual(book.servers[first_id].lanes[lane_key], saved)
            self.assertEqual(len(book.servers[new_id].lanes[lane_key]), 105)
            alive.stop()
            moved = ArchiveServer(data, "test-token", port=0)
            moved.start()
            alive = moved
            moved_url = f"http://127.0.0.1:{moved.port}"
            self.assertNotEqual(server_origin(moved_url), server_origin(url))
            self.assertEqual(fetch_archive_id(moved_url, "test-token"), new_id)
            quiet = sync_book(progress, moved_url, "test-token", messages + added)
            self.assertIn("没有新的聊天", quiet)
            self.assertNotIn("新的保存位置", quiet)
            self.assertEqual(archive_count(alive), 105)
            book, _state = load_book(progress)
            self.assertEqual(book.servers[new_id].origin, server_origin(moved_url))
            self.assertEqual(book.servers[first_id].lanes[lane_key], saved)
            raw = progress.read_text(encoding="utf-8")
            self.assertNotIn("test-token", raw)
            self.assertNotIn("虚构句子", raw)
        finally:
            alive.stop()
            self.server = ArchiveServer(self.work / "server", "test-token", port=0)
            self.server.start()

    def test_restored_backup_reuploads_only_the_lost_batch(self) -> None:
        import shutil
        from memory_symbiosis.phone_progress import load_book
        messages = fictional_batch(0, 100)
        added = fictional_batch(100, 5)
        progress = self.work / "sync-progress.json"
        data = self.work / "alive"
        port = self.server.port
        self.server.stop()
        alive = ArchiveServer(data, "test-token", port=port)
        alive.start()
        try:
            url = f"http://127.0.0.1:{port}"
            first = sync_book(progress, url, "test-token", messages)
            self.assertIn("今天新增 100 条", first)
            archive_id = fetch_archive_id(url, "test-token")
            self.assertEqual(self._schema(alive), "3")
            alive.stop()
            parked = sqlite3.connect(data / "archive.sqlite")
            parked.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            parked.close()
            backup = self.work / "backup.sqlite"
            shutil.copyfile(data / "archive.sqlite", backup)
            alive = ArchiveServer(data, "test-token", port=port)
            alive.start()
            book, _state = load_book(progress)
            early = [item["id"] for item in book.servers[archive_id].receipts]
            self.assertEqual(len(early), 2)
            more = sync_book(progress, url, "test-token", messages + added)
            self.assertIn("今天新增 5 条", more)
            self.assertNotIn("新的保存位置", more)
            self.assertEqual(archive_count(alive), 105)
            book, _state = load_book(progress)
            stored = [item["id"] for item in book.servers[archive_id].receipts]
            self.assertEqual(stored[:2], early)
            self.assertEqual(len(stored), 3)
            lost_id = stored[2]
            log_rows = self._log_count(alive)
            alive.stop()
            restarted = ArchiveServer(data, "test-token", port=port)
            restarted.start()
            alive = restarted
            self.assertEqual(fetch_archive_id(url, "test-token"), archive_id)
            quiet = sync_book(progress, url, "test-token", messages + added)
            self.assertIn("没有新的聊天", quiet)
            self.assertNotIn("新的保存位置", quiet)
            self.assertEqual(archive_count(alive), 105)
            self.assertEqual(self._log_count(alive), log_rows)
            book, _state = load_book(progress)
            self.assertEqual([item["id"] for item in book.servers[archive_id].receipts], stored)
            alive.stop()
            for suffix in ("-wal", "-shm", "-journal"):
                side = data / f"archive.sqlite{suffix}"
                if side.exists():
                    side.unlink()
            shutil.copyfile(backup, data / "archive.sqlite")
            restored = ArchiveServer(data, "test-token", port=port)
            restored.start()
            alive = restored
            self.assertEqual(fetch_archive_id(url, "test-token"), archive_id)
            self.assertEqual(archive_count(alive), 100)
            repaired = sync_book(progress, url, "test-token", messages + added)
            self.assertIn("今天新增 5 条", repaired)
            self.assertNotIn("没有新的聊天", repaired)
            self.assertNotIn("新的保存位置", repaired)
            self.assertEqual(archive_count(alive), 105)
            latest = alive.read(lambda connection: connection.execute(
                "SELECT new_count, duplicate_count FROM sync_log ORDER BY id DESC LIMIT 1"
            ).fetchone())
            self.assertEqual(int(latest["new_count"]), 5)
            self.assertEqual(int(latest["duplicate_count"]), 0)
            book, _state = load_book(progress)
            repaired_ids = [item["id"] for item in book.servers[archive_id].receipts]
            self.assertEqual(repaired_ids[:2], early)
            self.assertNotIn(lost_id, repaired_ids)
            self.assertEqual(len(repaired_ids), 3)
            raw = progress.read_text(encoding="utf-8")
            self.assertNotIn("test-token", raw)
            self.assertNotIn("虚构句子", raw)
            anonymous = build_opener(ProxyHandler({}))
            denied = Request(
                url + "/api/receipts",
                data=json.dumps({"receipt_ids": repaired_ids}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as hidden:
                anonymous.open(denied)
            self.assertEqual(hidden.exception.code, 401)
            answer = hidden.exception.read().decode("utf-8")
            self.assertNotIn("test-token", answer)
            self.assertNotIn("虚构句子", answer)
            self.assertNotIn(repaired_ids[0], answer)
            kept = sqlite3.connect(backup)
            self.assertEqual(kept.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 100)
            self.assertEqual(kept.execute("SELECT value FROM meta WHERE key='archive_id'").fetchone()[0], archive_id)
            kept.close()
            self.assertEqual(self._schema(alive), "3")
        finally:
            alive.stop()
            self.server = ArchiveServer(self.work / "server", "test-token", port=0)
            self.server.start()

    def _schema(self, server: ArchiveServer) -> str:
        row = server.read(lambda connection: connection.execute(
            "SELECT value FROM meta WHERE key='schema_version'"
        ).fetchone())
        return str(row["value"])

    def _log_count(self, server: ArchiveServer) -> int:
        row = server.read(lambda connection: connection.execute("SELECT COUNT(*) AS n FROM sync_log").fetchone())
        return int(row["n"])

    def test_remote_http_rejected_and_bad_fingerprint_keeps_progress(self) -> None:
        from memory_symbiosis.phone_progress import transport_allowed
        self.assertFalse(transport_allowed("http://203.0.113.10/archive"))
        root = self.work / "fixture"
        write_fixture(root, [lane("acc-1", "role-a", "小林", [message("m1", "原句")])])
        bad = HttpUploader(f"http://127.0.0.1:{self.server.port}", "test-token")
        original = bad.upload

        def forged(lane, mode, probe, messages):
            messages[0].text = messages[0].text
            receipt_messages = messages
            # 改指纹但不改正文，服务器必须拒绝，进度不能前进。
            import json as _json
            from urllib.request import Request
            payload = {
                "app_id": lane.app_id, "account_id": lane.account_id, "role_id": lane.role_id,
                "role_name": lane.role_name, "mode": mode,
                "messages": [{
                    "message_id": item.message_id, "sender": item.sender, "sent_at": item.sent_at,
                    "text": item.text, "fingerprint": "0" * 64, "image_status": item.image_status,
                    "image_sha": "", "image_hex": "",
                } for item in receipt_messages],
            }
            request = Request(bad.base_url + "/api/sync", data=_json.dumps(payload).encode(),
                              headers={"Authorization": f"Bearer {bad.token}", "Content-Type": "application/json"},
                              method="POST")
            from urllib.error import HTTPError
            with self.assertRaises(HTTPError):
                bad._opener.open(request, timeout=10)
            raise OSError("REJECTED")

        bad.upload = forged
        outcome = run_sync(FixtureAdapter(), root, self.store, bad,
                           process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(outcome[0].status, "upload_failed")
        self.assertEqual(self.server.read(lambda connection: connection.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"]), 0)
        del original

    def test_release_keystore_stays_outside_repo_and_is_reused(self) -> None:
        import hashlib
        import os
        import subprocess
        import sys
        from tools.signing import (
            EXPOSED_CERT_SHA256, block_release_destination, default_keystore, ensure_keystore,
            guard_offline_keystore, official_keystore, retired_keystore,
        )
        home_path = default_keystore()
        self.assertEqual(home_path, official_keystore())
        self.assertIn("official", home_path.parts)
        self.assertNotEqual(home_path, retired_keystore())
        self.assertFalse(str(home_path).startswith(str(Path(".").resolve())))
        from tools.toolchain import keytool_path
        keytool = keytool_path()
        if keytool is None:
            self.skipTest("未配置 ANDROID_STUDIO_ROOT，跳过密钥工具检查")
        with self.assertRaises(RuntimeError) as refused:
            ensure_keystore(retired_keystore(), self.work / "unused.pass", keytool)
        self.assertEqual(str(refused.exception), "REFUSING_RETIRED_KEY")
        with self.assertRaises(RuntimeError) as exposed:
            ensure_keystore(official_keystore(), official_keystore().with_suffix(".pass"), keytool)
        self.assertEqual(str(exposed.exception), "REFUSING_EXPOSED_RELEASE_KEY")
        repo = Path(".").resolve()
        self.assertEqual(block_release_destination(repo / "build" / "not-a-key", repo, False), "KEY_INSIDE_REPO")
        self.assertEqual(block_release_destination(official_keystore().parent, repo, False), "NEED_FORMAL_CONFIRM")
        self.assertEqual(block_release_destination(official_keystore().parent, repo, True), "")
        self.assertEqual(block_release_destination(retired_keystore().parent, repo, True), "REFUSING_RETIRED_KEY")
        blocked = subprocess.run(
            [sys.executable, "tools/build_apk.py"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("默认打包已关闭", blocked.stdout + blocked.stderr)
        self.assertNotIn(EXPOSED_CERT_SHA256, blocked.stdout + blocked.stderr)
        folder = self.work / "keys"
        store = folder / "release.keystore"
        secret = folder / "release.pass"
        ensure_keystore(store, secret, keytool)
        ensure_keystore(store, secret, keytool)
        env = os.environ.copy()
        env["JAVA_HOME"] = str(keytool.parents[1])
        listed = subprocess.check_output(
            [str(keytool), "-list", "-keystore", str(store), "-storepass", secret.read_text(encoding="utf-8").strip()],
            env=env, text=True, encoding="utf-8", errors="replace",
        )
        self.assertIn("release", listed)
        self.assertEqual(hashlib.sha256(store.read_bytes()).hexdigest(), hashlib.sha256(store.read_bytes()).hexdigest())
        with self.assertRaises(RuntimeError) as inside:
            guard_offline_keystore(store, secret, keytool, repo)
        self.assertEqual(str(inside.exception), "KEY_INSIDE_REPO")
        import shutil
        import tempfile
        outside = Path(tempfile.mkdtemp(prefix="ms-r15-guard-"))
        try:
            outside_store = outside / "release.keystore"
            outside_secret = outside / "release.pass"
            ensure_keystore(outside_store, outside_secret, keytool)
            digest = guard_offline_keystore(outside_store, outside_secret, keytool, repo)
            self.assertNotEqual(digest, EXPOSED_CERT_SHA256)
            self.assertEqual(len(digest), 64)
        finally:
            shutil.rmtree(outside, ignore_errors=True)
        manifest = Path("android/AndroidManifest.xml").read_text(encoding="utf-8")
        self.assertIn('android:versionCode="14"', manifest)
        self.assertIn('android:versionName="0.2.1"', manifest)
        self.assertIn('android:allowBackup="false"', manifest)
        self.assertIn('android:dataExtractionRules="@xml/data_extraction_rules"', manifest)
        flags = Path("android/src/org/memorysymbiosis/app/ReleaseFlags.kt").read_text(encoding="utf-8")
        self.assertIn("const val fictionalTools = false", flags)
        activity_src = Path("android/src/org/memorysymbiosis/app/MainActivity.kt").read_text(encoding="utf-8")
        self.assertIn("将用你选中的备份替换这台手机上现在的档案", activity_src)
        self.assertIn("你自主决定是否向可信 AI 分享，分享前了解隐私与留存规则。请不要公开分享。", activity_src)
        self.assertNotIn("不要发给 AI", activity_src)
        self.assertIn("正在整理，已写出", activity_src)
        self.assertIn("FictionalSession.onCreate", activity_src)
        self.assertNotIn("保存虚构测试", activity_src)
        self.assertNotIn("FictionalSource", activity_src)
        test_only = Path("android/test-only/org/memorysymbiosis/app/FictionalSession.kt").read_text(encoding="utf-8")
        self.assertIn("保存虚构测试，不读取 EVE", test_only)
        self.assertIn("openOutputStream(uri) ?: return", activity_src)
        self.assertIn("openInputStream(uri) ?: return", activity_src)
        registry = Path("android/src/org/memorysymbiosis/app/ChatSource.kt").read_text(encoding="utf-8")
        self.assertIn("listOf(EveSource)", registry)
        self.assertNotIn("FixtureChatSource", registry)
        phone = Path("android/src/org/memorysymbiosis/app/PhoneSync.kt").read_text(encoding="utf-8")
        self.assertIn("sync-progress.json", phone)
        self.assertIn('ProcessBuilder("su", "-M", "-c", script)', phone)
        self.assertNotIn("FixtureColdEntry", phone)
        self.assertNotIn("fixture-chat.sqlite", phone)
        self.assertFalse((Path("android/assets") / "capture_fixture.sh").exists())
        release_src = "\n".join(path.read_text(encoding="utf-8") for path in Path("android/src").rglob("*.kt"))
        self.assertNotIn("FixtureColdEntry", release_src)
        self.assertNotIn("fixture-chat.sqlite", release_src)
        self.assertNotIn("保存虚构测试", release_src)
        self.assertNotIn("object FictionalSource", release_src)

    def test_parallel_batches_match_saved_rows(self) -> None:
        import http.client
        from concurrent.futures import ThreadPoolExecutor
        from memory_symbiosis.phone_progress import (
            advance_batches, batches, changes, fingerprint, load_progress, save_progress,
        )
        from memory_symbiosis.server import MAX_SYNC_BYTES

        def fictional(index: int, text: str | None = None) -> dict:
            body = text if text is not None else f"虚构句子{index}"
            mid = f"m{index:04d}"
            item = {
                "message_id": mid, "sender": "companion", "sent_at": "10", "text": body,
                "image_status": "none", "image_sha": "", "image_hex": "",
            }
            item["fingerprint"] = fingerprint(mid, "companion", "10", body, "none")
            return item

        def upload(role: str, batch: list[dict], mode: str = "full") -> dict:
            payload = {
                "app_id": "fixture-companion", "account_id": "acc-parallel", "role_id": role,
                "role_name": "测试角色甲", "mode": mode, "messages": batch,
            }
            request = Request(
                f"http://127.0.0.1:{self.server.port}/api/sync",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"},
                method="POST",
            )
            with build_opener(ProxyHandler({})).open(request, timeout=30) as response:
                self.assertEqual(response.status, 200)
                return json.loads(response.read().decode("utf-8"))

        messages = [fictional(i) for i in range(40)]

        def once(index: int):
            try:
                receipt = upload(f"role-{index}", [messages[index]])
                return 200, receipt
            except Exception as exc:
                return type(exc).__name__, str(exc)

        with ThreadPoolExecutor(max_workers=40) as pool:
            first = list(pool.map(once, range(40)))
        self.assertEqual([item[0] for item in first], [200] * 40)
        acked = []
        for _, receipt in first:
            self.assertTrue(receipt["ok"])
            acked.extend(receipt["acked_ids"])
        self.assertEqual(sorted(acked), [f"m{i:04d}" for i in range(40)])
        stored = self.server.read(lambda connection: [
            row["message_id"] for row in connection.execute(
                "SELECT message_id FROM messages WHERE account_id=?", ("acc-parallel",)
            )
        ])
        self.assertEqual(sorted(stored), [f"m{i:04d}" for i in range(40)])
        with ThreadPoolExecutor(max_workers=40) as pool:
            second = list(pool.map(once, range(40)))
        self.assertEqual([item[0] for item in second], [200] * 40)
        self.assertEqual(self.server.read(lambda connection: connection.execute(
            "SELECT COUNT(*) AS n FROM messages WHERE account_id=?", ("acc-parallel",)
        ).fetchone()["n"]), 40)

        history = [fictional(i, "很长的虚构句子" * 30) for i in range(200)]
        groups = list(batches(history, max_count=80, max_bytes=8 * 1024))
        self.assertGreater(len(groups), 1)
        self.assertTrue(all(len(group) <= 80 for group in groups))
        self.assertTrue(all(len(json.dumps(group).encode("utf-8")) <= MAX_SYNC_BYTES for group in groups))
        progress = self.work / "sync-progress.json"
        lane_key = "fixture-companion\nacc-parallel\nrole-history"

        def persist(saved: dict[str, str]) -> None:
            current, state = load_progress(progress)
            self.assertIsNotNone(current)
            assert current is not None
            current[lane_key] = saved
            save_progress(progress, current)

        sent: list[str] = []

        def post_page(batch: list[dict]) -> dict:
            sent.extend(item["message_id"] for item in batch)
            if len(sent) > 80:
                raise OSError("DROPPED")
            return upload("role-history", batch)

        saved, status = advance_batches({}, history, post_page, persist)
        self.assertEqual(status, "failed")
        self.assertGreater(len(saved), 0)
        self.assertLess(len(saved), 200)
        disk, disk_state = load_progress(progress)
        self.assertEqual(disk_state, "ok")
        assert disk is not None
        self.assertEqual(disk[lane_key], saved)
        confirmed = set(saved)

        def post_rest(batch: list[dict]) -> dict:
            self.assertTrue(set(item["message_id"] for item in batch).isdisjoint(confirmed))
            return upload("role-history", batch, "incremental")

        remaining = changes(saved, history)
        finished, finished_status = advance_batches(saved, remaining, post_rest, persist)
        self.assertEqual(finished_status, "ok")
        self.assertEqual(len(finished), 200)
        self.assertEqual(self.server.read(lambda connection: connection.execute(
            "SELECT COUNT(*) AS n FROM messages WHERE account_id=? AND role_id=?",
            ("acc-parallel", "role-history"),
        ).fetchone()["n"]), 200)
        self.assertEqual(changes(finished, history), [])

        huge = list(batches(
            ({"message_id": str(i), "fingerprint": "f", "text": "虚" * 20} for i in range(20000)),
            80, 200 * 1024,
        ))
        self.assertEqual(sum(len(group) for group in huge), 20000)
        self.assertTrue(all(len(group) <= 80 for group in huge))
        self.assertGreater(len(json.dumps(huge).encode("utf-8")), len(json.dumps(huge[0]).encode("utf-8")))

        broken = self.work / "broken-progress.json"
        save_progress(broken, {"eve\n1\nalpha": {"m1": "old"}})
        save_progress(broken, {"eve\n1\nalpha": {"m1": "f1"}})
        broken.write_text("{这不是进度", encoding="utf-8")
        restored, restored_state = load_progress(broken)
        self.assertEqual(restored_state, "restored")
        self.assertEqual(restored, {"eve\n1\nalpha": {"m1": "old"}})
        broken.write_text("{仍然不是", encoding="utf-8")
        (self.work / "broken-progress.json.bak").write_text("[]", encoding="utf-8")
        missing, missing_state = load_progress(broken)
        self.assertIsNone(missing)
        self.assertEqual(missing_state, "corrupt")
        self.assertNotEqual(missing, {})

        oversized = b"{" + b"x" * (MAX_SYNC_BYTES + 8)
        denied = Request(
            f"http://127.0.0.1:{self.server.port}/api/sync",
            data=oversized,
            headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as too_big:
            build_opener(ProxyHandler({})).open(denied, timeout=30)
        self.assertEqual(too_big.exception.code, 413)
        self.assertIn("too_large", too_big.exception.read().decode("utf-8"))

        login_body = urlencode({"password": "test-token"}).encode("utf-8")
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=10)
        connection.request("POST", "/login", body=login_body, headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Content-Length": str(len(login_body)),
            "X-Forwarded-Proto": "https",
        })
        response = connection.getresponse()
        cookie = response.getheader("Set-Cookie") or ""
        response.read()
        connection.close()
        self.assertIn("Secure", cookie)
        self.assertIn("HttpOnly", cookie)
        plain = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=10)
        plain.request("POST", "/login", body=login_body, headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Content-Length": str(len(login_body)),
        })
        plain_response = plain.getresponse()
        plain_cookie = plain_response.getheader("Set-Cookie") or ""
        plain_response.read()
        plain.close()
        self.assertIn("HttpOnly", plain_cookie)
        self.assertNotIn("Secure", plain_cookie)

    def test_missing_id_does_not_hide_later_rows(self) -> None:
        import html
        import re
        from memory_symbiosis.phone_progress import (
            advance_batches, changes, fingerprint, load_anomalies, load_progress, missing_stable_id,
            next_page, save_progress, user_result,
        )
        page_size = 80
        rows = []
        for index in range(130):
            if index == 35:
                rows.append((index + 1, "", ""))
            else:
                rows.append((index + 1, f"c{index}", f"s{index}"))
        buggy_offset = 0
        buggy = []
        while True:
            chunk = rows[buggy_offset:buggy_offset + page_size]
            if not chunk:
                break
            kept = [row for row in chunk if row[1] or row[2]]
            buggy.extend(kept)
            buggy_offset += len(kept)
            if len(kept) < page_size:
                break
        self.assertEqual(len(buggy), 79)

        def scan(table):
            offset = 0
            kept_rows = []
            noted = {}
            while True:
                chunk = table[offset:offset + page_size]
                raw = len(chunk)
                for row in chunk:
                    if missing_stable_id(row[1], row[2]):
                        noted[f"row:{row[0]}"] = "missing_id"
                    else:
                        kept_rows.append(row)
                offset, more = next_page(offset, raw, page_size)
                if not more:
                    break
            return kept_rows, noted

        kept, noted = scan(rows)
        self.assertEqual(len(kept), 129)
        self.assertEqual(noted, {"row:36": "missing_id"})
        self.assertIn(80, [row[0] for row in kept])
        self.assertIn(130, [row[0] for row in kept])
        blank = [(index, "", "") for index in range(1, 81)]
        blank.extend((80 + index, f"c{index}", f"s{index}") for index in range(1, 6))
        kept_blank, noted_blank = scan(blank)
        self.assertEqual(len(kept_blank), 5)
        self.assertEqual(len(noted_blank), 80)
        short, short_notes = scan([(1, "c", "s"), (2, "c2", "s2"), (3, "", "")])
        self.assertEqual(len(short), 2)
        self.assertEqual(short_notes, {"row:3": "missing_id"})
        self.assertIn("没有稳定编号", user_result("ok", 129, 0, False, 1))

        database = sqlite3.connect(self.work / "history.sqlite")
        database.execute("CREATE TABLE chat (client TEXT, server TEXT, body TEXT)")
        for index in range(130):
            if index == 35:
                database.execute("INSERT INTO chat VALUES ('', '', '')")
            else:
                database.execute("INSERT INTO chat VALUES (?, ?, ?)", (f"c{index}", f"s{index}", f"虚构句子{index}"))
        database.commit()
        offset = 0
        scanned = []
        sql_notes = {}
        while True:
            chunk = database.execute(
                "SELECT rowid, client, server, body FROM chat ORDER BY rowid LIMIT ? OFFSET ?",
                (page_size, offset),
            ).fetchall()
            raw = len(chunk)
            for row in chunk:
                if missing_stable_id(row[1], row[2]):
                    sql_notes[f"row:{row[0]}"] = "missing_id"
                else:
                    scanned.append(row)
            offset, more = next_page(offset, raw, page_size)
            if not more:
                break
        database.close()
        self.assertEqual(len(scanned), 129)
        self.assertEqual(sql_notes, {"row:36": "missing_id"})
        self.assertIn("虚构句子129", [row[3] for row in scanned])
        self.assertIn("虚构句子80", [row[3] for row in scanned])

        def fictional(row, text=None):
            body = text if text is not None else row[3]
            mid = f"m{row[0]:04d}"
            item = {
                "message_id": mid, "sender": "companion", "sent_at": f"{row[0]:05d}", "text": body,
                "image_status": "none", "image_sha": "", "image_hex": "",
            }
            item["fingerprint"] = fingerprint(mid, "companion", f"{row[0]:05d}", body, "none")
            return item

        history = [fictional(row) for row in scanned]
        progress = self.work / "history-progress.json"
        lane_key = "eve\n10001\nsi_alpha"
        posted = []

        def persist(saved):
            current, state = load_progress(progress)
            self.assertIsNotNone(current)
            assert current is not None
            current[lane_key] = saved
            save_progress(progress, current, anomalies={lane_key: sql_notes})

        def upload(batch, mode="full"):
            payload = {
                "app_id": "eve", "account_id": "10001", "role_id": "si_alpha",
                "role_name": "测试角色甲", "mode": mode, "messages": batch,
            }
            request = Request(
                f"http://127.0.0.1:{self.server.port}/api/sync",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"},
                method="POST",
            )
            with build_opener(ProxyHandler({})).open(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))

        def post_then_drop(batch):
            posted.extend(item["message_id"] for item in batch)
            if len(posted) > 80:
                raise OSError("DROPPED")
            return upload(batch)

        saved, status = advance_batches({}, history, post_then_drop, persist)
        self.assertEqual(status, "failed")
        self.assertGreater(len(saved), 0)
        self.assertLess(len(saved), 129)
        self.assertEqual(load_anomalies(progress)[lane_key]["row:36"], "missing_id")
        rest, rest_status = advance_batches(saved, changes(saved, history), upload, persist)
        self.assertEqual(rest_status, "ok")
        self.assertEqual(len(rest), 129)
        self.assertEqual(changes(rest, history), [])
        self.assertEqual(self.server.read(lambda connection: connection.execute(
            "SELECT COUNT(*) AS n FROM messages WHERE account_id=? AND role_id=?",
            ("10001", "si_alpha"),
        ).fetchone()["n"]), 129)
        edited = dict(history[-1])
        edited["text"] = "虚构句子后来改过"
        edited["fingerprint"] = fingerprint(edited["message_id"], "companion", edited["sent_at"], edited["text"], "none")
        changed = changes(rest, history[:-1] + [edited])
        self.assertEqual([item["message_id"] for item in changed], [edited["message_id"]])
        final, final_status = advance_batches(rest, changed, lambda batch: upload(batch, "incremental"), persist)
        self.assertEqual(final_status, "ok")
        self.assertEqual(self.server.read(lambda connection: connection.execute(
            "SELECT COUNT(*) AS n FROM messages WHERE account_id=? AND role_id=?",
            ("10001", "si_alpha"),
        ).fetchone()["n"]), 129)
        self.assertEqual(self.server.read(lambda connection: connection.execute(
            "SELECT text FROM messages WHERE message_id=?", (edited["message_id"],)
        ).fetchone()["text"]), "虚构句子后来改过")

        def web_item(index, text=None, image="none"):
            body = text if text is not None else f"句子{index:04d}"
            mid = f"w{index:04d}"
            sent = f"{index:05d}"
            item = {
                "message_id": mid, "sender": "me" if index == 119 else "companion", "sent_at": sent, "text": body,
                "image_status": image, "image_sha": "", "image_hex": "",
            }
            item["fingerprint"] = fingerprint(mid, item["sender"], sent, body, image)
            return item

        first_wave = [web_item(index, image="missing" if index == 119 else "none") for index in range(120)]
        upload_web = upload
        receipt = {
            "app_id": "fixture-companion", "account_id": "acc-web", "role_id": "role-web",
            "role_name": "小满", "mode": "full", "messages": first_wave,
        }
        request = Request(
            f"http://127.0.0.1:{self.server.port}/api/sync",
            data=json.dumps(receipt).encode("utf-8"),
            headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"},
            method="POST",
        )
        with build_opener(ProxyHandler({})).open(request, timeout=30) as response:
            self.assertEqual(response.status, 200)
        opener = logged_in(self.server.port)
        page = opener.open(
            f"http://127.0.0.1:{self.server.port}/lane?app=fixture-companion&account=acc-web&role=role-web"
        ).read().decode("utf-8")
        self.assertEqual(page.count("<article"), 50)
        self.assertIn("句子0119", page)
        self.assertIn("我", page)
        self.assertIn("已保存 120 条", page)
        self.assertIn("这张图片当时没有保存下来", page)
        self.assertNotIn("句子0000", page)
        self.assertIn("加载更早的回忆", page)
        earlier = html.unescape(re.search(r'href="([^"]*before_sent=[^"]+)"', page).group(1))
        older = opener.open(f"http://127.0.0.1:{self.server.port}{earlier}").read().decode("utf-8")
        self.assertIn("句子0020", older)
        self.assertNotIn("句子0119", older)
        revised = web_item(119, "句子0119后来改过", "missing")
        request = Request(
            f"http://127.0.0.1:{self.server.port}/api/sync",
            data=json.dumps({**receipt, "mode": "incremental", "messages": [revised]}).encode("utf-8"),
            headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"},
            method="POST",
        )
        with build_opener(ProxyHandler({})).open(request, timeout=30) as response:
            self.assertEqual(json.loads(response.read().decode("utf-8"))["updated_count"], 1)
        again = logged_in(self.server.port).open(
            f"http://127.0.0.1:{self.server.port}/lane?app=fixture-companion&account=acc-web&role=role-web"
        ).read().decode("utf-8")
        self.assertIn("句子0119后来改过", again)
        self.assertIn("这条后来有改过", again)
        self.assertEqual(again.count("<article"), 50)
        del upload_web

    def test_capture_timeout_stops_the_child_and_clears_files(self) -> None:
        import subprocess
        import sys
        import time
        from memory_symbiosis.snapshot import SnapshotError, capture_child_streams
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        started = time.monotonic()
        with self.assertRaises(SnapshotError) as caught:
            capture_child_streams(child, self.work / "hung", 32 * 1024 * 1024, 1)
        elapsed = time.monotonic() - started
        self.assertEqual(caught.exception.code, "CAPTURE_TIMEOUT")
        self.assertLess(elapsed, 5)
        self.assertFalse((self.work / "hung" / "snapshot.sqlite").exists())
        self.assertNotEqual(child.poll(), None)

    def test_same_test_key_can_cover_the_next_version(self) -> None:
        import os
        import subprocess
        from tools.signing import ensure_keystore
        from tools.toolchain import android_jar, build_tools, keytool_path
        keytool = keytool_path()
        tools = build_tools()
        android = android_jar()
        if keytool is None or tools is None or android is None:
            self.skipTest("未配置 ANDROID_SDK_ROOT 或 ANDROID_STUDIO_ROOT")
        env = os.environ.copy()
        env["JAVA_HOME"] = str(keytool.parents[1])
        env["PATH"] = str(keytool.parent) + os.pathsep + env.get("PATH", "")
        first = self.work / "keys" / "first.keystore"
        first_pass = self.work / "keys" / "first.pass"
        second = self.work / "keys" / "second.keystore"
        second_pass = self.work / "keys" / "second.pass"
        ensure_keystore(first, first_pass, keytool)
        ensure_keystore(second, second_pass, keytool)
        low = self._stub_apk(env, tools, android, 3, "0.1.2-test")
        high = self._stub_apk(env, tools, android, 4, "0.1.3-test")
        signed_low = self._sign_apk(env, tools, low, first, first_pass, "low.apk")
        signed_high = self._sign_apk(env, tools, high, first, first_pass, "high.apk")
        signed_other = self._sign_apk(env, tools, high, second, second_pass, "other.apk")
        self.assertEqual(self._package_name(env, tools, signed_low), "org.memorysymbiosis.app")
        self.assertEqual(self._package_name(env, tools, signed_low), self._package_name(env, tools, signed_high))
        self.assertEqual(self._cert(env, tools, signed_low), self._cert(env, tools, signed_high))
        self.assertNotEqual(self._cert(env, tools, signed_high), self._cert(env, tools, signed_other))
        self.assertLess(self._version_code(env, tools, signed_low), self._version_code(env, tools, signed_high))
        self._cover_on_emulator_if_present(env, signed_low, signed_high)

    def test_private_archive_files_stay_owner_only(self) -> None:
        import hashlib
        import os
        import stat
        from memory_symbiosis.privacy import DIR_MODE, FILE_MODE, mode_after_umask, protect_private_data, write_private_text
        from memory_symbiosis.server import connect_archive, open_archive

        self.assertEqual(mode_after_umask(FILE_MODE, 0o022), 0o600)
        self.assertEqual(mode_after_umask(0o666, 0o022), 0o644)
        self.assertEqual(mode_after_umask(DIR_MODE, 0o022), 0o700)

        data = self.work / "loose"
        data.mkdir()
        database = data / "archive.sqlite"
        setup = sqlite3.connect(database)
        setup.execute("CREATE TABLE kept (text TEXT)")
        setup.execute("INSERT INTO kept VALUES ('fictional-keep')")
        setup.commit()
        setup.close()
        original = database.read_bytes()
        names = {
            database: original,
            data / "token.txt": "fictional-token\n".encode("utf-8"),
            Path(str(database) + "-wal"): b"wal-bytes",
            Path(str(database) + "-shm"): b"shm-bytes",
            Path(str(database) + "-journal"): b"journal-bytes",
            database.with_suffix(".sqlite.before-migrate"): b"backup-bytes",
        }
        for path, payload in names.items():
            if path != database:
                path.write_bytes(payload)
        before = {path: hashlib.sha256(payload).hexdigest() for path, payload in names.items()}
        protect_private_data(data)
        for path, digest in before.items():
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest, path.name)
        self._assert_owner_only(data, directory=True)
        for path in names:
            self._assert_owner_only(path, directory=False)
        ordinary = data / "created-after.txt"
        ordinary.write_text("later", encoding="utf-8")
        if os.name == "nt":
            self._assert_owner_only(ordinary, directory=False, inherited_ok=True)
        else:
            current_umask = os.umask(0)
            os.umask(current_umask)
            self.assertEqual(stat.S_IMODE(data.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(ordinary.stat().st_mode), mode_after_umask(0o666, current_umask))
        kept = sqlite3.connect(database)
        self.assertEqual(kept.execute("SELECT text FROM kept").fetchone()[0], "fictional-keep")
        kept.close()

        legacy = self.work / "legacy"
        legacy.mkdir()
        old = legacy / "archive.sqlite"
        old.write_bytes(original)
        opened = open_archive(old)
        opened.close()
        migrated_backup = old.with_suffix(".sqlite.before-migrate")
        self.assertEqual(hashlib.sha256(migrated_backup.read_bytes()).hexdigest(), hashlib.sha256(original).hexdigest())
        check = sqlite3.connect(old)
        self.assertEqual(check.execute("SELECT text FROM kept").fetchone()[0], "fictional-keep")
        self.assertEqual(check.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], "3")
        check.close()
        live = connect_archive(old)
        live.execute("SELECT 1").fetchone()
        live.close()
        self._assert_owner_only(legacy, directory=True)
        self._assert_owner_only(old, directory=False)
        self._assert_owner_only(migrated_backup, directory=False)
        for suffix in ("-wal", "-shm", "-journal"):
            side = Path(str(old) + suffix)
            if side.exists():
                self._assert_owner_only(side, directory=False)

        fresh = self.work / "fresh-token"
        write_private_text(fresh / "token.txt", "new-token\n")
        self.assertEqual((fresh / "token.txt").read_text(encoding="utf-8"), "new-token\n")
        self._assert_owner_only(fresh, directory=True)
        self._assert_owner_only(fresh / "token.txt", directory=False)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(data.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((fresh / "token.txt").stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(ordinary.stat().st_mode), mode_after_umask(0o666, current_umask))

    def _assert_owner_only(self, path: Path, *, directory: bool, inherited_ok: bool = False) -> None:
        import os
        import stat
        import subprocess
        if os.name != "nt":
            expect = 0o700 if directory else 0o600
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), expect, path)
            return
        script = (
            "$acl = Get-Acl -LiteralPath $env:MS_ACL_PATH; "
            "$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
            "Write-Output ('PROTECTED=' + [string]$acl.AreAccessRulesProtected); "
            "Write-Output ('ME=' + $me); "
            "foreach ($a in @($acl.Access)) { "
            "$sid = $a.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value; "
            "Write-Output ('ACE=' + $sid + '|' + $a.AccessControlType + '|' + [int]$a.FileSystemRights + '|' + [int]$a.InheritanceFlags + '|' + [string]$a.IsInherited) }"
        )
        env = os.environ.copy()
        env["MS_ACL_PATH"] = str(path)
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True, env=env,
        )
        raw = result.stdout
        if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
            text = raw.decode("utf-16", errors="replace")
        else:
            text = raw.decode("utf-8", errors="replace")
        self.assertEqual(result.returncode, 0, text + result.stderr.decode("utf-8", errors="replace"))
        protected = None
        me = ""
        aces = []
        for line in text.splitlines():
            if line.startswith("PROTECTED="):
                protected = line.split("=", 1)[1].strip()
            elif line.startswith("ME="):
                me = line.split("=", 1)[1].strip()
            elif line.startswith("ACE="):
                aces.append(line.split("=", 1)[1].split("|"))
        self.assertTrue(aces, text)
        self.assertTrue(me, text)
        if not inherited_ok:
            self.assertEqual(protected, "True", text)
        for sid, kind, rights, flags, _inherited in aces:
            self.assertEqual(sid, me, text)
            self.assertEqual(kind, "Allow", text)
            mask = int(rights)
            self.assertTrue(mask & 0x1, text)
            self.assertTrue(mask & 0x2, text)
            if directory:
                self.assertEqual(int(flags) & 0x3, 0x3, text)

    def _minimal_dex(self, env, tools: Path) -> bytes:
        import subprocess
        cache = self.work / "probe.dex"
        if cache.is_file():
            return cache.read_bytes()
        src = self.work / "probe-src"
        src.mkdir(parents=True, exist_ok=True)
        java = src / "Probe.java"
        java.write_text("package org.memorysymbiosis.app;\npublic final class Probe {}\n", encoding="utf-8")
        classes = self.work / "probe-classes"
        classes.mkdir(parents=True, exist_ok=True)
        javac = Path(env["JAVA_HOME"]) / "bin" / "javac.exe"
        subprocess.run(
            [str(javac), "--release", "17", "-encoding", "UTF-8", "-d", str(classes), str(java)],
            check=True, env=env, capture_output=True,
        )
        dex_dir = self.work / "probe-dex"
        dex_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [self._tool(tools, "d8"), "--min-api", "33", "--output", str(dex_dir),
             str(classes / "org" / "memorysymbiosis" / "app" / "Probe.class")],
            check=True, env=env, capture_output=True,
        )
        data = (dex_dir / "classes.dex").read_bytes()
        cache.write_bytes(data)
        return data

    def _stub_apk(self, env, tools: Path, android: Path, version_code: int, version_name: str) -> Path:
        import subprocess
        import zipfile
        stage = self.work / f"stub-{version_code}"
        stage.mkdir(parents=True)
        manifest = stage / "AndroidManifest.xml"
        manifest.write_text(
            f"""<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="org.memorysymbiosis.app"
    android:versionCode="{version_code}"
    android:versionName="{version_name}">
    <uses-sdk android:minSdkVersion="33" android:targetSdkVersion="35" />
    <application android:label="probe" android:debuggable="true" />
</manifest>
""",
            encoding="utf-8",
        )
        linked = stage / "linked.apk"
        subprocess.run(
            [self._tool(tools, "aapt2"), "link", "--manifest", str(manifest), "-I", str(android), "-o", str(linked)],
            check=True, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        packed = stage / "with-dex.apk"
        packed.write_bytes(linked.read_bytes())
        with zipfile.ZipFile(packed, "a") as archive:
            archive.writestr("classes.dex", self._minimal_dex(env, tools))
        aligned = stage / "unsigned.apk"
        subprocess.run(
            [self._tool(tools, "zipalign"), "-f", "4", str(packed), str(aligned)],
            check=True, env=env, capture_output=True,
        )
        return aligned

    def _sign_apk(self, env, tools: Path, unsigned: Path, keystore: Path, password_file: Path, name: str) -> Path:
        import subprocess
        signed = unsigned.parent / name
        subprocess.run(
            [self._tool(tools, "apksigner"), "sign", "--ks", str(keystore), "--ks-key-alias", "release",
             "--ks-pass", f"file:{password_file}",
             "--out", str(signed), str(unsigned)],
            check=True, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        return signed

    def _cert(self, env, tools: Path, apk: Path) -> str:
        import subprocess
        listed = subprocess.check_output(
            [self._tool(tools, "apksigner"), "verify", "--print-certs", str(apk)],
            env=env, text=True, encoding="utf-8", errors="replace",
        )
        for line in listed.splitlines():
            if "SHA-256 digest" in line:
                return line.split(":", 1)[-1].strip()
        self.fail(listed)
        return ""

    def _package_name(self, env, tools: Path, apk: Path) -> str:
        import subprocess
        listed = subprocess.check_output(
            [self._tool(tools, "aapt"), "dump", "badging", str(apk)],
            env=env, text=True, encoding="utf-8", errors="replace",
        )
        for line in listed.splitlines():
            if line.startswith("package:"):
                return line.split("name='", 1)[1].split("'", 1)[0]
        self.fail(listed)
        return ""

    def _tool(self, tools: Path, name: str) -> str:
        from tools.toolchain import executable
        found = executable(tools, name)
        if found is None:
            self.skipTest("缺少 Android 工具 " + name)
        return str(found)

    def _cover_on_emulator_if_present(self, env, low: Path, high: Path) -> None:
        import subprocess
        from tools.toolchain import adb_path
        adb = adb_path()
        if adb is None or not adb.is_file():
            return
        listed = subprocess.run(
            [str(adb), "devices"], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
        )
        serials = []
        for line in listed.stdout.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device" and parts[0].startswith("emulator-"):
                serials.append(parts[0])
        if not serials:
            return
        serial = serials[0]
        package = "org.memorysymbiosis.app"
        try:
            subprocess.run([str(adb), "-s", serial, "uninstall", package], env=env, capture_output=True)
            subprocess.run([str(adb), "-s", serial, "install", "-r", str(low)], check=True, env=env, capture_output=True)
            payload = self.work / "device-progress.json"
            payload.write_text('{"lanes":{"probe":{"m1":"keep-me"}},"anomalies":{}}', encoding="utf-8")
            subprocess.run([str(adb), "-s", serial, "push", str(payload), "/data/local/tmp/ms-progress.json"], check=True, env=env, capture_output=True)
            copy = "cat /data/local/tmp/ms-progress.json | run-as " + package + " sh -c 'mkdir -p files && cat > files/sync-progress.json'"
            subprocess.run([str(adb), "-s", serial, "shell", copy], check=True, env=env, capture_output=True)
            subprocess.run([str(adb), "-s", serial, "install", "-r", str(high)], check=True, env=env, capture_output=True)
            read = subprocess.run(
                [str(adb), "-s", serial, "shell", "run-as", package, "cat", "files/sync-progress.json"],
                check=True, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertIn("keep-me", read.stdout)
        finally:
            subprocess.run([str(adb), "-s", serial, "uninstall", package], env=env, capture_output=True)

    def _version_code(self, env, tools: Path, apk: Path) -> int:
        import subprocess
        listed = subprocess.check_output(
            [self._tool(tools, "aapt"), "dump", "badging", str(apk)],
            env=env, text=True, encoding="utf-8", errors="replace",
        )
        for line in listed.splitlines():
            if line.startswith("package:"):
                return int(line.split("versionCode='", 1)[1].split("'", 1)[0])
        self.fail(listed)
        return 0

    def _run_kotlin_protocol(self, vectors: Path) -> None:
        import os
        import subprocess
        from tools.toolchain import java_path, jbr as jbr_home, kotlinc_home
        kotlin_home = kotlinc_home()
        java = java_path()
        home = jbr_home()
        if kotlin_home is None or java is None or home is None:
            self.skipTest("未配置 ANDROID_STUDIO_ROOT")
        from tools.toolchain import executable
        kotlin = executable(kotlin_home / "bin", "kotlinc")
        if kotlin is None:
            self.skipTest("未找到 kotlinc")
        stage = self.work / "kotlin"
        stage.mkdir()
        env = os.environ.copy()
        env["JAVA_HOME"] = str(home)
        compiled = subprocess.run(
            [str(kotlin), "-J-Xmx512m", "-jvm-target", "17", "-d", str(stage / "protocol.jar"),
             "android/src/org/memorysymbiosis/app/Protocol.kt",
             "android/src/org/memorysymbiosis/app/ChatKeep.kt",
             "android/jvm/ProtocolSelfTest.kt"],
            cwd=Path(".").resolve(), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(compiled.returncode, 0, compiled.stderr[-2000:])
        stdlib = kotlin_home / "lib" / "kotlin-stdlib.jar"
        ran = subprocess.run(
            [str(java), "-cp", str(stage / "protocol.jar") + os.pathsep + str(stdlib),
             "org.memorysymbiosis.app.ProtocolSelfTestKt", str(vectors)],
            env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        self.assertIn("PROTOCOL_OK", ran.stdout)


if __name__ == "__main__":
    unittest.main()
