"""
프로필(공유 계정) 관리: 생성/수정/삭제, 둘러보기 연령 필터(플랫폼별), 허용 시리즈 목록.
"진행률"은 이 모듈이 아니라 profile_progress.py가 담당한다(관심사 분리: "누구인지"와
"그 사람이 어디까지 읽었는지"는 서로 다른 문제).

시리즈를 가리킬 때는 scan.make_id()가 만드는 것과 동일한 series_id를 그대로 재사용한다 -
그 값은 (platform, series_ref) 조합에서 나오는 안정적인 해시라, 재스캔해도 같은 시리즈는
항상 같은 값을 유지한다(이미 다른 기능에서 검증됨).
"""

import os
import secrets
import sqlite3

from . import db


def init_schema() -> None:
    os.makedirs(os.path.dirname(db.DB_PATH), exist_ok=True)
    conn = sqlite3.connect(db.DB_PATH)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS profiles (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                token TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS profile_browse_filters (
                profile_id TEXT NOT NULL,
                platform TEXT NOT NULL,
                age_rating TEXT NOT NULL,
                PRIMARY KEY (profile_id, platform, age_rating)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS profile_allowed_series (
                profile_id TEXT NOT NULL,
                series_id TEXT NOT NULL,
                PRIMARY KEY (profile_id, series_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS profile_blocked_series (
                profile_id TEXT NOT NULL,
                series_id TEXT NOT NULL,
                PRIMARY KEY (profile_id, series_id)
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


# 연령 정보가 아예 없는 시리즈를 가리키는 특수값 - 실제 info.xml 값과 절대 안 겹치도록
# 플랫폼 원문에는 나올 수 없는 형태로 정함.
NO_AGE_RATING = "__no_rating__"


def create_profile(name: str) -> dict:
    profile_id = secrets.token_hex(6)
    token = secrets.token_urlsafe(24)
    now = db.utc_now_iso()
    with db.db_connection() as conn:
        conn.execute(
            "INSERT INTO profiles (id, name, token, created_at) VALUES (?, ?, ?, ?)",
            (profile_id, name, token, now),
        )
        conn.commit()
    return {"id": profile_id, "name": name, "token": token, "created_at": now}


def get_profile_by_token(token: str) -> dict | None:
    with db.db_connection() as conn:
        row = conn.execute(
            "SELECT id, name, token, created_at FROM profiles WHERE token = ?", (token,)
        ).fetchone()
    if not row:
        return None
    return {"id": row[0], "name": row[1], "token": row[2], "created_at": row[3]}


def get_profile(profile_id: str) -> dict | None:
    with db.db_connection() as conn:
        row = conn.execute(
            "SELECT id, name, token, created_at FROM profiles WHERE id = ?", (profile_id,)
        ).fetchone()
    if not row:
        return None
    return {"id": row[0], "name": row[1], "token": row[2], "created_at": row[3]}


def list_profiles() -> list[dict]:
    with db.db_connection() as conn:
        rows = conn.execute(
            "SELECT id, name, token, created_at FROM profiles ORDER BY created_at ASC"
        ).fetchall()
    return [{"id": r[0], "name": r[1], "token": r[2], "created_at": r[3]} for r in rows]


def rename_profile(profile_id: str, name: str) -> None:
    with db.db_connection() as conn:
        conn.execute("UPDATE profiles SET name = ? WHERE id = ?", (name, profile_id))
        conn.commit()


def reissue_profile_token(profile_id: str) -> str:
    """기존 링크를 무효화하고 새 토큰을 발급한다. 프로필 이름/허용목록/진행률은 그대로 유지됨
    (profile_progress.py 쪽 데이터는 profile_id로 연결되어 있어 토큰이 바뀌어도 안 끊어짐)."""
    new_token = secrets.token_urlsafe(24)
    with db.db_connection() as conn:
        conn.execute("UPDATE profiles SET token = ? WHERE id = ?", (new_token, profile_id))
        conn.commit()
    return new_token


def delete_profile(profile_id: str) -> None:
    with db.db_connection() as conn:
        conn.execute("DELETE FROM profiles WHERE id = ?", (profile_id,))
        conn.execute("DELETE FROM profile_browse_filters WHERE profile_id = ?", (profile_id,))
        conn.execute("DELETE FROM profile_allowed_series WHERE profile_id = ?", (profile_id,))
        conn.execute("DELETE FROM profile_blocked_series WHERE profile_id = ?", (profile_id,))
        conn.commit()


def set_browse_filters(profile_id: str, platform_age_pairs: list[tuple[str, str]]) -> None:
    """이 프로필의 "둘러보기"에 보여줄 (플랫폼, 연령등급) 조합 전체를 통째로 교체한다.
    연령등급 없는 시리즈를 포함하려면 age_rating에 NO_AGE_RATING을 넣어서 넘긴다."""
    with db.db_connection() as conn:
        conn.execute("DELETE FROM profile_browse_filters WHERE profile_id = ?", (profile_id,))
        conn.executemany(
            "INSERT INTO profile_browse_filters (profile_id, platform, age_rating) VALUES (?, ?, ?)",
            [(profile_id, platform, age) for platform, age in platform_age_pairs],
        )
        conn.commit()


def get_browse_filters(profile_id: str) -> set[tuple[str, str]]:
    with db.db_connection() as conn:
        rows = conn.execute(
            "SELECT platform, age_rating FROM profile_browse_filters WHERE profile_id = ?",
            (profile_id,),
        ).fetchall()
    return {(r[0], r[1]) for r in rows}


def set_allowed_series(profile_id: str, series_ids: list[str]) -> None:
    """이 프로필이 "내 웹툰"에서 실제로 볼 수 있는 시리즈 전체를 통째로 교체한다. 차단한 시리즈는 넣지 않는다(차단이 우선)."""
    blocked = get_blocked_series_ids(profile_id)
    with db.db_connection() as conn:
        conn.execute("DELETE FROM profile_allowed_series WHERE profile_id = ?", (profile_id,))
        conn.executemany(
            "INSERT INTO profile_allowed_series (profile_id, series_id) VALUES (?, ?)",
            [(profile_id, sid) for sid in series_ids if sid not in blocked],
        )
        conn.commit()


def get_allowed_series_ids(profile_id: str) -> set[str]:
    with db.db_connection() as conn:
        rows = conn.execute(
            "SELECT series_id FROM profile_allowed_series WHERE profile_id = ?", (profile_id,)
        ).fetchall()
    return {r[0] for r in rows}


def set_blocked_series(profile_id: str, series_ids: list[str]) -> None:
    """이 프로필의 차단 시리즈를 통째로 교체한다. 새로 차단한 것은 허용도 해제되고, 빠진 것의 허용은 되살리지 않는다."""
    with db.db_connection() as conn:
        conn.execute("DELETE FROM profile_blocked_series WHERE profile_id = ?", (profile_id,))
        for series_id in series_ids:
            block_series(profile_id, series_id, conn=conn)
        conn.commit()


def block_series(profile_id: str, series_id: str, conn=None) -> None:
    """이 프로필에게서 그 시리즈를 숨긴다. 이미 허용돼 있었다면 허용도 해제한다(읽은 기록은 남는다)."""
    with db.transaction(conn) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO profile_blocked_series (profile_id, series_id) VALUES (?, ?)",
            (profile_id, series_id),
        )
        conn.execute(
            "DELETE FROM profile_allowed_series WHERE profile_id = ? AND series_id = ?", (profile_id, series_id)
        )


def get_blocked_series_ids(profile_id: str) -> set[str]:
    with db.db_connection() as conn:
        rows = conn.execute(
            "SELECT series_id FROM profile_blocked_series WHERE profile_id = ?", (profile_id,)
        ).fetchall()
    return {r[0] for r in rows}


def is_browsable(series: dict, profile_id: str, blocked_ids: set[str] | None = None) -> bool:
    """이 시리즈를 그 프로필의 "둘러보기"에 보여도 되는지: 연령 필터(플랫폼별)를 통과하고 차단되지 않았어야 한다.
    둘러보기 목록, 요청, 표지/정보 미리보기(access_control.ensure_series_previewable)가 같은 판단을 쓴다.
    여러 시리즈를 훑는 호출은 blocked_ids를 한 번만 읽어 넘긴다."""
    if blocked_ids is None:
        blocked_ids = get_blocked_series_ids(profile_id)
    if series["id"] in blocked_ids:
        return False
    info = series.get("info") or {}
    age_rating = info.get("age_rating") or NO_AGE_RATING
    return (series["platform"], age_rating) in get_browse_filters(profile_id)


def export_all() -> dict:
    """백업용 - 프로필 자체(이름/토큰) + 허용 시리즈 + 둘러보기 필터를 전부 내보낸다.
    PROFILES_ENABLED가 꺼져있어 테이블이 아직 없을 수도 있으니, 먼저 스키마를
    보장해둔다(CREATE TABLE IF NOT EXISTS라 안전하게 반복 호출 가능)."""
    init_schema()
    with db.db_connection() as conn:
        profile_rows = conn.execute("SELECT id, name, token, created_at FROM profiles").fetchall()
        filter_rows = conn.execute(
            "SELECT profile_id, platform, age_rating FROM profile_browse_filters"
        ).fetchall()
        allowed_rows = conn.execute("SELECT profile_id, series_id FROM profile_allowed_series").fetchall()
        blocked_rows = conn.execute("SELECT profile_id, series_id FROM profile_blocked_series").fetchall()
    return {
        "profiles": [{"id": r[0], "name": r[1], "token": r[2], "created_at": r[3]} for r in profile_rows],
        "profile_browse_filters": [
            {"profile_id": r[0], "platform": r[1], "age_rating": r[2]} for r in filter_rows
        ],
        "profile_allowed_series": [{"profile_id": r[0], "series_id": r[1]} for r in allowed_rows],
        "profile_blocked_series": [{"profile_id": r[0], "series_id": r[1]} for r in blocked_rows],
    }


def import_all(profile_rows: list, filter_rows: list, allowed_rows: list, blocked_rows: list | None, conn=None) -> int:
    """기존 프로필 관련 데이터를 전부 지우고 백업 내용으로 교체한다. 프로필 자체를
    통째로 교체해야 토큰(공유 링크)까지 원래 그대로 복원된다 - 그래야 가족들한테
    나눠준 링크가 복원 후에도 그대로 유지된다. 반환값은 복원된 프로필 수.

    blocked_rows가 None이면 차단 항목이 없는 옛 백업이므로, 복원되는 프로필의 지금 차단 목록을 그대로 둔다."""
    if conn is None:  # conn을 받았으면 호출한 쪽(복원)이 스키마 보장과 트랜잭션을 맡는다
        init_schema()
    with db.transaction(conn) as conn:
        if blocked_rows is None:
            current = conn.execute("SELECT profile_id, series_id FROM profile_blocked_series").fetchall()
            restored_ids = {row["id"] for row in profile_rows if "id" in row}
            blocked_rows = [{"profile_id": p, "series_id": s} for p, s in current if p in restored_ids]
        conn.execute("DELETE FROM profile_allowed_series")
        conn.execute("DELETE FROM profile_blocked_series")
        conn.execute("DELETE FROM profile_browse_filters")
        conn.execute("DELETE FROM profiles")

        count = 0
        for row in profile_rows:
            if not all(k in row for k in ("id", "name", "token", "created_at")):
                continue
            conn.execute(
                "INSERT INTO profiles (id, name, token, created_at) VALUES (?, ?, ?, ?)",
                (row["id"], row["name"], row["token"], row["created_at"]),
            )
            count += 1
        for row in filter_rows:
            if not all(k in row for k in ("profile_id", "platform", "age_rating")):
                continue
            conn.execute(
                "INSERT INTO profile_browse_filters (profile_id, platform, age_rating) VALUES (?, ?, ?)",
                (row["profile_id"], row["platform"], row["age_rating"]),
            )
        for row in allowed_rows:
            if not all(k in row for k in ("profile_id", "series_id")):
                continue
            conn.execute(
                "INSERT INTO profile_allowed_series (profile_id, series_id) VALUES (?, ?)",
                (row["profile_id"], row["series_id"]),
            )
        for row in blocked_rows:
            if not all(k in row for k in ("profile_id", "series_id")):
                continue
            block_series(row["profile_id"], row["series_id"], conn=conn)
    return count
