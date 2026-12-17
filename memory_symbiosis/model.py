from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Lane:
    app_id: str
    account_id: str
    role_id: str
    role_name: str

    @property
    def key(self) -> str:
        return f"{self.app_id}\n{self.account_id}\n{self.role_id}"


@dataclass
class MemoryMessage:
    message_id: str
    sender: str
    sent_at: str
    text: str
    image_status: str = "none"
    image_bytes: bytes | None = None
    deleted: bool = False

    def __post_init__(self) -> None:
        if self.sender not in {"me", "companion"}:
            raise ValueError("BAD_SENDER")
        if self.image_status not in {"none", "present", "missing"}:
            raise ValueError("BAD_IMAGE_STATUS")
        if self.image_status == "present":
            if not self.image_bytes:
                raise ValueError("IMAGE_BYTES_REQUIRED")
        elif self.image_bytes is not None:
            raise ValueError("IMAGE_BYTES_UNEXPECTED")

    @property
    def image_sha(self) -> str:
        if self.image_status != "present" or self.image_bytes is None:
            return ""
        return sha256_bytes(self.image_bytes)

    def fingerprint(self) -> str:
        payload = {
            "deleted": self.deleted,
            "id": self.message_id,
            "image_sha": self.image_sha,
            "image_status": self.image_status,
            "sender": self.sender,
            "sent_at": self.sent_at,
            "text": self.text,
        }
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        return sha256_bytes(raw.encode("utf-8"))


@dataclass
class Probe:
    status: str
    user_code: str
    format_signature: str = ""
    adapter_version: str = ""
    source_version_name: str = ""
    source_version_code: int = 0
    db_format: str = ""
    lanes: list[tuple[Lane, list[MemoryMessage]]] = field(default_factory=list)
    detail: str = ""


@dataclass
class Checkpoint:
    format_signature: str
    adapter_version: str
    product_version: str
    source_version_name: str
    source_version_code: int
    db_format: str
    fingerprints: dict[str, str]
    status: str

    def to_json(self) -> dict:
        return {
            "format_signature": self.format_signature,
            "adapter_version": self.adapter_version,
            "product_version": self.product_version,
            "source_version_name": self.source_version_name,
            "source_version_code": self.source_version_code,
            "db_format": self.db_format,
            "fingerprints": self.fingerprints,
            "status": self.status,
        }

    @classmethod
    def from_json(cls, raw: dict) -> "Checkpoint":
        return cls(
            format_signature=raw["format_signature"],
            adapter_version=raw["adapter_version"],
            product_version=raw["product_version"],
            source_version_name=raw["source_version_name"],
            source_version_code=int(raw["source_version_code"]),
            db_format=raw["db_format"],
            fingerprints=dict(raw["fingerprints"]),
            status=raw["status"],
        )
