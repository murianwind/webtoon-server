"""
백업 복원(/api/restore)이 전부 적용되거나 아무것도 바뀌지 않는지(원자성)에 대한 회귀 테스트.

예전에는 db, auth, profiles, profile_progress 등 여러 모듈의 import 함수가 각자 연결을 열어 지우고 넣고 커밋했다.
중간에 예외가 나면(항목 형식이 어긋났거나 제약 조건을 어긴 경우) 앞쪽 테이블은 이미 새 값으로 바뀌고 뒤쪽은 옛 값이
남았다. 복원은 기존 데이터를 지우는 동작이라 되돌릴 방법도 없다.

약속:
  1) 백업 내용 때문에 어느 단계에서 실패해도 기존 데이터는 전부 그대로이고 응답은 400이다. 서버 쪽 원인(DB 오류)은 500.
  2) 항목이 JSON 객체가 아니면 DB를 건드리기 전에 422로 거절한다.
  3) 정상 복원은 예전처럼 전부 교체한다.
"""

import pytest

import sqlite3

from app import access_requests, auth, db, profiles


@pytest.fixture
def existing_data(client):
    """복원 전에 이미 있는 데이터: 설정 1건, 기억된 기기 1대, 프로필 1개."""
    auth.init_schema()
    profiles.init_schema()
    db.set_setting("existing_key", "existing")
    device_id = auth.create_remembered_device("기존 기기")
    profile = profiles.create_profile("기존 프로필")
    return {"device_id": device_id, "profile_id": profile["id"]}


def _assert_nothing_changed(existing_data):
    assert db.get_setting("existing_key") == "existing"
    assert db.get_setting("restored_key") is None
    assert [d["device_id"] for d in auth.list_remembered_devices()] == [existing_data["device_id"]]
    assert [p["id"] for p in profiles.list_profiles()] == [existing_data["profile_id"]]


def test_a_failure_in_a_later_table_leaves_everything_unchanged(client, existing_data):
    """GIVEN 앞쪽 테이블(설정, 기기)은 정상이고 뒤쪽 테이블(프로필)에서 제약 조건을 어기는 백업(같은 토큰 두 개)"""
    payload = {
        "version": 3,
        "progress": [],
        "app_settings": [{"key": "restored_key", "value": "v"}],
        "remembered_devices": [],
        "profiles": [
            {"id": "p1", "name": "가", "token": "same-token", "created_at": "2026-01-01"},
            {"id": "p2", "name": "나", "token": "same-token", "created_at": "2026-01-01"},
        ],
    }

    """WHEN 복원하면"""
    response = client.post("/api/restore", json=payload)

    """THEN 서버 오류가 아니라 400으로 답하고, 앞쪽 테이블까지 포함해 기존 데이터가 전부 그대로다"""
    assert response.status_code == 400
    _assert_nothing_changed(existing_data)


def test_entries_that_are_not_json_objects_are_rejected_before_anything_changes(client, existing_data):
    """GIVEN 앞쪽 테이블은 정상이고 뒤쪽 항목이 객체가 아닌 백업(예: 숫자)"""
    payload = {
        "version": 3,
        "progress": [],
        "app_settings": [{"key": "restored_key", "value": "v"}],
        "remembered_devices": [5],
    }

    """WHEN 복원하면"""
    response = client.post("/api/restore", json=payload)

    """THEN DB를 건드리기 전에 422로 거절한다"""
    assert response.status_code == 422
    _assert_nothing_changed(existing_data)


def test_a_wrongly_typed_value_is_a_400_and_changes_nothing(client, existing_data):
    """GIVEN 숫자여야 할 값이 문자열인 진행률 항목"""
    payload = {
        "version": 3,
        "app_settings": [{"key": "restored_key", "value": "v"}],
        "progress": [{"series_id": "s", "chapter_id": "c", "chapter_index": "숫자아님"}],
    }

    """WHEN 복원하면"""
    response = client.post("/api/restore", json=payload)

    """THEN 서버 오류가 아니라 400이고 기존 데이터는 그대로다"""
    assert response.status_code == 400
    _assert_nothing_changed(existing_data)


def test_a_valid_restore_still_replaces_everything(client, existing_data):
    """GIVEN 정상 백업"""
    payload = {
        "version": 3,
        "progress": [],
        "app_settings": [{"key": "restored_key", "value": "v"}],
        "remembered_devices": [],
        "profiles": [{"id": "p9", "name": "복원된 프로필", "token": "tok-9", "created_at": "2026-01-01"}],
    }

    """WHEN 복원하면"""
    response = client.post("/api/restore", json=payload)

    """THEN 예전처럼 기존 내용이 백업 내용으로 통째로 교체된다"""
    assert response.status_code == 200
    assert db.get_setting("restored_key") == "v"
    assert db.get_setting("existing_key") is None
    assert auth.list_remembered_devices() == []
    assert [p["name"] for p in profiles.list_profiles()] == ["복원된 프로필"]


def test_a_failure_in_the_last_table_leaves_earlier_tables_unchanged(client, existing_data):
    """GIVEN 앞쪽 테이블은 모두 정상이고 마지막 단계(요청 내역)에서 기본키가 겹치는 백업"""
    payload = {
        "version": 3,
        "progress": [],
        "app_settings": [{"key": "restored_key", "value": "v"}],
        "profiles": [{"id": "p1", "name": "가", "token": "t1", "created_at": "2026-01-01"}],
        "access_requests": [
            {"profile_id": "p1", "series_id": "s", "status": "pending", "requested_at": "2026-01-01"},
            {"profile_id": "p1", "series_id": "s", "status": "pending", "requested_at": "2026-01-02"},
        ],
    }

    """WHEN 복원하면"""
    response = client.post("/api/restore", json=payload)

    """THEN 400이고 앞서 처리된 설정/프로필까지 그대로다"""
    assert response.status_code == 400
    _assert_nothing_changed(existing_data)


def test_a_server_side_database_error_is_not_reported_as_a_bad_backup(client, existing_data, monkeypatch):
    """GIVEN 백업은 올바른데 복원 중 DB가 잠기는 등 서버 쪽 오류가 나는 상황"""
    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(access_requests, "import_all", locked)

    """WHEN 복원하면"""
    with pytest.raises(sqlite3.OperationalError):
        client.post(
            "/api/restore",
            json={"version": 3, "progress": [], "app_settings": [{"key": "restored_key", "value": "v"}], "access_requests": []},
        )

    """THEN 입력 오류(400)로 둔갑하지 않고 서버 오류로 전파되며, 기존 데이터는 그대로다"""
    _assert_nothing_changed(existing_data)
