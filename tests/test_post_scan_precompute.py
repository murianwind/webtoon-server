"""
스캔이 끝난 뒤의 후처리(커버·겹침 사전계산, services._precompute_after_scan)가 수동/자동/외부 연동(webtoon-manager)
재스캔 어디서 시작했든 같은 경로로 예약되는지에 대한 회귀 테스트.

예전에는 수동 재스캔(/api/rescan)·자동 재스캔·초기 스캔이 각자 스캔이 끝난 뒤 이 후처리를 직접 호출했는데, 외부 연동의
/api/integration/rescan은 start_background_scan만 부르고 끝나서 후처리가 없었다(새 시리즈의 커버가 첫 요청 때 한꺼번에
만들어져 느려지고, 겹침 사전계산은 다음 자동 재스캔까지 돌지 않았다).

약속:
  1) 레인이 성공적으로 끝나면 후처리가 예약된다(레인마다 한 번). 시작한 경로(수동/자동/초기/연동)와 상관없다.
  2) 오류로 끝난 레인은 후처리를 예약하지 않는다.
  3) 후처리가 이미 돌고 있을 때 들어온 요청은 버려지지 않고, 끝난 뒤 한 번 더 돈다(먼저 끝난 레인의 후처리가 도는
     동안 다른 레인이 끝나도 그 레인의 새 시리즈가 빠지지 않게).
"""

import asyncio
import time

import pytest

from app import services
from tests.conftest import make_chapter_zip

H = {"X-Integration-Token": "secret"}


@pytest.fixture(autouse=True)
def fresh_scan_state(monkeypatch):
    monkeypatch.setattr(services, "_lane_tasks", {lane: None for lane in services.SCAN_LANES})
    monkeypatch.setattr(services, "_lane_finished_at", {lane: None for lane in services.SCAN_LANES})
    monkeypatch.setenv("INTEGRATION_TOKEN", "secret")


@pytest.fixture
def precompute_calls(monkeypatch):
    """_precompute_after_scan이 예약된 횟수를 센다(실제 사전계산은 돌리지 않는다). client보다 먼저 쓰면 시작 스캔도 센다."""
    calls = []

    async def fake_precompute():
        calls.append(time.monotonic())

    monkeypatch.setattr(services, "_precompute_after_scan", fake_precompute)
    return calls


def _wait_until(condition, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


def _wait_until_idle():
    assert _wait_until(lambda: not services.is_scan_running()), "스캔이 끝나지 않았다"
    time.sleep(0.2)  # 마지막 레인의 완료 콜백이 후처리를 예약할 시간


def test_integration_rescan_schedules_the_post_scan_precompute(precompute_calls, client, library):
    """GIVEN 시작 시 스캔이 끝난 서버에 다운로드 프로그램이 새 시리즈를 받아 둔 상태"""
    _wait_until_idle()
    precompute_calls.clear()
    make_chapter_zip(str(library / "naver" / "새웹툰" / "001.zip"))

    """WHEN 외부 연동이 /api/integration/rescan으로 로컬 스캔을 시키고 스캔이 끝나면"""
    response = client.post("/api/integration/rescan", headers=H, json={"scope": "fast"})
    assert response.status_code == 200 and response.json()["started"] is True

    """THEN 수동/자동 재스캔과 같은 후처리(커버·겹침 사전계산)가 예약된다"""
    assert _wait_until(lambda: len(precompute_calls) >= 1), "연동 재스캔이 끝나도 후처리가 예약되지 않았다"


def test_manual_rescan_schedules_the_precompute_once_per_finished_lane(precompute_calls, client, library):
    """GIVEN 시작 시 스캔이 끝난 서버"""
    _wait_until_idle()
    precompute_calls.clear()

    """WHEN 수동 재스캔(/api/rescan)을 하면"""
    assert client.post("/api/rescan").status_code == 200
    _wait_until_idle()

    """THEN 끝난 레인마다 한 번씩만 예약된다(라우트가 따로 또 부르는 중복이 없다)"""
    assert len(precompute_calls) == len(services.SCAN_LANES)


def test_the_startup_scan_schedules_the_precompute_once_per_finished_lane(precompute_calls, client, library):
    """GIVEN 서버가 시작하면서 초기 스캔을 시작했고
    WHEN 그 스캔이 끝나면"""
    _wait_until_idle()

    """THEN 초기 스캔 쪽에서 따로 또 부르지 않고 레인마다 한 번씩만 예약된다"""
    assert len(precompute_calls) == len(services.SCAN_LANES)


def test_a_failed_lane_does_not_schedule_the_precompute(precompute_calls, library, monkeypatch):
    """GIVEN 스캔이 오류로 끝나는 레인"""
    async def boom(lane, platforms):
        raise RuntimeError("디스크 오류")

    monkeypatch.setattr(services, "_scan_platforms_impl", boom)

    async def scenario():
        with pytest.raises(RuntimeError):
            await services.scan_platforms("fast")
        await asyncio.sleep(0.05)

    """WHEN 그 레인이 끝나면"""
    asyncio.run(scenario())

    """THEN 후처리를 예약하지 않는다(스캔 결과가 불완전하므로)"""
    assert precompute_calls == []


def test_a_request_during_a_running_precompute_is_deferred_not_dropped(library, monkeypatch):
    """GIVEN 한 레인의 후처리(커버 생성)가 아직 돌고 있을 때"""
    runs = []

    async def no_overlap():
        return None

    async def gated_covers():
        runs.append("covers")
        await gate.wait()

    monkeypatch.setattr(services.overlap, "precompute_overlaps", no_overlap)
    monkeypatch.setattr(services, "precompute_covers", gated_covers)

    async def scenario():
        nonlocal gate
        gate = asyncio.Event()
        first = asyncio.create_task(services._precompute_after_scan())
        await asyncio.sleep(0.02)
        """WHEN 그 사이에 다른 레인이 끝나 후처리 요청이 두 번 들어오면"""
        second = asyncio.create_task(services._precompute_after_scan())
        third = asyncio.create_task(services._precompute_after_scan())
        await asyncio.sleep(0.02)
        gate.set()
        await asyncio.gather(first, second, third)

    gate = None
    asyncio.run(scenario())

    """THEN 버려지지 않고, 진행 중이던 것이 끝난 뒤 한 번 더 돈다(요청이 여러 번이어도 한 번으로 모인다)"""
    assert runs == ["covers", "covers"]
