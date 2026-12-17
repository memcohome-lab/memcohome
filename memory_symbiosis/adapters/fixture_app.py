"""虚构聊天软件，只用于测试通用引擎。它不是 EVE，也不读取真实聊天。"""

from __future__ import annotations

import json
from pathlib import Path

from memory_symbiosis.adapters.base import SourceAdapter
from memory_symbiosis.messages import phrase
from memory_symbiosis.model import Lane, MemoryMessage, Probe
from memory_symbiosis.snapshot import SnapshotError, capture_sqlite


class FixtureAdapter(SourceAdapter):
    app_id = "fixture-companion"
    display_name = "测试用聊天软件"
    adapter_version = "0.1.0"
    format_signature = "fixture-json-v1"

    def probe(self, root: Path, *, process_running: bool, version_name: str, version_code: int) -> Probe:
        if version_name != "1.0.0":
            return Probe("paused_format", "paused_format", detail=phrase("paused_format"))
        manifest_path = root / "manifest.json"
        if not manifest_path.is_file():
            return Probe("snapshot_failed", "snapshot_failed", detail=phrase("snapshot_failed"))
        try:
            captured = capture_sqlite(
                root / "chat.sqlite",
                root / ".snapshot",
                process_running=process_running,
            )
        except SnapshotError as error:
            code = "need_close" if error.code == "SOURCE_STILL_OPEN" else "snapshot_failed"
            return Probe("paused" if code == "need_close" else "snapshot_failed", code, detail=phrase(code))
        del captured
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        lanes = []
        for lane_raw in raw["lanes"]:
            lane = Lane(self.app_id, lane_raw["account_id"], lane_raw["role_id"], lane_raw["role_name"])
            messages = []
            for item in lane_raw["messages"]:
                image = item.get("image_hex")
                messages.append(MemoryMessage(
                    message_id=item["id"],
                    sender=item["sender"],
                    sent_at=item["sent_at"],
                    text=item["text"],
                    image_status=item.get("image_status", "none"),
                    image_bytes=bytes.fromhex(image) if image else None,
                ))
            lanes.append((lane, messages))
        return Probe(
            status="ok",
            user_code="working",
            format_signature=self.format_signature,
            adapter_version=self.adapter_version,
            source_version_name=version_name,
            source_version_code=version_code,
            db_format="fixture-json-v1",
            lanes=lanes,
        )
