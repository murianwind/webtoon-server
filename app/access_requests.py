"""
"둘러보기"에서 프로필이 시리즈를 요청("보여주세요")하는 흐름 전용 모듈. 프로필 자체나
허용 목록(profiles.py)과는 다른 관심사라 분리한다 - 요청 테이블은 "누가 뭘 물어봤고 아직 처리되지 않았는지"만
기억한다. 허용·차단은 profiles.py가 담당하고, 거부는 기록을 지우는 것이다.
"""

import os
import sqlite3

from . import db, profiles

STATUS_PENDING = "pending"
_LEGACY_STATUS_REJECTED = "rejected"  # 예전 버전이 남긴 값(지금은 만들지 않는다)


def init_schema() -> None:
    os.makedirs(os.path.dirname(db.DB_PATH), exist_ok=True)
    conn = sqlite3.connect(db.DB_PATH)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS access_requests (
                profile_id TEXT NOT NULL,
                series_id TEXT NOT NULL,
                status TEXT NOT NULL,
                requested_at TEXT NOT NULL,
                PRIMARY KEY (profile_id, series_id)
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def create_request(profile_id: str, series_id: str) -> bool:
    """새 요청을 만든다. 이미 대기중인 같은 (프로필, 시리즈) 요청이 있으면 새로 만들지 않는다
    (같은 관리자 알림이 반복되지 않게)."""
    with db.db_connection() as conn:
        existing = conn.execute(
            "SELECT 1 FROM access_requests WHERE profile_id = ? AND series_id = ?",
            (profile_id, series_id),
        ).fetchone()
        if existing:
            return False
        conn.execute(
            "INSERT INTO access_requests (profile_id, series_id, status, requested_at) VALUES (?, ?, ?, ?)",
            (profile_id, series_id, STATUS_PENDING, db.utc_now_iso()),
        )
        conn.commit()
    return True  # 새로 만들었을 때만 True - 호출하는 쪽은 이때만 관리자에게 알린다


def get_request_status(profile_id: str, series_id: str) -> str | None:
    with db.db_connection() as conn:
        row = conn.execute(
            "SELECT status FROM access_requests WHERE profile_id = ? AND series_id = ?",
            (profile_id, series_id),
        ).fetchone()
    return row[0] if row else None


def list_requests_for_profile(profile_id: str) -> list[dict]:
    with db.db_connection() as conn:
        rows = conn.execute(
            "SELECT series_id, status, requested_at FROM access_requests WHERE profile_id = ? ORDER BY requested_at DESC",
            (profile_id,),
        ).fetchall()
    return [{"series_id": r[0], "status": r[1], "requested_at": r[2]} for r in rows]


def delete_request(profile_id: str, series_id: str) -> None:
    """관리자가 요청을 처리(허용·거부·차단)하면 기록을 지운다. 거부였다면 그 프로필은 다시 요청할 수 있다."""
    with db.db_connection() as conn:
        conn.execute(
            "DELETE FROM access_requests WHERE profile_id = ? AND series_id = ?",
            (profile_id, series_id),
        )
        conn.commit()


def move_rejected_to_blocked(conn=None) -> None:
    """예전 버전의 "거부됨" 기록(다시 요청할 수 없던 상태)을 차단 목록으로 옮긴다. 서버 시작과 백업 복원 때 부른다."""
    with db.transaction(conn) as conn:
        rows = conn.execute(
            "SELECT profile_id, series_id FROM access_requests WHERE status = ?", (_LEGACY_STATUS_REJECTED,)
        ).fetchall()
        for profile_id, series_id in rows:
            profiles.block_series(profile_id, series_id, conn=conn)
        conn.execute("DELETE FROM access_requests WHERE status = ?", (_LEGACY_STATUS_REJECTED,))


def delete_all_data_for_profile(profile_id: str) -> None:
    """프로필을 지울 때 그 프로필의 access_requests 행도 함께 지운다(남겨 두면 지운 프로필의 데이터가 백업에 계속 실린다)."""
    with db.db_connection() as conn:
        conn.execute("DELETE FROM access_requests WHERE profile_id = ?", (profile_id,))
        conn.commit()


def export_all() -> list[dict]:
    """백업용 - 모든 프로필의 대기중인 요청 내역을 전부 내보낸다."""
    init_schema()
    with db.db_connection() as conn:
        rows = conn.execute(
            "SELECT profile_id, series_id, status, requested_at FROM access_requests"
        ).fetchall()
    return [{"profile_id": r[0], "series_id": r[1], "status": r[2], "requested_at": r[3]} for r in rows]


def import_all(rows: list, conn=None) -> int:
    """기존 요청 내역을 전부 지우고 백업 내용으로 교체한다. 반환값은 복원된 건수."""
    if conn is None:  # conn을 받았으면 호출한 쪽(복원)이 스키마 보장과 트랜잭션을 맡는다
        init_schema()
    with db.transaction(conn) as conn:
        conn.execute("DELETE FROM access_requests")
        count = 0
        for row in rows:
            if not all(k in row for k in ("profile_id", "series_id", "status", "requested_at")):
                continue
            conn.execute(
                "INSERT INTO access_requests (profile_id, series_id, status, requested_at) VALUES (?, ?, ?, ?)",
                (row["profile_id"], row["series_id"], row["status"], row["requested_at"]),
            )
            count += 1
    return count
