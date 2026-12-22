"""
주간 점검 이슈(2026-12) 재현 테스트 - 공유 프로필 접속 시간, 기기, 삭제.

#50 자정을 넘기는 접속 시간대는 항상 차단됨 → 그날 안(00:00~24:00)에서만 받고, 시작 ≥ 끝이면 저장 400(사용자 결정 Q9)
#55 접속 시간 설정 안내문이 서버 동작과 반대임 → 안내문대로: 체크 안 한 요일은 제한 없음(사용자 결정 Q8)
#57 쿠키 없는 요청이 모두 기기로 자동 등록되어 2대 제한 슬롯을 소모함
#58 프로필을 삭제해도 설정, 접속 시간대, 요청 내역이 남음
"""

import importlib
from datetime import datetime
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import access_requests, auth, db, profile_devices as devices, profile_settings, profile_time_restrictions as time_restrictions, profiles
from conftest import make_chapter_zip


@pytest.fixture
def profile_ctx(library, monkeypatch):
    import app.main as main_module

    monkeypatch.setenv("PROFILES_ENABLED", "true")
    importlib.reload(main_module)
    make_chapter_zip(str(library / "naver" / "웹툰" / "001.zip"))
    make_chapter_zip(str(library / "naver" / "웹툰" / "002.zip"))
    for module in (auth, profiles, time_restrictions, devices, profile_settings, access_requests):
        module.init_schema()
    created = profiles.create_profile("딸")
    with TestClient(main_module.app) as admin:
        admin.post("/api/auth/login", json={"password": auth.ensure_admin_password_exists()})
        admin.post("/api/rescan")
        series_id = admin.get("/api/series").json()[0]["id"]
        admin.put(f"/api/admin/profiles/{created['id']}/allowed-series", json={"series_ids": [series_id]})
        chapters = admin.get(f"/api/series/{series_id}/chapters").json()["chapters"]
        yield {
            "app": main_module.app, "admin": admin, "token": created["token"], "profile_id": created["id"],
            "series_id": series_id, "chapters": chapters,
        }
    monkeypatch.delenv("PROFILES_ENABLED", raising=False)
    importlib.reload(main_module)


def _put_windows(ctx, windows):
    return ctx["admin"].put(f"/api/admin/profiles/{ctx['profile_id']}/time-windows", json={"windows": windows})


# ── #55 체크 안 한 요일은 제한 없음 ─────────────────────────────────────


def test_unchecked_days_are_unrestricted_and_checked_days_follow_their_window(profile_ctx):
    """GIVEN 월~금 19~21시로 정한 프로필"""
    ctx = profile_ctx
    weekdays = [{"day_of_week": d, "start_minute": 19 * 60, "end_minute": 21 * 60} for d in range(5)]
    assert _put_windows(ctx, weekdays).status_code == 200
    client = TestClient(ctx["app"])
    page_url = f"/p/{ctx['token']}/api/chapters/{ctx['chapters'][1]['id']}/pages/0"

    def status_at(moment):
        with patch("app.profile_time_restrictions.datetime") as mock_dt:
            mock_dt.now.return_value = moment
            return client.get(page_url).status_code

    """THEN 토·일은 하루 종일 읽을 수 있고, 평일은 19~21시에만 읽을 수 있다"""
    assert status_at(datetime(2026, 1, 10, 3, 0)) == 200  # 토 새벽 3시
    assert status_at(datetime(2026, 1, 11, 23, 30)) == 200  # 일 23:30
    assert status_at(datetime(2026, 1, 5, 20, 0)) == 200  # 월 20시
    assert status_at(datetime(2026, 1, 5, 12, 0)) == 403  # 월 12시


# ── #50 그날 안에서만 ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "window",
    [
        {"day_of_week": 0, "start_minute": 22 * 60, "end_minute": 2 * 60},  # 자정을 넘김
        {"day_of_week": 0, "start_minute": 19 * 60, "end_minute": 19 * 60},  # 시작 = 끝
        {"day_of_week": 0, "start_minute": 0, "end_minute": 24 * 60 + 1},  # 24:00 넘음
        {"day_of_week": 7, "start_minute": 0, "end_minute": 60},  # 없는 요일
        {"day_of_week": 0, "start_minute": "19:00", "end_minute": 60},  # 숫자가 아님
    ],
)
def test_invalid_windows_are_rejected_and_nothing_is_saved(profile_ctx, window):
    """GIVEN 월요일 19~21시가 저장된 프로필"""
    ctx = profile_ctx
    saved = [{"day_of_week": 0, "start_minute": 19 * 60, "end_minute": 21 * 60}]
    _put_windows(ctx, saved)

    """WHEN 그날 안에 들지 않거나 잘못된 시간대를 저장하려 하면"""
    r = _put_windows(ctx, [window])

    """THEN 400과 화면에 보여 줄 문구로 거절하고, 저장된 시간대는 그대로다"""
    assert r.status_code == 400
    assert isinstance(r.json()["detail"], str)
    assert time_restrictions.get_time_windows(ctx["profile_id"]) == saved


def test_window_can_end_at_midnight(profile_ctx):
    """GIVEN 월요일 19:00~24:00(자정)으로 정하면"""
    ctx = profile_ctx
    assert _put_windows(ctx, [{"day_of_week": 0, "start_minute": 19 * 60, "end_minute": 24 * 60}]).status_code == 200

    """THEN 저장되고 23:59까지 읽을 수 있다"""
    assert time_restrictions.is_within_allowed_time(ctx["profile_id"], now=datetime(2026, 1, 5, 23, 59)) is True
    assert time_restrictions.is_within_allowed_time(ctx["profile_id"], now=datetime(2026, 1, 5, 18, 59)) is False


