"""本地聊天导出与原服务器同步回归。只用虚构数据。"""

import hashlib
import json
import sqlite3
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from memory_symbiosis.adapters.fixture_app import FixtureAdapter
from memory_symbiosis.chat_export import DUPLICATE_ID_REASON, export_chat, skip_reason
from memory_symbiosis.client import HttpUploader
from memory_symbiosis.engine import CheckpointStore, run_sync
from memory_symbiosis.local_archive import export_backup, inspect_archive
from memory_symbiosis.server import ArchiveServer, open_archive, watch_payload
from tests.test_v1 import fictional_batch, lane, logged_in, message, post_messages, present_receipts, write_fixture


def schema_signature(server: ArchiveServer):
    return server.read(lambda connection: (
        connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()["value"],
        tuple(row[0] for row in connection.execute(
            "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY sql"
        )),
    ))


class ScopeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.work = Path("build") / "test-runs" / self._testMethodName
        if self.work.exists():
            import shutil
            shutil.rmtree(self.work)
        self.work.mkdir(parents=True)

    def test_local_export_keeps_words_and_skips_only_reliable_noise(self) -> None:
        archive = self.work / "local.sqlite"
        connection = open_archive(archive)
        noise = json.dumps({
            "ok": True,
            "receipt_id": "a" * 64,
            "new_count": 1,
            "product_version": "0.2.1",
        }, ensure_ascii=False)
        rows = [
            ("m1", "me", "2024-06-01T00:00:01Z", "你好，\"引号\" 🌙", "none"),
            ("m2", "companion", "2024-06-01T00:00:02Z", "第二句\n换行还在。", "missing"),
            ("m3", "companion", "2024-06-01T00:00:03Z", "请看 receipt_id 这几个字，这是聊天。", "none"),
            ("m4", "companion", "2024-06-01T00:00:04Z", noise, "none"),
            ("m5", "companion", "2024-06-01T00:00:02Z", "第二句\n换行还在。", "missing"),
            ("m6", "me", "2024-06-01T00:00:05Z", "哈哈", "none"),
            ("m7", "me", "2024-06-01T00:00:06Z", "哈哈", "none"),
        ]
        connection.executemany(
            """INSERT INTO messages(app_id, account_id, role_id, role_name, message_id, sender, sent_at, text, fingerprint, image_status)
               VALUES('fixture-chat', '10001', 'role-jia', '虚构甲', ?, ?, ?, ?, 'fp', ?)""",
            rows,
        )
        connection.commit()
        before = hashlib.sha256(archive.read_bytes()).hexdigest()
        connection.close()
        seen = set()
        self.assertIsNone(skip_reason("fixture-chat\x0010001\x00role-jia\x00m1", seen))
        self.assertEqual(skip_reason("fixture-chat\x0010001\x00role-jia\x00m1", seen), DUPLICATE_ID_REASON)
        self.assertIsNone(skip_reason("", seen))
        self.assertIsNone(skip_reason("", seen))
        for kind, name in (("txt", "聊天.txt"), ("md", "聊天.md"), ("json", "聊天.json")):
            dest = self.work / name
            result = export_chat(archive, dest, kind)
            self.assertEqual(result["messages"], 7)
            self.assertEqual(result["skipped_noise"], 0)
            self.assertEqual(result["skipped_duplicate"], 0)
            self.assertGreater(result["bytes"], 0)
            raw = dest.read_text(encoding="utf-8")
            self.assertIn("请看 receipt_id 这几个字，这是聊天。", raw)
            self.assertIn("这张图片当时没有保存下来。", raw)
            self.assertIn("2024-06-01T00:00:01Z", raw)
            if kind == "json":
                parsed = json.loads(raw)
                texts = [item["text"] for item in parsed["lanes"][0]["messages"]]
                self.assertEqual(texts[0], "你好，\"引号\" 🌙")
                self.assertEqual(texts.count("第二句\n换行还在。"), 2)
                self.assertEqual(texts.count("哈哈"), 2)
                self.assertIn(noise, texts)
                self.assertFalse(parsed["rewritten"])
                self.assertEqual(parsed["message_count"], 7)
                self.assertEqual(parsed["skipped_noise"], 0)
            else:
                self.assertIn("你好，\"引号\" 🌙", raw)
                self.assertIn("第二句\n换行还在。", raw)
                self.assertEqual(raw.count("哈哈"), 2)
                self.assertIn(noise, raw)
                self.assertIn("你自主决定是否向可信 AI 分享", raw)
        one = self.work / "one.json"
        export_chat(archive, one, "json", app_id="fixture-chat", account_id="10001", role_id="role-jia")
        self.assertEqual(json.loads(one.read_text(encoding="utf-8"))["message_count"], 7)
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), before)
        package = self.work / "backup.zip"
        export_backup(archive, self.work / "missing-progress.json", package)
        self.assertEqual(inspect_archive(self._sqlite_from_zip(package)), inspect_archive(archive))
        empty = self.work / "empty.sqlite"
        open_archive(empty).close()
        with self.assertRaises(ValueError):
            export_chat(empty, self.work / "no.txt", "txt")
        self.assertFalse((self.work / "no.txt").exists())

    def test_large_history_streams_without_an_empty_success(self) -> None:
        archive = self.work / "large.sqlite"
        connection = open_archive(archive)
        total = 100000
        batch = []
        for number in range(total):
            text = f"虚构长历史{number:06d}"
            if number == 10:
                text = "聊天里可以出现 receipt_id，不能被删掉。"
            batch.append((
                f"id{number:06d}",
                "me" if number % 2 == 0 else "companion",
                f"2024-01-01T{(number // 3600) % 24:02d}:{(number // 60) % 60:02d}:{number % 60:02d}Z",
                text,
            ))
            if len(batch) == 5000:
                connection.executemany(
                    """INSERT INTO messages(app_id, account_id, role_id, role_name, message_id, sender, sent_at, text, fingerprint, image_status)
                       VALUES('fixture-chat', '10001', 'role-jia', '虚构甲', ?, ?, ?, ?, 'fp', 'none')""",
                    batch,
                )
                batch.clear()
        if batch:
            connection.executemany(
                """INSERT INTO messages(app_id, account_id, role_id, role_name, message_id, sender, sent_at, text, fingerprint, image_status)
                   VALUES('fixture-chat', '10001', 'role-jia', '虚构甲', ?, ?, ?, ?, 'fp', 'none')""",
                batch,
            )
        connection.execute(
            """INSERT INTO messages(app_id, account_id, role_id, role_name, message_id, sender, sent_at, text, fingerprint, image_status)
               VALUES('fixture-chat', '10001', 'role-jia', '虚构甲', 'noise', 'me', '2024-01-02T00:00:00Z', ?, 'fp', 'none')""",
            (json.dumps({"ok": True, "receipt_id": "b" * 64, "product_version": "0.2.1"}),),
        )
        connection.commit()
        connection.close()
        dest = self.work / "large.json"
        result = export_chat(archive, dest, "json")
        self.assertEqual(result["messages"], total + 1)
        self.assertEqual(result["skipped_noise"], 0)
        blob = dest.read_bytes()
        self.assertGreater(len(blob), 100000)
        self.assertIn("聊天里可以出现 receipt_id，不能被删掉。".encode("utf-8"), blob)
        self.assertIn(b'"message_count":100001', blob[-2000:])
        self.assertTrue(blob.rstrip().endswith(b"}"))

    def test_server_regression_keeps_json_sync_and_refreshes_the_open_page(self) -> None:
        server = ArchiveServer(self.work / "server", "test-token", port=0)
        server.start()
        try:
            signature = schema_signature(server)
            base = f"http://127.0.0.1:{server.port}"
            root = self.work / "fixture"
            first_rows = [
                message(
                    f"m{number:04d}",
                    f"虚构句子{number:04d}",
                    sender="me" if number % 2 == 0 else "companion",
                    sent_at=f"2024-06-01T00:{number // 60:02d}:{number % 60:02d}Z",
                )
                for number in range(100)
            ]
            write_fixture(root, [lane("acc-1", "role-a", "小林", first_rows)])
            uploader = HttpUploader(base, "test-token")
            store = CheckpointStore(self.work / "checkpoints.json")
            uploader.fail_times = 1
            failed = run_sync(FixtureAdapter(), root, store, uploader, process_running=False, version_name="1.0.0", version_code=1)
            self.assertEqual(failed[0].status, "upload_failed")
            self.assertEqual(self._count(server), 0)
            recovered = run_sync(FixtureAdapter(), root, store, uploader, process_running=False, version_name="1.0.0", version_code=1)
            self.assertEqual(recovered[0].status, "ok")
            self.assertEqual(recovered[0].new_count, 100)
            self.assertEqual(recovered[0].duplicate_count, 0)
            self.assertEqual(self._count(server), 100)
            receipt_count = server.read(lambda connection: connection.execute("SELECT COUNT(*) AS n FROM sync_receipts").fetchone()["n"])
            self.assertGreaterEqual(receipt_count, 1)
            opener = logged_in(server.port)
            page = opener.open(base + "/lane?app=fixture-companion&account=acc-1&role=role-a").read().decode("utf-8")
            self.assertIn("data-latest='1'", page)
            self.assertIn("data-after-sent='2024-06-01T00:01:39Z'", page)
            self.assertIn("/api/watch", page)
            self.assertIn("window.scrollTo(0, y)", page)
            self.assertIn("虚构句子0099", page)
            self.assertNotIn("虚构句子0100", page)
            earlier = opener.open(
                base + "/lane?app=fixture-companion&account=acc-1&role=role-a&before_sent=2024-06-01T00:01:00Z&before_id=m0060"
            ).read().decode("utf-8")
            self.assertIn("data-latest='0'", earlier)
            self.assertIn("这一页的位置不变", earlier)
            second_rows = first_rows + [
                message(
                    f"m{number:04d}",
                    f"虚构句子{number:04d}",
                    sender="me" if number % 2 == 0 else "companion",
                    sent_at=f"2024-06-01T00:{number // 60:02d}:{number % 60:02d}Z",
                )
                for number in range(100, 105)
            ]
            write_fixture(root, [lane("acc-1", "role-a", "小林", second_rows)])
            added = run_sync(FixtureAdapter(), root, store, uploader, process_running=False, version_name="1.0.0", version_code=1)
            self.assertEqual(added[0].mode, "incremental")
            self.assertEqual(added[0].new_count, 5)
            self.assertEqual(added[0].duplicate_count, 0)
            self.assertEqual(self._count(server), 105)
            import re
            from urllib.parse import quote
            after_id = re.search(r"data-after-id='([^']*)'", page).group(1)
            watch_url = (
                base + "/api/watch?app=fixture-companion&account=acc-1&role=role-a"
                "&after_sent=" + quote("2024-06-01T00:01:39Z", safe="")
                + "&after_id=" + quote(after_id, safe="")
            )
            watched = json.loads(opener.open(watch_url).read().decode("utf-8"))
            self.assertTrue(watched["ok"])
            self.assertEqual(watched["total"], 105)
            self.assertEqual([item["text"] for item in watched["messages"]], [f"虚构句子{number:04d}" for number in range(100, 105)])
            self.assertIn("虚构句子0099", page)
            self.assertNotIn("虚构句子0100", page)
            home = json.loads(opener.open(base + "/api/watch").read().decode("utf-8"))
            self.assertEqual(home["lanes"][0]["total"], 105)
            self.assertNotIn("虚构句子", json.dumps(home, ensure_ascii=False))
            again = run_sync(FixtureAdapter(), root, store, uploader, process_running=False, version_name="1.0.0", version_code=1)
            self.assertEqual(again[0].new_count, 0)
            self.assertEqual(self._count(server), 105)
            copied = self.work / "copied.sqlite"
            server.read(lambda connection: self._backup(connection, copied))
            exported = export_chat(copied, self.work / "from-server.txt", "txt")
            self.assertEqual(exported["messages"], 105)
            self.assertEqual(schema_signature(server), signature)
            self.assertEqual(self._count(server), 105)
            plain = Request(
                base + "/api/sync",
                data=b"not-a-sync-batch",
                headers={"Authorization": "Bearer test-token", "Content-Type": "text/plain"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as raised:
                build_opener(ProxyHandler({})).open(plain, timeout=10)
            self.assertEqual(raised.exception.code, 400)
            self.assertEqual(self._count(server), 105)
            anonymous = build_opener(ProxyHandler({}))
            with self.assertRaises(HTTPError) as denied:
                anonymous.open(base + "/api/watch", timeout=10)
            self.assertEqual(denied.exception.code, 401)
            self.assertNotIn("虚构句子", denied.exception.read().decode("utf-8"))
            direct = post_messages(base, "test-token", fictional_batch(0, 1), "incremental")
            self.assertTrue(direct["ok"])
            self.assertEqual(len(direct["acked_ids"]), 1)
            self.assertEqual(len(direct["receipt_id"]), 64)
            self.assertEqual(present_receipts(base, "test-token", [direct["receipt_id"]]), [direct["receipt_id"]])
            from memory_symbiosis.phone_progress import fingerprint
            target = server.read(lambda connection: connection.execute(
                """SELECT message_id, sender, sent_at FROM messages
                   WHERE app_id='fixture-companion' AND account_id='acc-1' AND role_id='role-a'
                   ORDER BY sent_at DESC, message_id DESC LIMIT 1"""
            ).fetchone())
            opened = opener.open(base + "/lane?app=fixture-companion&account=acc-1&role=role-a").read().decode("utf-8")
            self.assertIn("data-message-id=", opened)
            self.assertIn("data-revision='0'", opened)
            self.assertIn("since_revision", opened)
            self.assertIn("applyUpdated", opened)
            self.assertNotIn("location.reload", opened)
            home_page = opener.open(base + "/").read().decode("utf-8")
            self.assertIn("createElement(\"a\")", home_page)
            self.assertIn("textContent", home_page)
            self.assertIn("window.scrollTo(0, y)", home_page)
            new_text = "这句后来改过了"
            new_fp = fingerprint(target["message_id"], target["sender"], target["sent_at"], new_text, "none")
            edit_body = json.dumps({
                "app_id": "fixture-companion",
                "account_id": "acc-1",
                "role_id": "role-a",
                "role_name": "小林",
                "mode": "incremental",
                "messages": [{
                    "message_id": target["message_id"],
                    "sender": target["sender"],
                    "sent_at": target["sent_at"],
                    "text": new_text,
                    "fingerprint": new_fp,
                    "image_status": "none",
                    "image_sha": "",
                    "image_hex": "",
                }],
            }).encode("utf-8")
            edit_request = Request(
                base + "/api/sync",
                data=edit_body,
                headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"},
                method="POST",
            )
            edited = json.loads(build_opener(ProxyHandler({})).open(edit_request, timeout=10).read().decode("utf-8"))
            self.assertEqual(edited["updated_count"], 1)
            watched_edit = json.loads(opener.open(
                base + "/api/watch?app=fixture-companion&account=acc-1&role=role-a&since_revision=0"
            ).read().decode("utf-8"))
            self.assertEqual(watched_edit["updated"][0]["text"], new_text)
            self.assertGreater(watched_edit["revision_cursor"], 0)
            self.assertEqual(self._count(server), 106)
            refreshed = opener.open(base + "/lane?app=fixture-companion&account=acc-1&role=role-a").read().decode("utf-8")
            self.assertIn(new_text, refreshed)
            self.assertIn("这条后来有改过", refreshed)
            earlier = opener.open(
                base + "/lane?app=fixture-companion&account=acc-1&role=role-a&before_sent=2024-06-01T00:01:00Z&before_id=m0060"
            ).read().decode("utf-8")
            self.assertIn("这一页的位置不变", earlier)
            self.assertIn("applyUpdated", earlier)
            role_fp = fingerprint("role-new-1", "companion", "2024-07-01T00:00:00Z", "新角色的第一句", "none")
            role_body = json.dumps({
                "app_id": "fixture-companion",
                "account_id": "acc-1",
                "role_id": "role-b",
                "role_name": "新角色乙",
                "mode": "incremental",
                "messages": [{
                    "message_id": "role-new-1",
                    "sender": "companion",
                    "sent_at": "2024-07-01T00:00:00Z",
                    "text": "新角色的第一句",
                    "fingerprint": role_fp,
                    "image_status": "none",
                    "image_sha": "",
                    "image_hex": "",
                }],
            }).encode("utf-8")
            role_request = Request(
                base + "/api/sync",
                data=role_body,
                headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"},
                method="POST",
            )
            added_role = json.loads(build_opener(ProxyHandler({})).open(role_request, timeout=10).read().decode("utf-8"))
            self.assertEqual(added_role["new_count"], 1)
            home_after = json.loads(opener.open(base + "/api/watch").read().decode("utf-8"))
            self.assertIn("新角色乙", [lane["role_name"] for lane in home_after["lanes"]])
            self.assertEqual(schema_signature(server), signature)
            with self.assertRaises(HTTPError) as still_denied:
                anonymous.open(base + "/api/watch", timeout=10)
            self.assertEqual(still_denied.exception.code, 401)
        finally:
            server.stop()

    def test_same_words_with_different_ids_stay_in_every_format(self) -> None:
        archive = self.work / "three.sqlite"
        connection = open_archive(archive)
        body = "同一句原话"
        receipt = json.dumps({
            "ok": True,
            "receipt_id": "c" * 64,
            "acked_ids": ["m001"],
            "new_count": 1,
        }, ensure_ascii=False)
        connection.executemany(
            """INSERT INTO messages(app_id, account_id, role_id, role_name, message_id, sender, sent_at, text, fingerprint, image_status)
               VALUES('fixture-chat', '10001', 'role-jia', '虚构甲', ?, 'me', ?, ?, 'fp', 'none')""",
            [
                ("m001", "2024-06-01T00:00:00Z", body),
                ("m002", "2024-06-01T00:00:00Z", body),
                ("m003", "2024-06-01T00:00:01Z", receipt),
            ],
        )
        connection.commit()
        connection.close()
        for kind in ("txt", "md", "json"):
            dest = self.work / f"three.{kind}"
            result = export_chat(archive, dest, kind)
            self.assertEqual(result["messages"], 3)
            self.assertEqual(result["skipped_noise"], 0)
            self.assertEqual(result["skipped_duplicate"], 0)
            raw = dest.read_text(encoding="utf-8")
            self.assertEqual(raw.count(body), 2)
            if kind == "json":
                parsed = json.loads(raw)
                self.assertEqual([item["message_id"] for item in parsed["lanes"][0]["messages"]], ["m001", "m002", "m003"])
                self.assertIn(receipt, [item["text"] for item in parsed["lanes"][0]["messages"]])
            else:
                self.assertIn(receipt, raw)

    def test_revision_cursor_does_not_skip_the_rest(self) -> None:
        archive = self.work / "revisions.sqlite"
        connection = open_archive(archive)
        connection.execute(
            """INSERT INTO messages(app_id, account_id, role_id, role_name, message_id, sender, sent_at, text, fingerprint, image_status)
               VALUES('fixture-chat', '10001', 'role-jia', '虚构甲', 'm1', 'me', '2024-06-01T00:00:00Z', '原话', 'fp', 'none')"""
        )
        for number in range(55):
            connection.execute(
                """INSERT INTO revisions(app_id, account_id, role_id, message_id, old_fingerprint, new_fingerprint)
                   VALUES('fixture-chat', '10001', 'role-jia', 'm1', ?, ?)""",
                (f"old{number}", f"new{number}"),
            )
        connection.execute("UPDATE messages SET text=? WHERE message_id='m1'", ("改过的原话",))
        connection.commit()
        first = watch_payload(connection, {
            "app": ["fixture-chat"],
            "account": ["10001"],
            "role": ["role-jia"],
            "since_revision": ["0"],
        })
        self.assertEqual(len(first["updated"]), 50)
        self.assertEqual(first["revision_cursor"], 50)
        self.assertNotEqual(first["revision_cursor"], 55)
        second = watch_payload(connection, {
            "app": ["fixture-chat"],
            "account": ["10001"],
            "role": ["role-jia"],
            "since_revision": [str(first["revision_cursor"])],
        })
        self.assertEqual(len(second["updated"]), 5)
        self.assertEqual(second["revision_cursor"], 55)
        self.assertEqual(second["updated"][-1]["text"], "改过的原话")
        home = watch_payload(connection, {})
        self.assertEqual(home["lanes"][0]["role_name"], "虚构甲")
        connection.close()

    def _count(self, server: ArchiveServer) -> int:
        return int(server.read(lambda connection: connection.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"]))

    def _backup(self, connection: sqlite3.Connection, dest: Path) -> None:
        other = sqlite3.connect(dest)
        try:
            connection.backup(other)
        finally:
            other.close()

    def _sqlite_from_zip(self, package: Path) -> Path:
        import zipfile
        dest = self.work / "restored.sqlite"
        with zipfile.ZipFile(package) as archive:
            dest.write_bytes(archive.read("archive.sqlite"))
        return dest


if __name__ == "__main__":
    unittest.main()
