"""
"둘러보기" + "보여주세요" 요청 제출 흐름 통합 테스트.
"""

import importlib

import pytest
from fastapi.testclient import TestClient

from app import access_requests, auth, profiles
from conftest import make_chapter_zip
import app.main as main_module


@pytest.fixture
def browse_setup(library, monkeypatch):
    """네이버(연령정보 없음) 시리즈 하나를 스캔해두고, 프로필의 둘러보기 필터에
    "네이버 + 정보없음"을 포함시켜서, 그 시리즈가 둘러보기에 뜨는 상태로 만든다."""
    import app.main as main_module

    monkeypatch.setenv("PROFILES_ENABLED", "true")
    importlib.reload(main_module)

    make_chapter_zip(str(library / "naver" / "둘러보기대상" / "001.zip"))

    profiles.init_schema()
    created = profiles.create_profile("딸")
    profiles.set_browse_filters(created["id"], [("naver", profiles.NO_AGE_RATING)])

    auth.init_schema()

    with TestClient(main_module.app) as admin_client:
        # TestClient(=startup 이벤트)를 연 뒤 한 번 더 호출해서 "지금부터 유효한"
        # 비밀번호를 확정해둔다(서버가 매번 새로 만드는 정책이라 반드시 이 순서여야 함).
        password = auth.ensure_admin_password_exists()
        admin_client.post("/api/auth/login", json={"password": password})
        admin_client.post("/api/rescan")
        series_id = next(s["id"] for s in admin_client.get("/api/series").json() if s["title"] == "둘러보기대상")

        profile_client = TestClient(main_module.app)
        yield {
            "admin": admin_client,
            "profile": profile_client,
            "profile_id": created["id"],
            "token": created["token"],
            "series_id": series_id,
        }

    monkeypatch.delenv("PROFILES_ENABLED", raising=False)
    importlib.reload(main_module)


def test_matching_series_appears_in_browse(browse_setup):
    """GIVEN 연령 필터를 통과하는(정보없음 포함) 시리즈가 있을 때"""
    """WHEN 그 프로필로 둘러보기를 조회하면"""
    r = browse_setup["profile"].get(f"/p/{browse_setup['token']}/api/browse")

    """THEN 그 시리즈가 표지/제목만 담겨서 나오고, 아직 요청 전이라 request_status는 None"""
    items = r.json()
    assert len(items) == 1
    assert items[0]["title"] == "둘러보기대상"
    assert items[0]["request_status"] is None
    assert "chapters" not in items[0]  # 회차 정보는 절대 노출 안 됨


def test_allowed_series_disappears_from_browse(browse_setup):
    """GIVEN 둘러보기에 뜨는 시리즈가 있을 때"""
    """WHEN 관리자가 그 시리즈를 허용 목록에 추가하면"""
    profiles.set_allowed_series(browse_setup["profile_id"], [browse_setup["series_id"]])

    """THEN 더 이상 둘러보기에 안 뜬다(이제 "내 웹툰"에 있어야 하므로)"""
    r = browse_setup["profile"].get(f"/p/{browse_setup['token']}/api/browse")
    assert r.json() == []


def _browse(setup):
    return setup["profile"].get(f"/p/{setup['token']}/api/browse").json()


def _request(setup):
    return setup["profile"].post(f"/p/{setup['token']}/api/browse/{setup['series_id']}/request")


def _decide(setup, decision):
    return setup["admin"].post(f"/api/admin/profiles/{setup['profile_id']}/requests/{setup['series_id']}/{decision}")


def test_rejected_request_can_be_made_again(browse_setup):
    """GIVEN "보여주세요"를 눌러 대기 중인 상태"""
    assert _request(browse_setup).status_code == 200
    assert _browse(browse_setup)[0]["request_status"] == "pending"

    """WHEN 관리자가 거부하면"""
    assert _decide(browse_setup, "reject").status_code == 200

    """THEN 처음처럼 요청할 수 있는 상태로 돌아가고, 다시 요청하면 대기 중이 된다"""
    assert _browse(browse_setup)[0]["request_status"] is None
    assert _request(browse_setup).status_code == 200
    assert _browse(browse_setup)[0]["request_status"] == "pending"


def test_blocked_request_disappears_from_browse(browse_setup):
    """GIVEN "보여주세요"를 눌러 대기 중인 상태"""
    token, series_id = browse_setup["token"], browse_setup["series_id"]
    _request(browse_setup)

    """WHEN 관리자가 차단하면"""
    assert _decide(browse_setup, "block").status_code == 200

    """THEN 둘러보기에 나오지 않고, 대기 요청도 사라진다"""
    assert _browse(browse_setup) == []
    assert browse_setup["admin"].get(f"/api/admin/profiles/{browse_setup['profile_id']}/requests").json() == []

    """AND 주소를 알아도 표지·정보를 볼 수 없고 다시 요청할 수도 없다"""
    assert browse_setup["profile"].get(f"/p/{token}/api/series/{series_id}/cover").status_code == 403
    assert browse_setup["profile"].get(f"/p/{token}/api/series/{series_id}/info").status_code == 403
    assert _request(browse_setup).status_code == 404


