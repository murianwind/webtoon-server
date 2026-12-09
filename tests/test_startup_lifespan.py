"""
앱 시작/종료 생명주기(lifespan) 테스트.

예전에는 폐기 예정인 `@app.on_event("startup")` 안에서 db.init_schema → 스캔 태스크 시작 → 재스캔 예약 → (프로필 기능이 켜져
있으면) auth 등 나머지 스키마 생성 순으로 흩어져 있어서, 스캔 태스크가 뜬 뒤에 스키마가 만들어졌다. lifespan으로 옮기고
스키마 초기화를 스캔 시작보다 먼저 끝낸다. 종료할 때는 우리가 띄운 백그라운드 태스크를 정리한다.
"""

import asyncio
import importlib
import warnings

import pytest
from fastapi.testclient import TestClient

from app import auth, db, profile_devices, profiles, services

SCHEMA_MODULES = {"db": db, "auth": auth, "profiles": profiles, "profile_devices": profile_devices}


@pytest.fixture
def main_module(library, monkeypatch):
    import app.main as main

    monkeypatch.setenv("PROFILES_ENABLED", "true")
    importlib.reload(main)
    yield main
    monkeypatch.delenv("PROFILES_ENABLED", raising=False)
    importlib.reload(main)


def test_no_deprecated_on_event_hook_is_used(library):
    """GIVEN 앱 모듈을 새로 불러올 때 on_event 폐기 경고를 오류로 보게 하면"""
    import app.main as main

    with warnings.catch_warnings():
        warnings.filterwarnings("error", message=".*on_event is deprecated.*")

        """WHEN 모듈을 다시 불러오면 THEN 경고(=오류) 없이 불러와지고 startup 핸들러가 등록되지 않는다"""
        importlib.reload(main)
        assert main.app.router.on_startup == []
        assert main.app.router.on_shutdown == []


def test_every_schema_is_ready_before_the_scan_starts(main_module, monkeypatch):
    """GIVEN 스키마 초기화와 첫 스캔이 호출되는 순서를 기록하도록 바꿔 두고"""
    events: list[str] = []
    for name, module in SCHEMA_MODULES.items():
        original = module.init_schema

        def recorded(original=original, name=name):
            events.append(f"schema:{name}")
            original()

        monkeypatch.setattr(module, "init_schema", recorded)

    async def _noop():
        pass

    def fake_initial_scan():
        events.append("scan")  # 스캔 태스크를 만드는 순간에 기록한다(코루틴이 실제로 도는 시점이 아니라)
        return _noop()

    monkeypatch.setattr(services, "initial_scan", fake_initial_scan)

    """WHEN 서버가 시작되면"""
    with TestClient(main_module.app):
        pass

    """THEN 스캔이 시작되기 전에 모든 스키마(db, auth, 프로필 관련)가 먼저 만들어진다"""
    assert "scan" in events
    scan_at = events.index("scan")
    assert {f"schema:{n}" for n in SCHEMA_MODULES} <= set(events[:scan_at])


def test_background_tasks_started_at_startup_are_stopped_at_shutdown(main_module, monkeypatch):
    """GIVEN 끝나지 않는 첫 스캔(네트워크 드라이브 스캔이 오래 걸리는 상황)"""
    state = {"cancelled": False}

    async def endless_scan():
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise

    monkeypatch.setattr(services, "initial_scan", endless_scan)

    """WHEN 서버를 시작했다가 종료하면"""
    with TestClient(main_module.app):
        assert state["cancelled"] is False

    """THEN 종료할 때 그 태스크가 취소되어 정리된다"""
    assert state["cancelled"] is True
