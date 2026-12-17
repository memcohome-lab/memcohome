"""第二版本机保存。虚构数据，不启动服务器，不读取真实聊天。"""

import json
import shutil
import unittest
from pathlib import Path

from memory_symbiosis.adapters.fixture_app import FixtureAdapter
from memory_symbiosis.engine import CheckpointStore, Uploader, run_sync
from memory_symbiosis.local_archive import export_backup, inspect_archive, lanes, restore_backup, save_batch, timeline
from memory_symbiosis.messages import phrase
from memory_symbiosis.model import MemoryMessage
from memory_symbiosis.server import open_archive

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c4944415408d763f8cfc00000000300010005fe02fedccc59e70000000049454e44ae426082"
)


def write_fixture(root: Path, rows: list[dict]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "chat.sqlite").write_bytes(b"not-a-real-user-database")
    (root / "manifest.json").write_text(json.dumps({"lanes": [{
        "account_id": "acc-1",
        "role_id": "role-a",
        "role_name": "小林",
        "messages": rows,
    }]}, ensure_ascii=False), encoding="utf-8")


def message(mid: str, text: str, **extra) -> dict:
    item = {
        "id": mid,
        "sender": "companion",
        "sent_at": "2026-01-01T00:00:00Z",
        "text": text,
    }
    item.update(extra)
    return item


class LocalUploader(Uploader):
    def __init__(self, archive: Path) -> None:
        self.archive = archive
        self.fail_times = 0
        self.lose_ack = False

    def upload(self, lane, mode, probe, messages):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise OSError("INTERRUPT")
        body = {
            "app_id": lane.app_id,
            "account_id": lane.account_id,
            "role_id": lane.role_id,
            "role_name": lane.role_name,
            "mode": mode,
            "messages": [_wire(item) for item in messages],
        }
        receipt = save_batch(self.archive, body)
        if self.lose_ack:
            self.lose_ack = False
            raise OSError("LOST_ACK")
        return receipt


def _wire(message: MemoryMessage) -> dict:
    return {
        "message_id": message.message_id,
        "sender": message.sender,
        "sent_at": message.sent_at,
        "text": message.text,
        "fingerprint": message.fingerprint(),
        "image_status": message.image_status,
        "image_sha": message.image_sha,
        "image_hex": message.image_bytes.hex() if message.image_bytes else "",
    }


