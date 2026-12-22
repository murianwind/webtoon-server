"""
프로필별 접속 기기 관리 - 최대 2대까지 자동 등록, 3번째부터는 관리자 승인이 필요하다.

"기기"는 실제로는 이 브라우저에 심어둔 쿠키(device_id) 하나를 가리킨다 - 시크릿 모드나
쿠키 삭제/재설치는 다른 기기로 인식된다는 한계가 있다는 걸 전제로 설계되었다(사용자와
이미 논의되어 감수하기로 한 부분).

접속할 때마다 마지막 접속 시각(last_seen_at)을 갱신해서, "오래된 기기"의 기준이
"등록한 지 오래됐다"가 아니라 "안 쓴 지 오래됐다"가 되게 한다 - 매일 쓰는 기기 2대는
등록 순서와 무관하게 절대 교체 대상이 되지 않는다.
"""

import hashlib
import os
import sqlite3

from . import db

MAX_DEVICES_PER_PROFILE = 2
# 한 프로필에 동시에 쌓일 수 있는 기기 승인 대기 요청 수. 공유 링크만 있으면 쿠키를 바꿔 가며 계속 요청할 수 있어서,
# 상한이 없으면 대기 목록과 알림이 끝없이 늘어난다. 가족이 기기를 바꾸는 정도로는 닿지 않을 값이다.
MAX_PENDING_DEVICE_REQUESTS_PER_PROFILE = 5
PROFILE_DEVICE_COOKIE_NAME = "webtoon_profile_device"
PROFILE_DEVICE_COOKIE_MAX_AGE = 60 * 60 * 24 * 365  # 접속마다 이 값으로 다시 연장(롤링)


_HASH_PREFIX = "sha256:"


def hash_device_id(cookie_value: str) -> str:
    """쿠키 값(기기 ID 원본)을 DB/백업에 저장하는 식별자로 바꾼다. 쿠키 값은 길고 무작위라 해시만 저장해도 비교에는
    충분하고, 백업 파일이 유출돼도 해시로는 쿠키를 만들 수 없다. 원본(token_urlsafe)에는 ':'가 없어 접두사로 구분된다."""
    return _HASH_PREFIX + hashlib.sha256(cookie_value.encode("utf-8")).hexdigest()


def _as_stored_id(device_id: str) -> str:
    """이미 해시된 값은 그대로, 원본(옛 백업·옛 DB)이면 해시한다. 같은 값을 두 번 해시하지 않기 위한 정규화."""
    return device_id if device_id.startswith(_HASH_PREFIX) else hash_device_id(device_id)


def _migrate_plain_ids(conn) -> None:
    """예전 버전이 원본으로 저장한 기기 ID를 해시로 바꾼다(여러 번 실행해도 안전). 가족 쿠키는 그대로 유효하다.
    같은 해시 행이 이미 있어 기본키가 겹치면(비정상 데이터) 원본 행을 지워서 시작이 막히지 않게 한다."""
    for table in ("profile_devices", "profile_device_requests"):
        rows = conn.execute(
            f"SELECT profile_id, device_id FROM {table} WHERE device_id NOT LIKE ?", (_HASH_PREFIX + "%",)
        ).fetchall()
        for profile_id, device_id in rows:
            conn.execute(
                f"UPDATE OR IGNORE {table} SET device_id = ? WHERE profile_id = ? AND device_id = ?",
                (hash_device_id(device_id), profile_id, device_id),
            )
        conn.execute(f"DELETE FROM {table} WHERE device_id NOT LIKE ?", (_HASH_PREFIX + "%",))


