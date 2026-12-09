"""
백업 파일에 관리자 로그인 세션(기억된 기기 ID)이 기본으로 들어가지 않는지 확인하는 회귀 테스트.

기기 ID는 곧 관리자 로그인 세션 쿠키 값이라, 백업 파일을 가진 사람이 그 값을 쿠키에 넣으면 비밀번호 없이 관리자가 된다.
그래서 기본 백업에서는 빼고, 복원할 때 백업에 그 항목이 없으면 현재 로그인 기기들을 그대로 둔다(지우면 복원한 관리자가
바로 로그아웃된다). 프로필 공유 링크 토큰은 링크 복원을 위해 계속 포함하고, 화면과 README에서 경고한다.
"""

from pathlib import Path

from test_backup_includes_profiles import admin_client_with_profile_data  # noqa: F401  (fixture 재사용)

from app import auth

ROOT = Path(__file__).resolve().parent.parent


def test_default_backup_has_no_admin_sessions(admin_client_with_profile_data):
    """GIVEN 관리자가 로그인해 기억된 기기가 있는 상태에서"""
    client = admin_client_with_profile_data["client"]
    assert auth.list_remembered_devices()

    """WHEN 기본 백업을 받으면"""
    backup = client.get("/api/backup").json()

    """THEN 관리자 세션(기기 ID)은 들어 있지 않고, 프로필 공유 링크 토큰은 그대로 들어 있다"""
    assert "remembered_devices" not in backup
    assert backup["profiles"][0]["token"] == admin_client_with_profile_data["original_token"]


def test_backup_can_opt_in_to_admin_sessions(admin_client_with_profile_data):
    """GIVEN 로그인한 관리자가 기기 세션까지 옮기고 싶을 때"""
    client = admin_client_with_profile_data["client"]

    """WHEN include_sessions=true로 백업을 받으면"""
    backup = client.get("/api/backup", params={"include_sessions": "true"}).json()

    """THEN 기억된 기기가 포함된다"""
    assert len(backup["remembered_devices"]) >= 1


def test_restoring_a_backup_without_sessions_keeps_current_devices(admin_client_with_profile_data):
    """GIVEN 기본 백업을 받아 둔 뒤, 그 사이 다른 기기가 하나 더 로그인한 상태"""
    client = admin_client_with_profile_data["client"]
    backup = client.get("/api/backup").json()
    extra_device = auth.create_remembered_device("새 기기")
    before = {d["device_id"] for d in auth.list_remembered_devices()}
    assert extra_device in before

    """WHEN 그 백업으로 복원하면"""
    response = client.post("/api/restore", json=backup)

    """THEN 성공하고, 현재 로그인된 기기들은 하나도 지워지지 않으며 그대로 로그인되어 있다"""
    assert response.status_code == 200
    assert response.json()["remembered_devices_count"] == 0
    assert {d["device_id"] for d in auth.list_remembered_devices()} == before
    assert client.get("/api/series").status_code == 200


def test_restoring_a_backup_with_sessions_replaces_devices(admin_client_with_profile_data):
    """GIVEN 기기 세션을 포함한 백업(옛 백업 파일 포함)을 받아 둔 뒤, 기기가 하나 더 생긴 상태"""
    client = admin_client_with_profile_data["client"]
    backup = client.get("/api/backup", params={"include_sessions": "true"}).json()
    saved = {d["device_id"] for d in backup["remembered_devices"]}
    auth.create_remembered_device("나중에 생긴 기기")

    """WHEN 복원하면"""
    response = client.post("/api/restore", json=backup)

    """THEN 백업에 있던 기기로 교체된다(기존 동작 유지)"""
    assert response.status_code == 200
    assert {d["device_id"] for d in auth.list_remembered_devices()} == saved


def test_restoring_with_null_sessions_keeps_devices_but_empty_list_clears_them(admin_client_with_profile_data):
    """GIVEN 기억된 기기가 있는 상태와 백업 JSON"""
    client = admin_client_with_profile_data["client"]
    before = {d["device_id"] for d in auth.list_remembered_devices()}
    backup = client.get("/api/backup").json()

    """WHEN remembered_devices가 null인 백업을 복원하면 THEN 기기는 유지되고 복원 건수는 0이다"""
    response = client.post("/api/restore", json={**backup, "remembered_devices": None})
    assert response.status_code == 200
    assert response.json()["remembered_devices_count"] == 0
    assert {d["device_id"] for d in auth.list_remembered_devices()} == before

    """WHEN 빈 목록([])으로 직접 적은 백업을 복원하면 THEN 기존 기기가 모두 지워진다(의도된 교체 동작)"""
    response = client.post("/api/restore", json={**backup, "remembered_devices": []})
    assert response.status_code == 200
    assert auth.list_remembered_devices() == []


def test_include_sessions_query_is_validated(admin_client_with_profile_data):
    """GIVEN 로그인한 관리자"""
    client = admin_client_with_profile_data["client"]

    """THEN include_sessions=false는 세션을 빼고, 불리언이 아닌 값은 422로 거절한다"""
    assert "remembered_devices" not in client.get("/api/backup", params={"include_sessions": "false"}).json()
    assert client.get("/api/backup", params={"include_sessions": "abc"}).status_code == 422


def test_settings_panel_and_readme_warn_about_profile_tokens():
    """GIVEN 백업 화면과 README"""
    page = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    """THEN 백업 파일에 프로필 공유 링크 토큰이 들어 있어 보관에 주의해야 한다는 경고가 둘 다 있다"""
    assert "공유 링크 토큰" in page and "안전하게 보관" in page
    assert "공유 링크 토큰" in readme and "안전하게 보관" in readme