class LocalArchiveTest(unittest.TestCase):
    def setUp(self) -> None:
        self.work = Path("build") / "test-runs" / self._testMethodName
        if self.work.exists():
            shutil.rmtree(self.work)
        self.work.mkdir(parents=True)
        self.archive = self.work / "local-archive.sqlite"
        self.progress = self.work / "sync-progress.json"
        self.store = CheckpointStore(self.work / "checkpoints.json")
        self.uploader = LocalUploader(self.archive)

    def test_local_save_increment_repeat_interrupt_backup_and_view(self) -> None:
        root = self.work / "fixture"
        write_fixture(root, [
            message("m1", "虚构的第一句"),
            message("m2", "虚构的一张图", image_status="present", image_hex=PNG.hex()),
            message("m3", "图片没能带走", image_status="missing"),
        ])
        first = run_sync(FixtureAdapter(), root, self.store, self.uploader,
                         process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(first[0].mode, "full")
        self.assertEqual(first[0].new_count, 3)
        self.assertEqual(self._count(), 3)

        second = run_sync(FixtureAdapter(), root, self.store, self.uploader,
                          process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(second[0].new_count, 0)
        self.assertEqual(second[0].duplicate_count, 0)
        self.assertEqual(second[0].user_text, phrase("unchanged"))
        self.assertEqual(self._count(), 3)

        write_fixture(root, [
            message("m1", "虚构的第一句"),
            message("m2", "虚构的一张图", image_status="present", image_hex=PNG.hex()),
            message("m3", "图片没能带走", image_status="missing"),
            message("m4", "后来新加的一句"),
        ])
        third = run_sync(FixtureAdapter(), root, self.store, self.uploader,
                         process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(third[0].mode, "incremental")
        self.assertEqual(third[0].new_count, 1)
        self.assertEqual(self._count(), 4)

        found = lanes(self.archive)
        self.assertEqual(found, [{
            "app_id": "fixture-companion",
            "account_id": "acc-1",
            "role_id": "role-a",
            "role_name": "小林",
            "total": 4,
        }])
        page = timeline(self.archive, "fixture-companion", "acc-1", "role-a")
        by_id = {item["message_id"]: item for item in page}
        self.assertEqual(by_id["m2"]["image"], "shown")
        self.assertEqual(by_id["m3"]["image"], "missing")
        self.assertNotIn("编造", by_id["m3"]["text"])
        self.assertEqual([item["text"] for item in page if item["message_id"] == "m4"], ["后来新加的一句"])

        package = self.work / "backup.zip"
        export_backup(self.archive, self.store.path, package)

        write_fixture(root, [
            message("m1", "虚构的第一句"),
            message("m2", "虚构的一张图", image_status="present", image_hex=PNG.hex()),
            message("m3", "图片没能带走", image_status="missing"),
            message("m4", "后来新加的一句"),
            message("m5", "恢复后才出现的一句"),
        ])
        added = run_sync(FixtureAdapter(), root, self.store, self.uploader,
                         process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(added[0].new_count, 1)
        self.assertEqual(self._count(), 5)

        identity = restore_backup(package, self.archive, self.store.path)
        self.assertEqual(len(identity), 64)
        self.assertEqual(self._count(), 4)
        restored_book = self.store.path.read_text(encoding="utf-8")
        self.assertIn("m1", restored_book)
        self.assertNotIn("m5", restored_book)
        self.store = CheckpointStore(self.store.path)
        resumed = run_sync(FixtureAdapter(), root, self.store, self.uploader,
                           process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(resumed[0].new_count, 1)
        self.assertEqual(self._count(), 5)
        quiet = run_sync(FixtureAdapter(), root, self.store, self.uploader,
                         process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(quiet[0].new_count, 0)
        self.assertEqual(self._count(), 5)

        fresh = self.work / "interrupt"
        write_fixture(fresh, [message("x1", "中断前的一句")])
        broken = CheckpointStore(self.work / "interrupt-checkpoints.json")
        uploader = LocalUploader(self.work / "interrupt.sqlite")
        uploader.fail_times = 1
        failed = run_sync(FixtureAdapter(), fresh, broken, uploader,
                          process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(failed[0].status, "upload_failed")
        self.assertFalse((self.work / "interrupt.sqlite").exists())
        recovered = run_sync(FixtureAdapter(), fresh, broken, uploader,
                             process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(recovered[0].new_count, 1)

        uploader.lose_ack = True
        other = self.work / "lost"
        write_fixture(other, [message("y1", "回执丢失的一句")])
        lost = run_sync(FixtureAdapter(), other, broken, uploader,
                        process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(lost[0].status, "upload_failed")
        again = run_sync(FixtureAdapter(), other, broken, uploader,
                         process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(again[0].duplicate_count, 1)
        self.assertEqual(again[0].new_count, 0)

        opened = open_archive(self.archive)
        try:
            version = opened.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()["value"]
            self.assertEqual(version, "3")
            self.assertEqual(opened.execute("SELECT COUNT(*) AS n FROM sync_receipts").fetchone()["n"] > 0, True)
        finally:
            opened.close()

    def _count(self) -> int:
        connection = open_archive(self.archive)
        try:
            return connection.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"]
        finally:
            connection.close()


class BackupGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.work = Path("build") / "test-runs" / self._testMethodName
        if self.work.exists():
            shutil.rmtree(self.work)
        self.work.mkdir(parents=True)
        self.archive = self.work / "local-archive.sqlite"
        self.progress = self.work / "sync-progress.json"
        body = _one("m1", "原来的一条虚构聊天")
        save_batch(self.archive, body)
        self.progress.write_text(json.dumps({
            "version": 2,
            "legacy": {"lanes": {}, "anomalies": {}},
            "servers": {},
        }, ensure_ascii=False), encoding="utf-8")
        self.identity = inspect_archive(self.archive)
        self.before = self.archive.read_bytes()

    def test_empty_corrupt_and_bad_progress_keep_the_original(self) -> None:
        from memory_symbiosis.local_archive import inspect_archive as read_id
        empty = self.work / "empty.sqlite"
        import sqlite3
        sqlite3.connect(empty).close()
        with self.assertRaises(ValueError):
            restore_backup(self._zip(empty.read_bytes(), self.progress.read_bytes()), self.archive, self.progress)
        self.assertEqual(self.archive.read_bytes(), self.before)
        self.assertEqual(read_id(self.archive), self.identity)
        self.assertEqual(self._count(), 1)

        with self.assertRaises(ValueError):
            restore_backup(self._zip(b"not-a-database", self.progress.read_bytes()), self.archive, self.progress)
        self.assertEqual(self._count(), 1)
        self.assertEqual(self.archive.read_bytes(), self.before)

        with self.assertRaises(ValueError):
            restore_backup(self._zip(self.before, b'{"version":2}'), self.archive, self.progress)
        self.assertEqual(self._count(), 1)
        self.assertIn("原来的一条虚构聊天", self._texts())

    def test_interrupted_replace_rolls_back_and_good_restore_stays_incremental(self) -> None:
        import memory_symbiosis.local_archive as local_archive
        package = self.work / "good.zip"
        export_backup(self.archive, self.progress, package)
        second = _one("m2", "后来才有的一句")
        save_batch(self.archive, second)
        self.assertEqual(self._count(), 2)
        calls = {"n": 0}
        real = local_archive.replace_file

        def boom(src, dest):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("MID")
            return real(src, dest)

        local_archive.replace_file = boom
        try:
            with self.assertRaises(OSError):
                restore_backup(package, self.archive, self.progress)
        finally:
            local_archive.replace_file = real
        self.assertEqual(self._count(), 2)
        self.assertIn("后来才有的一句", self._texts())
        self.assertIn("原来的一条虚构聊天", self._texts())

        restore_backup(package, self.archive, self.progress)
        self.assertEqual(self._count(), 1)
        self.assertEqual(self._texts(), ["原来的一条虚构聊天"])
        root = self.work / "fixture"
        write_fixture(root, [
            message("m1", "原来的一条虚构聊天"),
            message("m2", "后来才有的一句"),
        ])
        store = CheckpointStore(self.work / "checkpoints.json")
        # 恢复后的进度只认识备份时的检查点。引擎检查点在这次测试里重新从档案对齐。
        from memory_symbiosis.phone_progress import fingerprint
        saved = fingerprint("m1", "companion", "2026-01-01T00:00:00Z", "原来的一条虚构聊天", "none")
        store.save(
            __import__("memory_symbiosis.model", fromlist=["Lane"]).Lane("fixture-companion", "acc-1", "role-a", "小林"),
            __import__("memory_symbiosis.model", fromlist=["Checkpoint"]).Checkpoint(
                format_signature="fixture-json-v1",
                adapter_version="0.1.0",
                product_version="0.2.1",
                source_version_name="1.0.0",
                source_version_code=1,
                db_format="",
                fingerprints={"m1": saved},
                status="ok",
            ),
        )
        uploader = LocalUploader(self.archive)
        resumed = run_sync(FixtureAdapter(), root, store, uploader,
                           process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(resumed[0].new_count, 1)
        self.assertEqual(self._count(), 2)
        quiet = run_sync(FixtureAdapter(), root, store, uploader,
                         process_running=False, version_name="1.0.0", version_code=1)
        self.assertEqual(quiet[0].new_count, 0)
        self.assertEqual(self._count(), 2)

    def _zip(self, database: bytes, progress: bytes) -> Path:
        package = self.work / "bad.zip"
        import zipfile
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("manifest.json", json.dumps({
                "kind": "memory-symbiosis-backup",
                "schema": 3,
                "product_version": "0.2.1",
            }))
            archive.writestr("archive.sqlite", database)
            archive.writestr("sync-progress.json", progress)
        return package

    def _count(self) -> int:
        from memory_symbiosis.server import open_archive
        connection = open_archive(self.archive)
        try:
            return connection.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"]
        finally:
            connection.close()

    def _texts(self) -> list[str]:
        from memory_symbiosis.server import open_archive
        connection = open_archive(self.archive)
        try:
            return [row["text"] for row in connection.execute("SELECT text FROM messages ORDER BY message_id")]
        finally:
            connection.close()


def _one(mid: str, text: str) -> dict:
    from memory_symbiosis.model import MemoryMessage
    item = MemoryMessage(message_id=mid, sender="companion", sent_at="2026-01-01T00:00:00Z", text=text)
    return {
        "app_id": "fixture-companion",
        "account_id": "acc-1",
        "role_id": "role-a",
        "role_name": "小林",
        "mode": "full",
        "messages": [_wire(item)],
    }


if __name__ == "__main__":
    unittest.main()
