from __future__ import annotations

from memory_symbiosis.adapters.eve import EveAdapter
from memory_symbiosis.adapters.fixture_app import FixtureAdapter

# 只有经过本仓库测试的适配器会出现在这里。未登记的软件对用户显示「暂不支持」。
ADAPTERS = {
    EveAdapter.app_id: EveAdapter(),
    FixtureAdapter.app_id: FixtureAdapter(),
}


def get_adapter(app_id: str):
    adapter = ADAPTERS.get(app_id)
    if adapter is None:
        return None
    return adapter


def supported_apps() -> list[tuple[str, str]]:
    return [(item.app_id, item.display_name) for item in ADAPTERS.values()]
