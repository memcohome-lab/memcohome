"""共用增量引擎。不知道 EVE 的包名、路径或库表。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from memory_symbiosis import PRODUCT_VERSION
from memory_symbiosis.messages import phrase
from memory_symbiosis.adapters.base import SourceAdapter
from memory_symbiosis.model import Checkpoint, Lane, MemoryMessage, Probe


@dataclass
class SyncOutcome:
    lane: Lane
    status: str
    user_text: str
    mode: str = ""
    new_count: int = 0
    updated_count: int = 0
    duplicate_count: int = 0


@dataclass
class PlannedBatch:
    mode: str
    messages: list[MemoryMessage] = field(default_factory=list)


def plan_changes(existing: dict[str, str] | None, messages: list[MemoryMessage]) -> PlannedBatch:
    if existing is None:
        return PlannedBatch("full", list(messages))
    changed = []
    for message in messages:
        previous = existing.get(message.message_id)
        if previous != message.fingerprint():
            changed.append(message)
    return PlannedBatch("incremental", changed)


class CheckpointStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lanes: dict[str, Checkpoint] = {}
        if path.is_file():
            raw = json.loads(path.read_text(encoding="utf-8"))
            self._lanes = {key: Checkpoint.from_json(value) for key, value in raw["lanes"].items()}

    def get(self, lane: Lane) -> Checkpoint | None:
        return self._lanes.get(lane.key)

    def save(self, lane: Lane, checkpoint: Checkpoint) -> None:
        self._lanes[lane.key] = checkpoint
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps({"product_version": PRODUCT_VERSION, "lanes": {
                key: value.to_json() for key, value in self._lanes.items()
            }}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(self.path)


class Uploader:
    def upload(self, lane: Lane, mode: str, probe: Probe, messages: list[MemoryMessage]) -> dict:
        raise NotImplementedError


def sync_probe(probe: Probe, store: CheckpointStore, uploader: Uploader) -> list[SyncOutcome]:
    if probe.status != "ok":
        return []
    outcomes = []
    for lane, messages in probe.lanes:
        current = store.get(lane)
        if current and current.format_signature != probe.format_signature:
            current.status = "paused_format"
            store.save(lane, current)
            outcomes.append(SyncOutcome(lane, "paused_format", phrase("paused_format")))
            continue
        existing = None if current is None or current.status != "ok" else current.fingerprints
        planned = plan_changes(existing, messages)
        try:
            receipt = uploader.upload(lane, planned.mode, probe, planned.messages)
        except OSError:
            outcomes.append(SyncOutcome(lane, "upload_failed", phrase("upload_failed"), planned.mode))
            continue
        acked = set(receipt.get("acked_ids") or [])
        sent = {message.message_id for message in planned.messages}
        if acked != sent:
            outcomes.append(SyncOutcome(lane, "upload_failed", phrase("upload_failed"), planned.mode))
            continue
        fingerprints = {} if current is None else dict(current.fingerprints)
        for message in planned.messages:
            fingerprints[message.message_id] = message.fingerprint()
        store.save(lane, Checkpoint(
            format_signature=probe.format_signature,
            adapter_version=probe.adapter_version,
            product_version=PRODUCT_VERSION,
            source_version_name=probe.source_version_name,
            source_version_code=probe.source_version_code,
            db_format=probe.db_format,
            fingerprints=fingerprints,
            status="ok",
        ))
        new_count = int(receipt.get("new_count") or 0)
        updated_count = int(receipt.get("updated_count") or 0)
        duplicate_count = int(receipt.get("duplicate_count") or 0)
        if new_count:
            text = phrase("saved", count=new_count)
        elif updated_count:
            text = phrase("updated", count=updated_count)
        else:
            text = phrase("unchanged")
        outcomes.append(SyncOutcome(
            lane, "ok", text, planned.mode, new_count, updated_count, duplicate_count,
        ))
    return outcomes


def run_sync(
    adapter: SourceAdapter,
    root: Path,
    store: CheckpointStore,
    uploader: Uploader,
    *,
    process_running: bool,
    version_name: str,
    version_code: int,
) -> list[SyncOutcome]:
    probe = adapter.probe(
        root,
        process_running=process_running,
        version_name=version_name,
        version_code=version_code,
    )
    if probe.status != "ok":
        return [SyncOutcome(
            Lane(adapter.app_id, "", "", adapter.display_name),
            probe.status,
            probe.detail or phrase(probe.user_code),
        )]
    return sync_probe(probe, store, uploader)
