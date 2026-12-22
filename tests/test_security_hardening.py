"""
보안 점검(2026-12-22) 항목의 재현 테스트:
- 접속 가능 시간대 밖에서 진행률·읽음 상태를 바꿔 이어보기 포인터를 옮기면 원하는 회차를 읽을 수 있었다
- 둘러보기 연령 필터에 안 걸리는 시리즈도 ID만 알면 요청할 수 있었고, 같은 요청을 반복하면 알림이 매번 나갔다
- 기기 승인 요청을 반복하면 알림이 매번 나가고, 쿠키를 바꿔 가며 보내면 대기 요청이 끝없이 쌓였다
- 인증을 거친 커버·페이지 이미지에 Cache-Control: public이 붙었다
(화면 쪽 이스케이프는 tests/e2e/test_markup_escaping.py)
"""

import importlib
from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app import access_requests, auth, profile_devices as devices, profile_time_restrictions as time_restrictions, profiles
from conftest import make_chapter_zip

# 2026-01-05는 월요일. 월요일 18~21시만 허용한 프로필에서 월요일 12:00은 "체크한 요일의 허용 시간 밖"이다.
MONDAY_NOON = datetime(2026, 1, 5, 12, 0)
MONDAY_EVENING = datetime(2026, 1, 5, 19, 0)


@pytest.fixture
def profiles_app(library, monkeypatch):
    import app.main as main_module

    monkeypatch.setenv("PROFILES_ENABLED", "true")
    importlib.reload(main_module)
    yield main_module
    monkeypatch.delenv("PROFILES_ENABLED", raising=False)
    importlib.reload(main_module)


@pytest.fixture
def restricted_profile(profiles_app, library):
    """회차 3개짜리 시리즈를 허용하고 월요일 18~21시만 읽을 수 있는 프로필. 1화를 읽던 중이다."""
    for name in ("001.zip", "002.zip", "003.zip"):
        make_chapter_zip(str(library / "naver" / "시간제한웹툰" / name))

    auth.init_schema()
    profiles.init_schema()
    time_restrictions.init_schema()
    created = profiles.create_profile("딸")

    with TestClient(profiles_app.app) as admin:
        admin.post("/api/auth/login", json={"password": auth.ensure_admin_password_exists()})
        admin.post("/api/rescan")
        series_id = admin.get("/api/series").json()[0]["id"]
        admin.put(f"/api/admin/profiles/{created['id']}/allowed-series", json={"series_ids": [series_id]})
        admin.put(
            f"/api/admin/profiles/{created['id']}/time-windows",
            json={"windows": [{"day_of_week": 0, "start_minute": 18 * 60, "end_minute": 21 * 60}]},
        )
        chapters = admin.get(f"/api/series/{series_id}/chapters").json()["chapters"]

        client = TestClient(profiles_app.app)
        base = f"/p/{created['token']}/api"
        with patch("app.profile_time_restrictions.datetime") as mock_dt:
            mock_dt.now.return_value = MONDAY_EVENING
            assert client.put(f"{base}/series/{series_id}/progress", json={"chapter_id": chapters[0]["id"], "page_index": 1}).status_code == 200
        yield {"client": client, "base": base, "series_id": series_id, "chapters": chapters, "profile_id": created["id"]}


def _outside_window():
    mock = patch("app.profile_time_restrictions.datetime")
    mock_dt = mock.start()
    mock_dt.now.return_value = MONDAY_NOON
    return mock


def _assert_time_blocked(response):
    assert response.status_code == 403
    assert response.json()["detail"]["reason"] == "outside_allowed_reading_time"


def test_progress_cannot_move_pointer_to_another_chapter_outside_window(restricted_profile):
    ctx = restricted_profile
    client, base, sid, chapters = ctx["client"], ctx["base"], ctx["series_id"], ctx["chapters"]
    mock = _outside_window()
    try:
        """GIVEN 허용 시간 밖이고 1화를 읽던 중일 때"""
        """WHEN 진행률 저장으로 3화를 가리키게 하려 하면"""
        r = client.put(f"{base}/series/{sid}/progress", json={"chapter_id": chapters[2]["id"], "page_index": 0})

        """THEN 시간 제한 403으로 거부되고 3화 페이지도 여전히 막혀 있다"""
        _assert_time_blocked(r)
        _assert_time_blocked(client.get(f"{base}/chapters/{chapters[2]['id']}/pages/0"))

        """AND 지금 읽던 1화의 진행률 저장은 그대로 된다(읽던 회차는 끝까지 볼 수 있어야 하므로)"""
        assert client.put(f"{base}/series/{sid}/progress", json={"chapter_id": chapters[0]["id"], "page_index": 2}).status_code == 200
        assert client.get(f"{base}/chapters/{chapters[0]['id']}/pages/0").status_code == 200
    finally:
        mock.stop()


