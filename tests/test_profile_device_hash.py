"""
프로필 기기 ID를 DB와 백업에 해시로만 저장하는지 확인하는 회귀 테스트.

기기 ID는 브라우저 쿠키 값이라, 원본이 백업 파일에 있으면 파일을 가진 사람이 쿠키에 넣어 "기기 승인" 단계를 통과할 수
있다. 그래서 서버는 쿠키 값을 해시해서 저장/비교하고, 백업에도 해시만 들어간다. 가족 브라우저의 쿠키(원본)는 복원 후에도
같은 해시로 이어지므로 재승인 없이 계속 쓴다.
"""

import json
import sqlite3

from fastapi.testclient import TestClient
from test_profile_device_gate import profile_setup  # noqa: F401  (fixture 재사용)

from app import db, profile_devices as devices

PREFIX = "sha256:"


def _stored_device_ids(table: str) -> list[str]:
    with db.db_connection() as conn:
        return [r[0] for r in conn.execute(f"SELECT device_id FROM {table}").fetchall()]


def test_only_a_hash_of_the_device_id_is_stored(library):
    """GIVEN 쿠키 값 'dev-a'로 기기를 등록하고 다른 기기가 승인을 신청했을 때"""
    devices.init_schema()
    devices.register_device("p1", "dev-a", "기기A")
    devices.create_pending_request("p1", "dev-b", "기기B")

    """THEN DB에는 원본이 없고 해시만 있으며, 원본 쿠키로는 조회가 된다"""
    stored = _stored_device_ids("profile_devices") + _stored_device_ids("profile_device_requests")
    assert all(s.startswith(PREFIX) for s in stored)
    assert not {"dev-a", "dev-b"} & set(stored)
    assert devices.is_device_registered("p1", "dev-a") is True
    assert devices.get_pending_request("p1", "dev-b") is not None

    """AND 저장된 해시 값을 그대로 쿠키로 내밀어도 통과하지 못한다(해시로는 쿠키를 만들 수 없다)"""
    assert devices.is_device_registered("p1", _stored_device_ids("profile_devices")[0]) is False


def test_admin_approval_works_with_the_stored_identifier(library):
    """GIVEN 기기 2대가 등록되고 3번째 기기가 신청한 상태"""
    devices.init_schema()
    devices.register_device("p1", "dev-a", "A")
    devices.register_device("p1", "dev-b", "B")
    devices.create_pending_request("p1", "dev-c", "C")

    """WHEN 관리자가 목록에 나온 식별자로 승인하면"""
    stored_id = devices.list_pending_requests("p1")[0]["device_id"]
    devices.approve_request("p1", stored_id)

    """THEN 3번째 기기가 원본 쿠키로 통과하고 대기 요청은 사라진다"""
    assert devices.is_device_registered("p1", "dev-c") is True
    assert devices.list_pending_requests("p1") == []


def test_existing_plain_ids_are_migrated_once_and_keep_working(library):
    """GIVEN 예전 버전이 원본 ID로 저장해 둔 기기 등록과 대기 요청"""
    devices.init_schema()
    with sqlite3.connect(db.DB_PATH) as conn:
        conn.execute("INSERT INTO profile_devices VALUES ('p1','legacy-a','A','2026-01-01','2026-01-02')")
        conn.execute("INSERT INTO profile_device_requests VALUES ('p1','legacy-b','B','2026-01-03')")

    """WHEN 스키마를 초기화하면(서버 시작) - 두 번 해도"""
    devices.init_schema()
    devices.init_schema()

    """THEN 해시로 바뀌고, 가족의 기존 쿠키(원본)는 그대로 통과한다"""
    assert devices.is_device_registered("p1", "legacy-a") is True
    assert devices.get_pending_request("p1", "legacy-b") is not None
    assert all(s.startswith(PREFIX) for s in _stored_device_ids("profile_devices"))
    assert all(s.startswith(PREFIX) for s in _stored_device_ids("profile_device_requests"))