def init_schema() -> None:
    os.makedirs(os.path.dirname(db.DB_PATH), exist_ok=True)
    conn = sqlite3.connect(db.DB_PATH)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS profile_devices (
                profile_id TEXT NOT NULL,
                device_id TEXT NOT NULL,
                label TEXT NOT NULL,
                created_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                PRIMARY KEY (profile_id, device_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS profile_device_requests (
                profile_id TEXT NOT NULL,
                device_id TEXT NOT NULL,
                label TEXT NOT NULL,
                requested_at TEXT NOT NULL,
                PRIMARY KEY (profile_id, device_id)
            )
            """
        )
        _migrate_plain_ids(conn)
        conn.commit()
    finally:
        conn.close()


def count_devices(profile_id: str) -> int:
    with db.db_connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM profile_devices WHERE profile_id = ?", (profile_id,)
        ).fetchone()
    return row[0]


def is_device_registered(profile_id: str, device_id: str | None) -> bool:
    if not device_id:
        return False
    with db.db_connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM profile_devices WHERE profile_id = ? AND device_id = ?",
            (profile_id, hash_device_id(device_id)),
        ).fetchone()
    return row is not None


def _insert_device(profile_id: str, stored_id: str, label: str) -> None:
    now = db.utc_now_iso()
    with db.db_connection() as conn:
        conn.execute(
            "INSERT INTO profile_devices (profile_id, device_id, label, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
            (profile_id, stored_id, label, now, now),
        )
        conn.commit()


def register_device(profile_id: str, device_id: str, label: str) -> None:
    """device_id는 쿠키 값(원본)이다 - 저장은 해시로 한다."""
    _insert_device(profile_id, hash_device_id(device_id), label)


def touch_device(profile_id: str, device_id: str) -> None:
    with db.db_connection() as conn:
        conn.execute(
            "UPDATE profile_devices SET last_seen_at = ? WHERE profile_id = ? AND device_id = ?",
            (db.utc_now_iso(), profile_id, hash_device_id(device_id)),
        )
        conn.commit()


def list_devices(profile_id: str) -> list[dict]:
    with db.db_connection() as conn:
        rows = conn.execute(
            "SELECT device_id, label, created_at, last_seen_at FROM profile_devices WHERE profile_id = ? "
            "ORDER BY last_seen_at DESC",
            (profile_id,),
        ).fetchall()
    return [{"device_id": r[0], "label": r[1], "created_at": r[2], "last_seen_at": r[3]} for r in rows]


def _remove_oldest_device(profile_id: str) -> None:
    """마지막 접속(last_seen_at)이 가장 오래된 기기 하나를 지운다 - "등록한 지"가
    아니라 "안 쓴 지" 오래된 걸 기준으로 하므로, 매일 쓰는 기기는 절대 교체되지 않는다."""
    with db.db_connection() as conn:
        row = conn.execute(
            "SELECT device_id FROM profile_devices WHERE profile_id = ? ORDER BY last_seen_at ASC LIMIT 1",
            (profile_id,),
        ).fetchone()
        if row:
            conn.execute(
                "DELETE FROM profile_devices WHERE profile_id = ? AND device_id = ?", (profile_id, row[0])
            )
            conn.commit()


class TooManyPendingRequests(Exception):
    """이 프로필의 승인 대기 요청이 이미 상한(MAX_PENDING_DEVICE_REQUESTS_PER_PROFILE)만큼 쌓여 있다."""


def create_pending_request(profile_id: str, device_id: str, label: str) -> bool:
    """대기 요청을 새로 만들었으면 True. 이미 같은 (프로필, 기기) 대기 요청이 있으면 그대로 두고 False - 요청
    화면을 닫았다가 같은 기기로 다시 들어와도 중복 요청과 중복 알림이 안 쌓이게. 새 기기인데 대기 요청이 이미
    상한만큼 있으면 TooManyPendingRequests(관리자가 승인/거부해서 줄이기 전까지는 더 받지 않는다)."""
    stored_id = hash_device_id(device_id)
    with db.db_connection() as conn:
        existing = conn.execute(
            "SELECT 1 FROM profile_device_requests WHERE profile_id = ? AND device_id = ?",
            (profile_id, stored_id),
        ).fetchone()
        if existing:
            return False
        (pending_count,) = conn.execute(
            "SELECT COUNT(*) FROM profile_device_requests WHERE profile_id = ?", (profile_id,)
        ).fetchone()
        if pending_count >= MAX_PENDING_DEVICE_REQUESTS_PER_PROFILE:
            raise TooManyPendingRequests
        conn.execute(
            "INSERT INTO profile_device_requests (profile_id, device_id, label, requested_at) VALUES (?, ?, ?, ?)",
            (profile_id, stored_id, label, db.utc_now_iso()),
        )
        conn.commit()
    return True


def _pending_row(profile_id: str, stored_id: str) -> dict | None:
    with db.db_connection() as conn:
        row = conn.execute(
            "SELECT label, requested_at FROM profile_device_requests WHERE profile_id = ? AND device_id = ?",
            (profile_id, stored_id),
        ).fetchone()
    return {"device_id": stored_id, "label": row[0], "requested_at": row[1]} if row else None


def get_pending_request(profile_id: str, device_id: str | None) -> dict | None:
    """device_id는 쿠키 값(원본)이다. 반환되는 device_id는 저장된 식별자(해시)다."""
    if not device_id:
        return None
    return _pending_row(profile_id, hash_device_id(device_id))


def list_pending_requests(profile_id: str) -> list[dict]:
    with db.db_connection() as conn:
        rows = conn.execute(
            "SELECT device_id, label, requested_at FROM profile_device_requests WHERE profile_id = ? "
            "ORDER BY requested_at ASC",
            (profile_id,),
        ).fetchall()
    return [{"device_id": r[0], "label": r[1], "requested_at": r[2]} for r in rows]


def reject_request(profile_id: str, device_id: str) -> None:
    """요청 기록을 그냥 지운다 - 그 기기는 다시 접속하면 처음과 똑같이 "신청" 버튼부터
    다시 보게 된다(별도의 "거부됨" 상태를 남기지 않음 - 관리자가 다시 신청이 오면
    그때 또 판단하면 된다)."""
    with db.db_connection() as conn:
        conn.execute(
            "DELETE FROM profile_device_requests WHERE profile_id = ? AND device_id = ?", (profile_id, device_id)
        )
        conn.commit()


def approve_request(profile_id: str, device_id: str) -> None:
    """device_id는 대기 목록(list_pending_requests)이 준 저장 식별자(해시)다. 이미 2대가 등록되어 있으면 가장 오래(안 쓴) 기기를 먼저 지우고, 새 기기를
    등록한 뒤 대기 요청을 정리한다."""
    pending = _pending_row(profile_id, device_id)
    if pending is None:
        return
    if count_devices(profile_id) >= MAX_DEVICES_PER_PROFILE:
        _remove_oldest_device(profile_id)
    _insert_device(profile_id, device_id, pending["label"])
    with db.db_connection() as conn:
        conn.execute(
            "DELETE FROM profile_device_requests WHERE profile_id = ? AND device_id = ?", (profile_id, device_id)
        )
        conn.commit()


def delete_all_data_for_profile(profile_id: str) -> None:
    """프로필 삭제 시 등록된 기기/대기 요청도 같이 정리한다."""
    with db.db_connection() as conn:
        conn.execute("DELETE FROM profile_devices WHERE profile_id = ?", (profile_id,))
        conn.execute("DELETE FROM profile_device_requests WHERE profile_id = ?", (profile_id,))
        conn.commit()


def export_all() -> dict:
    """백업용 - 등록된 기기 + 대기중인 승인 요청을 전부 내보낸다. device_id는 쿠키 값의 해시라 파일이 유출돼도 쿠키로 쓸 수
    없고, 같은 배포를 DB만 복구하면 가족 브라우저의 기존 쿠키가 그대로 같은 해시로 이어져 재승인이 필요 없다."""
    init_schema()
    with db.db_connection() as conn:
        device_rows = conn.execute(
            "SELECT profile_id, device_id, label, created_at, last_seen_at FROM profile_devices"
        ).fetchall()
        request_rows = conn.execute(
            "SELECT profile_id, device_id, label, requested_at FROM profile_device_requests"
        ).fetchall()
    return {
        "profile_devices": [
            {
                "profile_id": r[0], "device_id": r[1], "label": r[2],
                "created_at": r[3], "last_seen_at": r[4],
            }
            for r in device_rows
        ],
        "profile_device_requests": [
            {"profile_id": r[0], "device_id": r[1], "label": r[2], "requested_at": r[3]}
            for r in request_rows
        ],
    }


def import_all(device_rows: list, request_rows: list, conn=None) -> int:
    """기존 기기 등록/대기요청을 전부 지우고 백업 내용으로 교체한다(옛 백업의 원본 ID는 해시로 바꿔 저장). 반환값은
    복원된 기기 등록 건수."""
    if conn is None:  # conn을 받았으면 호출한 쪽(복원)이 스키마 보장과 트랜잭션을 맡는다
        init_schema()
    with db.transaction(conn) as conn:
        conn.execute("DELETE FROM profile_devices")
        conn.execute("DELETE FROM profile_device_requests")

        count = 0
        for row in device_rows:
            if not all(k in row for k in ("profile_id", "device_id", "label", "created_at", "last_seen_at")):
                continue
            conn.execute(
                """
                INSERT INTO profile_devices (profile_id, device_id, label, created_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    row["profile_id"], _as_stored_id(row["device_id"]), row["label"],
                    row["created_at"], row["last_seen_at"],
                ),
            )
            count += 1
        for row in request_rows:
            if not all(k in row for k in ("profile_id", "device_id", "label", "requested_at")):
                continue
            conn.execute(
                """
                INSERT INTO profile_device_requests (profile_id, device_id, label, requested_at)
                VALUES (?, ?, ?, ?)
                """,
                (row["profile_id"], _as_stored_id(row["device_id"]), row["label"], row["requested_at"]),
            )
    return count