def test_read_state_changes_that_move_pointer_are_blocked_outside_window(restricted_profile):
    ctx = restricted_profile
    client, base, sid, chapters = ctx["client"], ctx["base"], ctx["series_id"], ctx["chapters"]
    mock = _outside_window()
    try:
        """GIVEN 허용 시간 밖일 때"""
        """WHEN 전체 읽음, 다른 회차 읽음, 회차 하나 읽음 전환으로 포인터를 옮기려 하면"""
        responses = [
            client.put(f"{base}/series/{sid}/read-state", json={"scope": "all", "read": True}),
            client.put(f"{base}/series/{sid}/read-state", json={"scope": "chapter", "read": True, "chapter_id": chapters[1]["id"]}),
            client.put(f"{base}/series/{sid}/read-state", json={"scope": "chapter", "read": False, "chapter_id": chapters[0]["id"]}),
            client.post(f"{base}/series/{sid}/chapters/{chapters[2]['id']}/toggle-read"),
        ]

        """THEN 모두 시간 제한 403이고, 이어보기는 여전히 1화다"""
        for r in responses:
            _assert_time_blocked(r)
        assert client.get(f"{base}/series/{sid}/continue").json()["chapter_id"] == chapters[0]["id"]

        """AND 지금 읽던 1화 자체를 읽음으로 바꾸는 것은 된다(포인터가 1화에 머문다)"""
        assert client.post(f"{base}/series/{sid}/chapters/{chapters[0]['id']}/toggle-read").status_code == 200
    finally:
        mock.stop()


def test_read_state_changes_are_free_inside_window(restricted_profile):
    ctx = restricted_profile
    client, base, sid, chapters = ctx["client"], ctx["base"], ctx["series_id"], ctx["chapters"]
    with patch("app.profile_time_restrictions.datetime") as mock_dt:
        mock_dt.now.return_value = MONDAY_EVENING
        """GIVEN 허용 시간 안일 때 WHEN 다른 회차로 진행률을 옮기고 전체 읽음을 하면 THEN 막지 않는다"""
        assert client.put(f"{base}/series/{sid}/progress", json={"chapter_id": chapters[2]["id"], "page_index": 0}).status_code == 200
        assert client.put(f"{base}/series/{sid}/read-state", json={"scope": "all", "read": True}).status_code == 200


@pytest.fixture
def browse_profile(profiles_app, library):
    """네이버 시리즈 2개. 프로필은 아무것도 허용 안 됐고, 둘러보기 필터는 비어 있다(둘러보기에 아무것도 안 보임)."""
    make_chapter_zip(str(library / "naver" / "보이는웹툰" / "001.zip"))
    make_chapter_zip(str(library / "kakao" / "숨은웹툰" / "001.zip"))
    (library / "kakao" / "숨은웹툰" / "info.xml").write_text("<ComicInfo><AgeRating>19세</AgeRating></ComicInfo>", encoding="utf-8")

    auth.init_schema()
    profiles.init_schema()
    access_requests.init_schema()
    created = profiles.create_profile("딸")
    profiles.set_browse_filters(created["id"], [("naver", profiles.NO_AGE_RATING)])

    with TestClient(profiles_app.app) as admin:
        admin.post("/api/auth/login", json={"password": auth.ensure_admin_password_exists()})
        admin.post("/api/rescan")
        ids = {s["title"]: s["id"] for s in admin.get("/api/series").json()}
        yield {"client": TestClient(profiles_app.app), "base": f"/p/{created['token']}/api", "ids": ids, "profile_id": created["id"]}


