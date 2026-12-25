"""
공유 프로필 화면을 "홈 화면에 추가"해 만든 웹앱이 그 프로필로 열리는지 검증한다.

약속:
  1) 공유 프로필의 화면(목록·리더)은 그 프로필 전용 manifest를 가리킨다.
  2) 그 manifest의 시작 주소와 범위는 /p/<토큰>/ 이다(관리자 루트 "/"가 아니다).
  3) manifest는 기기 2대 제한에 걸려도 받을 수 있고, manifest를 받는 것만으로 기기 칸을 쓰지 않는다.
  4) 관리자 화면과 관리자 manifest는 그대로다.
"""

import importlib

import pytest
from fastapi.testclient import TestClient

from app import auth, profile_devices as devices, profiles


@pytest.fixture
def pwa_setup(library, monkeypatch):
    import app.main as main_module

    monkeypatch.setenv("PROFILES_ENABLED", "true")
    importlib.reload(main_module)
    auth.init_schema()
    profiles.init_schema()
    devices.init_schema()
    created = profiles.create_profile("딸")

    with TestClient(main_module.app) as admin:
        admin.post("/api/auth/login", json={"password": auth.ensure_admin_password_exists()})
        yield {"app": main_module.app, "admin": admin, "token": created["token"], "profile_id": created["id"]}

    monkeypatch.delenv("PROFILES_ENABLED", raising=False)
    importlib.reload(main_module)


@pytest.mark.parametrize("screen", ["/", "", "/index.html", "/reader.html"])
def test_profile_pages_point_at_the_profile_manifest(pwa_setup, screen):
    """GIVEN 공유 프로필 링크"""
    token = pwa_setup["token"]

    """WHEN 화면을 열면(관리자 화면이 보여 주는 공유 링크는 끝 슬래시가 없는 /p/<토큰> 형태다)"""
    r = TestClient(pwa_setup["app"]).get(f"/p/{token}{screen}")

    """THEN 관리자 manifest가 아니라 그 프로필의 manifest를 가리키고, 캐시되지 않는다"""
    assert r.status_code == 200
    assert f'<link rel="manifest" href="/p/{token}/manifest.json">' in r.text
    assert 'href="/manifest.json"' not in r.text
    assert r.headers["cache-control"] == "no-store"


def test_profile_manifest_starts_inside_the_profile(pwa_setup):
    """GIVEN 공유 프로필 링크"""
    token = pwa_setup["token"]

    """WHEN 그 프로필의 manifest를 받으면"""
    r = TestClient(pwa_setup["app"]).get(f"/p/{token}/manifest.json")

    """THEN 홈 화면 웹앱이 프로필 화면에서 시작하고, 아이콘 등 나머지는 관리자 manifest와 같다"""
    admin_manifest = pwa_setup["admin"].get("/manifest.json").json()
    profile_manifest = r.json()
    assert profile_manifest["start_url"] == profile_manifest["scope"] == profile_manifest["id"] == f"/p/{token}/"
    assert profile_manifest["icons"] == admin_manifest["icons"]
    assert profile_manifest["display"] == "standalone"
    assert r.headers["content-type"].startswith("application/manifest+json")


def test_manifest_needs_no_device_slot(pwa_setup):
    """GIVEN 이미 기기 2대가 등록된 프로필"""
    token, profile_id = pwa_setup["token"], pwa_setup["profile_id"]
    devices.register_device(profile_id, "first", "a")
    devices.register_device(profile_id, "second", "b")

    """WHEN 쿠키 없이 manifest를 요청하면(브라우저는 manifest를 쿠키 없이 받는다)"""
    r = TestClient(pwa_setup["app"]).get(f"/p/{token}/manifest.json")

    """THEN 승인 대기 화면이 아니라 manifest가 내려오고, 기기 쿠키도 새로 심지 않는다"""
    assert r.status_code == 200
    assert r.json()["start_url"] == f"/p/{token}/"
    assert "set-cookie" not in r.headers
    assert devices.count_devices(profile_id) == 2


def test_admin_screen_and_manifest_are_unchanged(pwa_setup):
    """THEN 관리자 화면은 계속 루트 manifest를 쓰고, 그 시작 주소는 "/"다"""
    admin = pwa_setup["admin"]
    assert '<link rel="manifest" href="/manifest.json">' in admin.get("/").text
    assert admin.get("/manifest.json").json()["start_url"] == "/"


def test_unknown_token_gets_no_manifest(pwa_setup):
    """GIVEN 없는(또는 재발급으로 폐기된) 토큰 / THEN manifest도 404"""
    assert TestClient(pwa_setup["app"]).get("/p/no-such-token/manifest.json").status_code == 404
