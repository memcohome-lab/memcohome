"""把引擎的结果交给用户自己的服务器。服务器确认之前不推进进度。"""

from __future__ import annotations

import json
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from memory_symbiosis import PRODUCT_VERSION
from memory_symbiosis.engine import Uploader
from memory_symbiosis.model import Lane, MemoryMessage, Probe


class HttpUploader(Uploader):
    def __init__(self, base_url: str, token: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.fail_times = 0
        self._opener = build_opener(ProxyHandler({}))

    def upload(self, lane: Lane, mode: str, probe: Probe, messages: list[MemoryMessage]) -> dict:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise OSError("NETWORK")
        payload = {
            "product_version": PRODUCT_VERSION,
            "app_id": lane.app_id,
            "account_id": lane.account_id,
            "role_id": lane.role_id,
            "role_name": lane.role_name,
            "mode": mode,
            "format_signature": probe.format_signature,
            "adapter_version": probe.adapter_version,
            "source_version_name": probe.source_version_name,
            "source_version_code": probe.source_version_code,
            "messages": [
                {
                    "message_id": message.message_id,
                    "sender": message.sender,
                    "sent_at": message.sent_at,
                    "text": message.text,
                    "fingerprint": message.fingerprint(),
                    "image_status": message.image_status,
                    "image_sha": message.image_sha,
                    "image_hex": message.image_bytes.hex() if message.image_bytes else "",
                }
                for message in messages
            ],
        }
        request = Request(
            self.base_url + "/api/sync",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=10) as response:
                return json.loads(response.read().decode("utf-8"))
        except URLError as error:
            raise OSError("NETWORK") from error