def test_blocking_an_allowed_series_removes_it_and_saving_allowed_does_not_bring_it_back(browse_setup):
    """GIVEN 이미 허용한 시리즈"""
    admin, profile_id, series_id = browse_setup["admin"], browse_setup["profile_id"], browse_setup["series_id"]
    profiles.set_allowed_series(profile_id, [series_id])

    """WHEN 차단하면"""
    _decide(browse_setup, "block")

    """THEN 허용 목록에서 빠지고 "내 웹툰"에서도 안 보인다"""
    assert profiles.get_allowed_series_ids(profile_id) == set()
    assert browse_setup["profile"].get(f"/p/{browse_setup['token']}/api/series").json() == []

    """AND 차단된 시리즈를 허용 목록에 담아 저장해도 허용되지 않는다(차단이 우선)"""
    admin.put(f"/api/admin/profiles/{profile_id}/allowed-series", json={"series_ids": [series_id]})
    assert profiles.get_allowed_series_ids(profile_id) == set()


def test_admin_can_read_the_blocked_list_and_mixed_save_keeps_only_unblocked(browse_setup):
    """GIVEN 차단한 시리즈 하나"""
    admin, profile_id, series_id = browse_setup["admin"], browse_setup["profile_id"], browse_setup["series_id"]
    _decide(browse_setup, "block")
    assert admin.get(f"/api/admin/profiles/{profile_id}/blocked-series").json() == [series_id]

    """WHEN 차단한 것과 아닌 것을 함께 허용 목록으로 저장하면"""
    admin.put(f"/api/admin/profiles/{profile_id}/allowed-series", json={"series_ids": [series_id, "other"]})

    """THEN 아닌 것만 허용되고 차단은 유지된다"""
    assert profiles.get_allowed_series_ids(profile_id) == {"other"}
    assert profiles.get_blocked_series_ids(profile_id) == {series_id}


def test_server_start_moves_old_rejected_records(browse_setup):
    """GIVEN DB에 예전 "거부됨" 기록이 있는 상태"""
    profile_id, series_id = browse_setup["profile_id"], browse_setup["series_id"]
    access_requests.import_all(
        [{"profile_id": profile_id, "series_id": series_id, "status": "rejected", "requested_at": "t"}]
    )

    """WHEN 서버가 시작되면"""
    with TestClient(main_module.app):
        pass

    """THEN 차단 목록으로 옮겨지고 기록은 지워진다"""
    assert profiles.get_blocked_series_ids(profile_id) == {series_id}
    assert access_requests.list_requests_for_profile(profile_id) == []


def test_saving_the_blocked_list_hides_series_and_clears_allow_and_request(browse_setup):
    """GIVEN 대기 요청이 있는 시리즈와 이미 허용한 시리즈"""
    admin, profile_id, series_id = browse_setup["admin"], browse_setup["profile_id"], browse_setup["series_id"]
    url = f"/api/admin/profiles/{profile_id}/blocked-series"
    _request(browse_setup)
    profiles.set_allowed_series(profile_id, ["other"])

    """WHEN 둘 다 차단 목록으로 저장하면"""
    assert admin.put(url, json={"series_ids": [series_id, "other"]}).status_code == 200

    """THEN 둘러보기에서 숨고 허용과 대기 요청이 정리된다"""
    assert _browse(browse_setup) == []
    assert profiles.get_allowed_series_ids(profile_id) == set()
    assert access_requests.list_requests_for_profile(profile_id) == []

    """AND 빈 목록으로 저장하면 다시 둘러보기에 나오고, 허용은 되살아나지 않는다"""
    admin.put(url, json={"series_ids": []})
    assert _browse(browse_setup)[0]["request_status"] is None
    assert profiles.get_allowed_series_ids(profile_id) == set()


def test_blocked_series_survives_backup_and_restore(browse_setup):
    """GIVEN 차단한 시리즈가 있는 상태의 백업"""
    admin, profile_id = browse_setup["admin"], browse_setup["profile_id"]
    _decide(browse_setup, "block")
    backup = admin.get("/api/backup").json()

    """WHEN 그 백업을 복원하면"""
    assert admin.post("/api/restore", json=backup).status_code == 200

    """THEN 차단이 그대로 유지된다"""
    assert profiles.get_blocked_series_ids(profile_id) == {browse_setup["series_id"]}


def test_old_backup_with_rejected_request_restores_as_blocked(browse_setup):
    """GIVEN 예전 방식("거부됨" 기록)만 들어 있는 백업"""
    admin, profile_id, series_id = browse_setup["admin"], browse_setup["profile_id"], browse_setup["series_id"]
    backup = admin.get("/api/backup").json()
    del backup["profile_blocked_series"]
    backup["access_requests"] = [
        {"profile_id": profile_id, "series_id": series_id, "status": "rejected", "requested_at": "2026-01-01T00:00:00+00:00"}
    ]

    """WHEN 복원하면"""
    assert admin.post("/api/restore", json=backup).status_code == 200

    """THEN 차단 시리즈로 옮겨지고 거부 기록은 남지 않는다"""
    assert profiles.get_blocked_series_ids(profile_id) == {series_id}
    assert access_requests.list_requests_for_profile(profile_id) == []


def test_browse_is_not_available_for_admin(browse_setup):
    """GIVEN 관리자(프로필 없이) 상태일 때"""
    """WHEN 둘러보기 API를 호출하면"""
    r = browse_setup["admin"].get("/api/browse")

    """THEN 애초에 개념이 없으므로 404"""
    assert r.status_code == 404
