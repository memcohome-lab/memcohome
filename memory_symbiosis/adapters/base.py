from __future__ import annotations

from pathlib import Path

from memory_symbiosis.model import Probe


class SourceAdapter:
    app_id = ""
    display_name = ""
    adapter_version = ""

    def probe(self, root: Path, *, process_running: bool, version_name: str, version_code: int) -> Probe:
        raise NotImplementedError
