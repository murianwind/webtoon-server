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
    # 마지막 레인의 완료 콜백이 예약한 후처리까지 끝나길 기다린다(고정 시간 sleep은 느린 CI에서 흔들린다)
    assert _wait_until(lambda: not services._background_tasks), "후처리 작업이 끝나지 않았다"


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


def test_a_post_scan_request_waits_for_a_single_cover_precompute_instead_of_being_lost(library, monkeypatch):
    """GIVEN 폴더 재포함으로 시작된 단일 커버 사전계산이 락을 잡고 있을 때(스캔 후처리가 아니라 다른 종류의 작업)"""
    runs = []

    async def no_overlap():
        return None

    async def scan_covers():
        runs.append("scan-covers")

    monkeypatch.setattr(services.overlap, "precompute_overlaps", no_overlap)
    monkeypatch.setattr(services, "precompute_covers", scan_covers)

    async def scenario():
        gate = asyncio.Event()

        async def one_cover():
            await gate.wait()

        single = asyncio.create_task(services._run_precompute(one_cover))
        await asyncio.sleep(0.02)
        """WHEN 그 사이에 레인이 끝나 스캔 후처리가 요청되면"""
        post_scan = asyncio.create_task(services._precompute_after_scan())
        await asyncio.sleep(0.02)
        assert runs == []  # 단일 커버가 아직 락을 잡고 있다
        gate.set()
        await asyncio.gather(single, post_scan)

    asyncio.run(scenario())

    """THEN 요청이 사라지지 않고, 단일 커버가 끝난 뒤 스캔 후처리가 한 번 실행된다"""
    assert runs == ["scan-covers"]


def test_a_failing_post_scan_precompute_is_logged_and_leaves_nothing_behind(library, monkeypatch, caplog):
    """GIVEN 스캔 후처리가 예외로 끝나는 경우"""
    attempts = []

    async def no_overlap():
        return None

    async def failing_covers():
        attempts.append("fail")
        raise RuntimeError("커버 생성 실패")

    async def working_covers():
        attempts.append("ok")

    monkeypatch.setattr(services.overlap, "precompute_overlaps", no_overlap)

    async def scenario():
        monkeypatch.setattr(services, "precompute_covers", failing_covers)
        services._spawn_background(services._precompute_after_scan())
        await asyncio.sleep(0.05)
        monkeypatch.setattr(services, "precompute_covers", working_covers)
        """WHEN 그 뒤에 후처리를 다시 요청하면"""
        await services._precompute_after_scan()

    with caplog.at_level("ERROR", logger="webtoon-server"):
        asyncio.run(scenario())

    """THEN 실패는 로그에 남고(확인되지 않은 예외로 묻히지 않는다), 이전 실패가 남긴 상태 때문에 불필요하게 두 번 돌지 않는다"""
    app_errors = [r for r in caplog.records if r.name == "webtoon-server" and r.exc_info]  # asyncio의 "확인되지 않은 예외" 경고가 아니라 앱 로거의 기록
    assert any("커버 생성 실패" in str(r.exc_info[1]) for r in app_errors), "예외가 앱 로그에 남지 않았다"
    assert attempts == ["fail", "ok"]


def test_cancelling_a_waiting_post_scan_request_leaves_the_state_clean_for_later_requests(library, monkeypatch):
    """GIVEN 개별 커버 작업이 락을 잡고 있어 스캔 후처리 요청이 락을 기다리는 중일 때
    (알려진 한계: 이 요청이 취소되면 이 요청이 대신 처리하기로 한 합쳐진 요청도 함께 사라진다. 서버 종료 중에만 생긴다)"""
    runs = []

    async def no_overlap():
        return None

    async def scan_covers():
        runs.append("scan-covers")

    monkeypatch.setattr(services.overlap, "precompute_overlaps", no_overlap)
    monkeypatch.setattr(services, "precompute_covers", scan_covers)

    async def scenario():
        gate = asyncio.Event()

        async def one_cover():
            await gate.wait()

        holder = asyncio.create_task(services._run_precompute(one_cover))
        await asyncio.sleep(0.02)
        waiting = asyncio.create_task(services._precompute_after_scan())
        await asyncio.sleep(0.02)
        assert services._post_scan_precompute_waiting is True

        """WHEN 기다리던 요청이 락을 얻기 전에 취소되면"""
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting

        """THEN 대기 상태가 남지 않고"""
        assert services._post_scan_precompute_waiting is False
        gate.set()
        await holder

        """AND 그 뒤에 들어온 요청은 정상적으로 돈다(영영 합쳐져 버려지지 않는다)"""
        await services._precompute_after_scan()

    asyncio.run(scenario())
    assert runs == ["scan-covers"]