def test_request_for_series_outside_browse_filters_is_rejected(browse_profile):
    ctx = browse_profile
    with patch("app.discord_notify.send", new_callable=AsyncMock) as send:
        """GIVEN 둘러보기 필터(네이버·정보없음)에 안 걸리는 19세 시리즈의 ID를 알 때"""
        """WHEN 그 시리즈를 요청하면"""
        r = ctx["client"].post(f"{ctx['base']}/browse/{ctx['ids']['숨은웹툰']}/request")

        """THEN 없는 시리즈처럼 404이고, 요청도 알림도 생기지 않는다"""
        assert r.status_code == 404
        assert access_requests.get_request_status(ctx["profile_id"], ctx["ids"]["숨은웹툰"]) is None
        send.assert_not_called()


def test_repeating_a_pending_request_does_not_notify_again(browse_profile):
    ctx = browse_profile
    url = f"{ctx['base']}/browse/{ctx['ids']['보이는웹툰']}/request"
    with patch("app.discord_notify.send", new_callable=AsyncMock) as send:
        """GIVEN 둘러보기에 보이는 시리즈를 한 번 요청했을 때"""
        assert ctx["client"].post(url).status_code == 200

        """WHEN 같은 요청을 두 번 더 보내면"""
        ctx["client"].post(url)
        ctx["client"].post(url)

        """THEN 알림은 처음 한 번만 나간다"""
        assert send.call_count == 1


@pytest.fixture
def full_profile(profiles_app, library):
    """기기 2대가 이미 등록되어 3번째부터 승인이 필요한 프로필."""
    make_chapter_zip(str(library / "naver" / "기기테스트웹툰" / "001.zip"))
    auth.init_schema()
    profiles.init_schema()
    devices.init_schema()
    created = profiles.create_profile("딸")
    with TestClient(profiles_app.app):
        token = created["token"]
        TestClient(profiles_app.app).get(f"/p/{token}/api/series")
        TestClient(profiles_app.app).get(f"/p/{token}/api/series")
        yield {"app": profiles_app.app, "token": token, "profile_id": created["id"]}


def test_repeated_device_request_from_same_device_notifies_once(full_profile):
    device = TestClient(full_profile["app"])
    url = f"/p/{full_profile['token']}/api/device/request"
    with patch("app.discord_notify.send", new_callable=AsyncMock) as send:
        """GIVEN 승인이 필요한 새 기기가 WHEN 승인 요청을 세 번 보내면"""
        for _ in range(3):
            assert device.post(url).status_code == 200

        """THEN 대기 요청은 하나이고 알림도 한 번만 나간다"""
        assert len(devices.list_pending_requests(full_profile["profile_id"])) == 1
        assert send.call_count == 1


def test_pending_device_requests_are_capped_per_profile(full_profile):
    url = f"/p/{full_profile['token']}/api/device/request"
    with patch("app.discord_notify.send", new_callable=AsyncMock) as send:
        """GIVEN 쿠키 없는 새 클라이언트가 매번 다른 기기로 요청할 때"""
        """WHEN 상한보다 많이 요청하면"""
        statuses = [TestClient(full_profile["app"]).post(url).status_code for _ in range(devices.MAX_PENDING_DEVICE_REQUESTS_PER_PROFILE + 3)]

        """THEN 상한까지만 대기 요청이 생기고 그 뒤는 429, 알림도 상한만큼만 나간다"""
        limit = devices.MAX_PENDING_DEVICE_REQUESTS_PER_PROFILE
        assert statuses[:limit] == [200] * limit
        assert statuses[limit:] == [429] * 3
        assert len(devices.list_pending_requests(full_profile["profile_id"])) == limit
        assert send.call_count == limit


def test_authenticated_images_are_not_publicly_cacheable(client, library):
    """GIVEN 시리즈 하나가 스캔돼 있을 때"""
    make_chapter_zip(str(library / "naver" / "캐시웹툰" / "001.zip"))
    client.post("/api/rescan")
    series = client.get("/api/series").json()[0]
    chapter_id = client.get(f"/api/series/{series['id']}/chapters").json()["chapters"][0]["id"]

    """WHEN 커버와 회차 페이지를 받으면"""
    responses = [client.get(series["cover_url"]), client.get(f"/api/chapters/{chapter_id}/pages/0")]

    """THEN 브라우저 캐시만 허용하고(private) 공유 캐시는 저장하지 않게 한다"""
    for r in responses:
        assert r.status_code == 200
        assert r.headers["cache-control"] == "private, max-age=604800"
