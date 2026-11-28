"""외부 연동(webtoon-manager)이 스캔 범위를 골라서 시킬 수 있다 — "fast"(로컬 플랫폼) / "slow"(SLOW_PLATFORMS로 지정한 네트워크 드라이브) / "all"(둘 다, 기본).

왜: 다운로드는 로컬 폴더에 떨어지고 아카이빙만 원드라이브로 옮긴다. 그런데 스캔이 한 번에 하나만 돌고 늘 전체를 훑어서, 아카이빙 뒤 30분짜리 원격 스캔이 도는 동안
다운로드가 끝나도 로컬 스캔을 끼워 넣을 수 없었고, 다운로드 리포트("바로가기" 링크가 새 회차를 가리키게 스캔을 기다린다)가 그만큼 늦어졌다.
이제 로컬(fast)과 네트워크(slow) 스캔은 서로 다른 작업으로 **동시에** 돌 수 있고, 같은 범위의 요청끼리만 합류한다. 범위를 안 주면 예전처럼 전체(all)다.
"""
import asyncio
import os

import httpx
import pytest

from app import catalog, services
from tests.conftest import make_chapter_zip

H = {"X-Integration-Token": "secret"}


@pytest.fixture(autouse=True)
def fresh_scan_state(monkeypatch):
    monkeypatch.setattr(services, "_lane_tasks", {lane: None for lane in services.SCAN_LANES})
    monkeypatch.setattr(services, "_lane_finished_at", {lane: None for lane in services.SCAN_LANES})
    monkeypatch.setenv("INTEGRATION_TOKEN", "secret")


def _make_platforms(lib_root, monkeypatch):
    for platform in ("naver", "kakao", "onedrive"):
        make_chapter_zip(os.path.join(lib_root, platform, f"{platform}작품", "1화.zip"))
    monkeypatch.setenv("SLOW_PLATFORMS", "onedrive")


def test_platforms_in_scope_split_by_slow_platforms(library, monkeypatch):
    """GIVEN 로컬 플랫폼 둘 + SLOW_PLATFORMS 하나 THEN fast는 로컬만, slow는 네트워크만, all은 전부(로컬 먼저)"""
    _make_platforms(str(library), monkeypatch)
    assert services.platforms_in_scope("fast") == ["kakao", "naver"]
    assert services.platforms_in_scope("slow") == ["onedrive"]
    assert services.platforms_in_scope("all") == ["kakao", "naver", "onedrive"]
    assert services.lanes_for("all") == ("fast", "slow") and services.lanes_for("fast") == ("fast",) and services.lanes_for("slow") == ("slow",)


def test_fast_scan_only_touches_local_platforms_and_keeps_slow_catalog(library, monkeypatch):
    """GIVEN 전체 스캔으로 세 플랫폼이 다 올라와 있음 WHEN 로컬(fast)만 다시 스캔 THEN 네트워크 플랫폼 시리즈는 그대로 남고(정리되지 않음), 로컬에 새로 생긴 시리즈만 추가된다"""
    _make_platforms(str(library), monkeypatch)
    asyncio.run(services.scan_platforms("all"))
    assert {s["platform"] for s in catalog.get_series_map().values()} == {"naver", "kakao", "onedrive"}
    make_chapter_zip(os.path.join(str(library), "naver", "새작품", "1화.zip"))
    make_chapter_zip(os.path.join(str(library), "onedrive", "원격새작품", "1화.zip"))
    asyncio.run(services.scan_platforms("fast"))
    names = {s["title"] for s in catalog.get_series_map().values()}
    assert "새작품" in names and "onedrive작품" in names and "원격새작품" not in names, names   # 네트워크 쪽은 건드리지 않았다
    assert catalog.get_known_platforms() == ["kakao", "naver", "onedrive"], "플랫폼 목록(폴더 이름)은 범위와 상관없이 전부 알고 있다"
    asyncio.run(services.scan_platforms("slow"))
    assert "원격새작품" in {s["title"] for s in catalog.get_series_map().values()}


def test_scope_in_request_body_and_per_scope_status(library, monkeypatch):
    """WHEN {"scope": "fast"}로 요청 THEN 로컬 레인만 시작하고 응답에 scope가 들어가며, scan-status는 범위별 진행 여부를 돌려준다(없으면 전체)"""
    import app.main as main_module
    _make_platforms(str(library), monkeypatch)

    async def scenario():
        gates = {"fast": asyncio.Event(), "slow": asyncio.Event()}; runs = []
        async def fake_impl(lane, platforms):
            runs.append((lane, platforms)); await gates[lane].wait()
        monkeypatch.setattr(services, "_scan_platforms_impl", fake_impl)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main_module.app), base_url="http://test") as c:
            r = await c.post("/api/integration/rescan", headers=H, json={"scope": "fast"})
            assert r.status_code == 200 and r.json() == {"started": True, "running": True, "scope": "fast"}, r.json()
            await asyncio.sleep(0.05)
            assert runs == [("fast", ["kakao", "naver"])]
            status = (await c.get("/api/integration/scan-status", headers=H)).json()
            assert status["running"] is True and status["scopes"]["fast"]["running"] is True and status["scopes"]["slow"]["running"] is False
            assert status["scopes"]["fast"]["platforms"] == ["kakao", "naver"] and status["scopes"]["slow"]["platforms"] == ["onedrive"]
            assert (await c.get("/api/integration/scan-status", headers=H, params={"scope": "slow"})).json()["running"] is False
            assert (await c.get("/api/integration/scan-status", headers=H, params={"scope": "fast"})).json()["running"] is True
            again = (await c.post("/api/integration/rescan", headers=H, json={"scope": "fast"})).json()
            assert again == {"started": False, "running": True, "scope": "fast"} and len(runs) == 1              # 같은 범위는 합류
            gates["fast"].set(); await asyncio.sleep(0.05)
            status = (await c.get("/api/integration/scan-status", headers=H, params={"scope": "fast"})).json()
            assert status["running"] is False and status["last_scan_finished_at"] and status["scopes"]["fast"]["last_scan_finished_at"]
            assert status["scopes"]["slow"]["last_scan_finished_at"] is None
    asyncio.run(scenario())


