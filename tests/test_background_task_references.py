"""
#59 일부 백그라운드 작업이 참조 없이 생성되어 끝나기 전에 사라질 수 있음.

asyncio 이벤트 루프는 작업을 약한 참조로만 들고 있어서, create_task의 반환값을 버리면 끝나기 전에 작업이 사라질 수 있다
(https://docs.python.org/3/library/asyncio-task.html#asyncio.create_task). 기다리는 쪽이 없는 작업은 모두
services.spawn_background로 띄워 끝날 때까지 참조를 들고 있게 한다.
"""

import asyncio
import importlib

import pytest
from fastapi.testclient import TestClient

from app import auth, profile_devices as devices, profiles, services
from conftest import make_chapter_zip


def test_spawn_background_keeps_a_reference_until_the_task_finishes():
    async def scenario():
        release = asyncio.Event()

        async def work():
            await release.wait()

        services.spawn_background(work())
        """GIVEN 아직 끝나지 않은 백그라운드 작업 THEN 참조가 남아 있다"""
        assert len(services._background_tasks) == 1
        release.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        """WHEN 끝나면 THEN 참조를 놓는다"""
        assert len(services._background_tasks) == 0

    asyncio.run(scenario())


@pytest.fixture
def recorded_spawns(library, monkeypatch):
    spawned = []

    def record(coro):
        spawned.append(coro.__qualname__)
        coro.close()  # 실제로 돌리지 않는다(디스코드 등 외부 호출 없이 "어디로 띄웠는지"만 본다)

    monkeypatch.setattr(services, "spawn_background", record)
    return spawned


def test_folder_include_refresh_is_spawned_with_a_reference(client, library, recorded_spawns):
    """GIVEN 제외한 시리즈 폴더"""
    make_chapter_zip(str(library / "naver" / "가웹툰" / "001.zip"))
    client.post("/api/rescan")
    client.post("/api/series-folders/exclude", json={"platform": "naver", "series": "가웹툰"})

    """WHEN 다시 포함하면 THEN 폴더 갱신은 spawn_background로 띄운다"""
    client.post("/api/series-folders/include", json={"platform": "naver", "series": "가웹툰"})
    assert "refresh_series_folder_in_background" in recorded_spawns


def test_profile_notifications_are_spawned_with_a_reference(library, monkeypatch, recorded_spawns):
    import app.main as main_module

    monkeypatch.setenv("PROFILES_ENABLED", "true")
    importlib.reload(main_module)
    try:
        make_chapter_zip(str(library / "naver" / "가웹툰" / "001.zip"))
        auth.init_schema()
        profiles.init_schema()
        devices.init_schema()
        created = profiles.create_profile("딸")
        profiles.set_browse_filters(created["id"], [("naver", profiles.NO_AGE_RATING)])
        with TestClient(main_module.app) as admin:
            admin.post("/api/auth/login", json={"password": auth.ensure_admin_password_exists()})
            admin.post("/api/rescan")
            series_id = admin.get("/api/series").json()[0]["id"]
            base = f"/p/{created['token']}/api"
            family = [TestClient(main_module.app) for _ in range(2)]
            for device in family:
                assert device.get(f"{base}/series").status_code == 200  # 기기 2대를 채워 3번째가 승인을 요청하게 한다

            """WHEN 등록된 기기가 둘러보기 요청을, 3번째 기기가 승인 요청을 보내면"""
            assert family[0].post(f"{base}/browse/{series_id}/request").status_code == 200
            assert TestClient(main_module.app).post(f"{base}/device/request").status_code == 200
    finally:
        monkeypatch.delenv("PROFILES_ENABLED", raising=False)
        importlib.reload(main_module)

    """THEN 디스코드 알림은 spawn_background로 띄운다"""
    assert recorded_spawns.count("send") == 2


def test_cover_precompute_after_folder_refresh_is_spawned_with_a_reference(client, library, recorded_spawns):
    """GIVEN 디스크에 있는 시리즈 폴더"""
    make_chapter_zip(str(library / "naver" / "가웹툰" / "001.zip"))
    client.post("/api/rescan")
    recorded_spawns.clear()

    """WHEN 그 폴더를 다시 읽어 들이면"""
    asyncio.run(services.refresh_series_folder("naver", "가웹툰"))

    """THEN 커버 사전 생성도 spawn_background로 띄운다"""
    assert "_run_precompute" in recorded_spawns