def test_window_saved_by_old_screen_with_end_0000_means_midnight(profile_ctx):
    """GIVEN 예전 화면이 끝 00:00을 0으로 저장한 월요일 19:00~00:00 행(옛 백업 복원 포함)"""
    ctx = profile_ctx
    time_restrictions.import_all(
        [{"profile_id": ctx["profile_id"], "day_of_week": 0, "start_minute": 19 * 60, "end_minute": 0}]
    )

    """THEN 화면 안내대로 그날 자정까지로 읽어서, 월요일 20시에는 읽을 수 있고 12시에는 막힌다"""
    assert time_restrictions.get_time_windows(ctx["profile_id"]) == [
        {"day_of_week": 0, "start_minute": 19 * 60, "end_minute": 24 * 60}
    ]
    assert time_restrictions.is_within_allowed_time(ctx["profile_id"], now=datetime(2026, 1, 5, 20, 0)) is True
    assert time_restrictions.is_within_allowed_time(ctx["profile_id"], now=datetime(2026, 1, 5, 12, 0)) is False


# ── #57 쿠키 없는 요청은 기기로 등록하지 않음 ──────────────────────────────


def test_requests_without_a_device_cookie_do_not_use_up_device_slots(profile_ctx):
    """GIVEN 아직 기기가 등록되지 않은 프로필"""
    ctx = profile_ctx
    token = ctx["token"]

    """WHEN 쿠키를 버리는 클라이언트(링크 미리보기 봇 등)가 화면과 API를 여러 번 요청하면"""
    statuses = []
    for _ in range(3):
        bot = TestClient(ctx["app"])
        bot.cookies.clear()
        page = bot.get(f"/p/{token}/")
        bot2 = TestClient(ctx["app"])
        bot2.cookies.clear()
        statuses.append((page.status_code, bot2.get(f"/p/{token}/api/series").status_code))

    """THEN 화면은 쿠키를 받아 가며 열리지만 API는 막히고, 기기는 하나도 등록되지 않는다"""
    assert statuses == [(200, 403)] * 3
    assert devices.count_devices(ctx["profile_id"]) == 0


def test_cookieless_device_request_is_refused_without_creating_a_request(profile_ctx):
    """GIVEN 기기 2대가 이미 등록된 프로필"""
    ctx = profile_ctx
    for _ in range(2):
        TestClient(ctx["app"]).get(f"/p/{ctx['token']}/api/series")

    """WHEN 쿠키 없는 클라이언트가 기기 승인 요청 API를 바로 부르면"""
    bot = TestClient(ctx["app"])
    bot.cookies.clear()
    r = bot.post(f"/p/{ctx['token']}/api/device/request")

    """THEN 403 needs_cookie로 막히고 승인 요청은 생기지 않는다"""
    assert r.status_code == 403
    assert r.json()["status"] == "needs_cookie"
    assert devices.list_pending_requests(ctx["profile_id"]) == []


def test_browser_is_registered_when_it_comes_back_with_the_issued_cookie(profile_ctx):
    """GIVEN 쿠키 없이 공유 링크 화면을 처음 연 브라우저"""
    ctx = profile_ctx
    browser = TestClient(ctx["app"])
    browser.cookies.clear()
    first = browser.get(f"/p/{ctx['token']}/")
    assert devices.PROFILE_DEVICE_COOKIE_NAME in first.cookies
    assert devices.count_devices(ctx["profile_id"]) == 0

    """WHEN 화면의 스크립트가 받은 쿠키로 API를 부르면"""
    r = browser.get(f"/p/{ctx['token']}/api/series")

    """THEN 그때 기기로 등록되고 정상 응답한다"""
    assert r.status_code == 200
    assert devices.count_devices(ctx["profile_id"]) == 1


def test_cookieless_page_shows_approval_screen_when_device_slots_are_full(profile_ctx):
    """GIVEN 기기 2대가 이미 등록된 프로필"""
    ctx = profile_ctx
    for _ in range(2):
        TestClient(ctx["app"]).get(f"/p/{ctx['token']}/api/series")

    """WHEN 쿠키 없는 새 브라우저가 화면을 열면"""
    newcomer = TestClient(ctx["app"])
    newcomer.cookies.clear()
    r = newcomer.get(f"/p/{ctx['token']}/")

    """THEN 실제 화면 대신 승인 안내가 나오고 등록은 늘지 않는다"""
    assert "승인" in r.text
    assert devices.count_devices(ctx["profile_id"]) == 2


# ── #58 프로필 삭제 ────────────────────────────────────────────────────


def test_deleting_a_profile_removes_its_settings_windows_and_requests(profile_ctx):
    """GIVEN 설정, 접속 시간대, 요청 내역이 있는 프로필"""
    ctx = profile_ctx
    pid = ctx["profile_id"]
    _put_windows(ctx, [{"day_of_week": 0, "start_minute": 60, "end_minute": 120}])
    TestClient(ctx["app"]).put(f"/p/{ctx['token']}/api/settings/sort_mode", json={"value": "title"})
    access_requests.create_request(pid, "다른시리즈")

    """WHEN 관리자가 프로필을 삭제하면"""
    assert ctx["admin"].delete(f"/api/admin/profiles/{pid}").status_code == 200

    """THEN 그 프로필 단위로 저장된 행이 하나도 남지 않는다"""
    with db.db_connection() as conn:
        for table in ("profile_settings", "profile_time_windows", "access_requests", "profile_progress", "profile_devices"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE profile_id = ?", (pid,)).fetchone()[0] == 0, table