def test_restoring_an_old_backup_with_plain_ids_hashes_them(library):
    """GIVEN 원본 기기 ID가 들어 있는 옛 백업과, 이미 해시인 항목"""
    devices.init_schema()
    hashed = devices.hash_device_id("dev-new")
    old_rows = [
        {"profile_id": "p1", "device_id": "dev-old", "label": "A", "created_at": "t", "last_seen_at": "t"},
        {"profile_id": "p1", "device_id": hashed, "label": "B", "created_at": "t", "last_seen_at": "t"},
    ]

    """WHEN 복원하면"""
    count = devices.import_all(old_rows, [{"profile_id": "p1", "device_id": "dev-req", "label": "C", "requested_at": "t"}])

    """THEN 둘 다 해시로 저장되어 원본 쿠키로 통과하고, 해시는 두 번 해시되지 않는다"""
    assert count == 2
    assert devices.is_device_registered("p1", "dev-old") is True
    assert devices.is_device_registered("p1", "dev-new") is True
    assert devices.get_pending_request("p1", "dev-req") is not None


def test_backup_has_no_plain_device_cookie_and_family_device_survives_restore(profile_setup):
    """GIVEN 가족 기기 2대가 접속해 자동 등록된 상태"""
    admin = profile_setup["admin_client"]
    token = profile_setup["token"]
    family = []
    for _ in range(2):
        client = TestClient(profile_setup["app"])
        assert client.get(f"/p/{token}/api/series").status_code == 200
        family.append(client)
    raw_cookies = [c.cookies.get(devices.PROFILE_DEVICE_COOKIE_NAME) for c in family]
    assert all(raw_cookies)

    """WHEN 백업을 받으면"""
    text = admin.get("/api/backup").text

    """THEN 백업 파일 어디에도 원본 쿠키 값이 없다"""
    assert not any(raw in text for raw in raw_cookies)
    backup = json.loads(text)
    assert len(backup["profile_devices"]) == 2

    """WHEN 기기 등록을 비운 뒤(DB 손실 상황) 복원하면"""
    with db.db_connection() as conn:
        conn.execute("DELETE FROM profile_devices")
        conn.commit()
    assert admin.post("/api/restore", json=backup).status_code == 200

    """THEN 가족 기기는 재승인 없이 기존 쿠키로 계속 접속된다"""
    assert all(c.get(f"/p/{token}/api/series").status_code == 200 for c in family)
    """AND 새 기기는 2자리가 차 있어 여전히 승인 대기로 막힌다"""
    assert TestClient(profile_setup["app"]).get(f"/p/{token}/api/series").status_code == 403


def test_migration_survives_a_plain_row_that_collides_with_its_hash(library):
    """GIVEN 같은 기기의 원본 행과 이미 해시된 행이 함께 있는 비정상 DB"""
    devices.init_schema()
    with sqlite3.connect(db.DB_PATH) as conn:
        conn.execute("INSERT INTO profile_devices VALUES ('p1',?,'해시','t','t')", (devices.hash_device_id("dup"),))
        conn.execute("INSERT INTO profile_devices VALUES ('p1','dup','원본','t','t')")

    """WHEN 스키마를 초기화해도(서버 시작)"""
    devices.init_schema()

    """THEN 예외 없이 끝나고 해시 행 하나만 남는다"""
    assert _stored_device_ids("profile_devices") == [devices.hash_device_id("dup")]
    assert devices.is_device_registered("p1", "dup") is True


def test_a_stored_hash_presented_as_a_cookie_is_not_accepted(library):
    """GIVEN 등록된 기기와, 백업에서 읽을 수 있는 저장 해시 값"""
    devices.init_schema()
    devices.register_device("p1", "dev-a", "A")
    stored = _stored_device_ids("profile_devices")[0]

    """THEN 그 값을 쿠키로 내밀어도(접두사 포함) 등록된 기기로 인정되지 않고 대기 요청도 만들어지지 않는다"""
    assert devices.is_device_registered("p1", stored) is False
    assert devices.get_pending_request("p1", stored) is None


def test_reject_removes_a_hashed_pending_request(library):
    """GIVEN 해시로 저장된 대기 요청"""
    devices.init_schema()
    devices.create_pending_request("p1", "dev-x", "X")
    stored_id = devices.list_pending_requests("p1")[0]["device_id"]

    """WHEN 관리자가 목록의 식별자로 거절하면"""
    devices.reject_request("p1", stored_id)

    """THEN 요청이 사라져 그 기기는 다시 신청부터 할 수 있다"""
    assert devices.list_pending_requests("p1") == []
    assert devices.get_pending_request("p1", "dev-x") is None