def test_fast_scan_runs_alongside_a_slow_scan(library, monkeypatch):
    """GIVEN 네트워크(slow) 스캔이 30분째 도는 중 WHEN 다운로드가 끝나 로컬(fast) 스캔을 요청 THEN 기다리지 않고 바로 돌아서 먼저 끝난다 — 전체(all) 상태는 slow가 끝날 때까지 진행 중"""
    import app.main as main_module
    _make_platforms(str(library), monkeypatch)

    async def scenario():
        gates = {"fast": asyncio.Event(), "slow": asyncio.Event()}; runs = []
        async def fake_impl(lane, platforms):
            runs.append(lane); await gates[lane].wait()
        monkeypatch.setattr(services, "_scan_platforms_impl", fake_impl)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main_module.app), base_url="http://test") as c:
            assert (await c.post("/api/integration/rescan", headers=H, json={"scope": "slow"})).json()["started"] is True
            await asyncio.sleep(0.05)
            r = (await c.post("/api/integration/rescan", headers=H, json={"scope": "fast"})).json()
            await asyncio.sleep(0.05)
            assert r["started"] is True and runs == ["slow", "fast"]                                           # 느린 스캔에 막히지 않고 바로 시작
            gates["fast"].set(); await asyncio.sleep(0.05)
            assert (await c.get("/api/integration/scan-status", headers=H, params={"scope": "fast"})).json()["running"] is False
            assert (await c.get("/api/integration/scan-status", headers=H, params={"scope": "slow"})).json()["running"] is True
            assert (await c.get("/api/integration/scan-status", headers=H)).json()["running"] is True              # 전체로 보면 아직 도는 중
            gates["slow"].set(); await asyncio.sleep(0.05)
            assert (await c.get("/api/integration/scan-status", headers=H)).json()["running"] is False
    asyncio.run(scenario())


def test_no_scope_means_all_and_joins_running_lanes(library, monkeypatch):
    """WHEN 범위 없이(옛 호출) 요청 THEN 두 레인을 모두 시작한다(scope=all). 한 레인이 이미 돌고 있으면 그 레인은 합류하고 나머지만 새로 시작(started=True)"""
    import app.main as main_module
    _make_platforms(str(library), monkeypatch)

    async def scenario():
        gate = asyncio.Event(); runs = []
        async def fake_impl(lane, platforms):
            runs.append(lane); await gate.wait()
        monkeypatch.setattr(services, "_scan_platforms_impl", fake_impl)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main_module.app), base_url="http://test") as c:
            assert (await c.post("/api/integration/rescan", headers=H, json={"scope": "fast"})).json()["started"] is True
            r = (await c.post("/api/integration/rescan", headers=H)).json()
            await asyncio.sleep(0.05)
            assert r == {"started": True, "running": True, "scope": "all"} and sorted(runs) == ["fast", "slow"]
            assert (await c.post("/api/integration/rescan", headers=H)).json()["started"] is False and len(runs) == 2
            gate.set(); await asyncio.sleep(0.05)
    asyncio.run(scenario())


def test_unknown_scope_is_rejected(client, monkeypatch):
    assert client.post("/api/integration/rescan", headers=H, json={"scope": "medium"}).status_code == 422
    assert client.get("/api/integration/scan-status", headers=H, params={"scope": "medium"}).status_code == 422


def test_one_lane_failing_does_not_block_the_other(library, monkeypatch):
    """GIVEN 네트워크 레인이 오류로 끝남 THEN 로컬 레인은 그대로 끝나고, 전체 스캔(scan_all_platforms_incrementally)은 오류를 알리되 다음 스캔을 막지 않는다"""
    _make_platforms(str(library), monkeypatch)

    async def scenario():
        done = []
        async def impl(lane, platforms):
            if lane == "slow":
                raise RuntimeError("마운트 끊김")
            await asyncio.sleep(0.05)  # 로컬 레인이 네트워크 레인의 오류보다 늦게 끝나는 경우(느린 CI 러너)를 항상 재현한다
            done.append(lane)
        monkeypatch.setattr(services, "_scan_platforms_impl", impl)
        with pytest.raises(RuntimeError):
            await services.scan_all_platforms_incrementally()
        # 오류는 네트워크 레인이 실패하는 즉시 올라오고 로컬 레인은 그와 별개로 계속 도므로(scan_platforms 참고),
        # 로컬 레인이 끝나길 기다린 뒤에 확인한다(안 기다리면 어느 쪽이 먼저 끝나느냐에 따라 결과가 달라진다)
        await asyncio.wait_for(asyncio.shield(services._lane_tasks["fast"]), timeout=5)
        assert done == ["fast"] and not services.is_scan_running()
        assert services.start_background_scan("slow") is True; await asyncio.sleep(0.01)
        assert not services.is_scan_running("slow")
    asyncio.run(scenario())
