"""
프로필별 "리더만" 막는 접속 가능 시간대(요일+시간). 시간대를 정한 요일만 그 시간에 읽을 수 있고, 시간대를 정하지 않은
요일은 제한이 없다(예: 월~금 19~21시로 정하면 토·일은 하루 종일). 창을 하나도 안 설정한 프로필은 제한이 아예 없다.
시간대는 그날 안(00:00~24:00)에서만 정한다 - 자정을 넘기는 구간은 받지 않는다(validate_windows).

지금 읽고 있는 회차(그 프로필의 이어보기 포인터가 가리키는 회차)는 창 밖이어도 예외로
계속 볼 수 있게 하는데, 그 판단은 이 모듈이 아니라 access_control.py가 profile_progress와
함께 조합해서 한다 - 이 모듈은 "지금이 허용 시간인지"만 안다.
"""

import os
import sqlite3
from datetime import datetime

from . import db


def init_schema() -> None:
    os.makedirs(os.path.dirname(db.DB_PATH), exist_ok=True)
    conn = sqlite3.connect(db.DB_PATH)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS profile_time_windows (
                profile_id TEXT NOT NULL,
                day_of_week INTEGER NOT NULL,
                start_minute INTEGER NOT NULL,
                end_minute INTEGER NOT NULL
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


MINUTES_PER_DAY = 24 * 60


class InvalidTimeWindow(ValueError):
    """화면에 그대로 보여 줄 수 있는 문구를 담은 잘못된 시간대 입력."""


_DAY_NAMES = ("월", "화", "수", "목", "금", "토", "일")


def validate_windows(windows: list[dict]) -> list[dict]:
    """저장 전에 시간대를 검사해 정리된 목록을 돌려준다. 그날 안에서만: 시작 0~23:59, 끝 0:01~24:00(1440), 시작 < 끝.
    시작이 끝과 같거나 늦으면(자정을 넘기는 22:00~02:00 같은 구간 포함) InvalidTimeWindow."""
    cleaned = []
    for window in windows:
        try:
            day, start, end = (window[key] for key in ("day_of_week", "start_minute", "end_minute"))
        except (KeyError, TypeError):
            raise InvalidTimeWindow("시간대에 요일, 시작, 끝이 모두 있어야 합니다.")
        if not all(isinstance(v, int) and not isinstance(v, bool) for v in (day, start, end)):
            raise InvalidTimeWindow("시간대의 요일·시간은 숫자여야 합니다.")
        if not 0 <= day <= 6:
            raise InvalidTimeWindow("요일 값이 올바르지 않습니다.")
        if not (0 <= start < MINUTES_PER_DAY and 0 < end <= MINUTES_PER_DAY):
            raise InvalidTimeWindow(f"{_DAY_NAMES[day]}요일 시간은 00:00~24:00 안에서 정해야 합니다.")
        if start >= end:
            raise InvalidTimeWindow(
                f"{_DAY_NAMES[day]}요일: 시작 시간이 끝 시간보다 빨라야 합니다(그날 안에서만 정할 수 있어요. 자정까지면 끝을 00:00으로 두세요)."
            )
        cleaned.append({"day_of_week": day, "start_minute": start, "end_minute": end})
    return cleaned


def set_time_windows(profile_id: str, windows: list[dict]) -> None:
    """통째로 교체한다. windows는 [{"day_of_week": 0-6(월=0), "start_minute": 0-1439,
    "end_minute": 1-1440}, ...] 형태(validate_windows로 검사한 값). 빈 리스트면 "제한 없음"이 된다."""
    with db.db_connection() as conn:
        conn.execute("DELETE FROM profile_time_windows WHERE profile_id = ?", (profile_id,))
        conn.executemany(
            "INSERT INTO profile_time_windows (profile_id, day_of_week, start_minute, end_minute) VALUES (?, ?, ?, ?)",
            [(profile_id, w["day_of_week"], w["start_minute"], w["end_minute"]) for w in windows],
        )
        conn.commit()


def _end_minute(stored: int) -> int:
    """예전 화면은 끝 00:00(자정)을 0으로 저장했다. 지금 화면 안내대로 그날 자정(1440)으로 읽는다 - 그대로 두면
    `시작 <= 지금 <= 0`이라 그 요일이 하루 종일 막힌다. 옛 백업을 복원한 행도 여기서 함께 맞춰진다."""
    return MINUTES_PER_DAY if stored == 0 else stored


def get_time_windows(profile_id: str) -> list[dict]:
    with db.db_connection() as conn:
        rows = conn.execute(
            "SELECT day_of_week, start_minute, end_minute FROM profile_time_windows WHERE profile_id = ? "
            "ORDER BY day_of_week, start_minute",
            (profile_id,),
        ).fetchall()
    return [{"day_of_week": r[0], "start_minute": r[1], "end_minute": _end_minute(r[2])} for r in rows]


def is_within_allowed_time(profile_id: str, now: datetime | None = None) -> bool:
    """오늘 요일에 시간대가 없으면 True(그 요일은 제한 없음). 있으면 지금 시각이 오늘의 시간대 중 하나에 들어가야 True.
    (예전에는 시간대를 하나라도 정하면 정하지 않은 요일을 전부 막아서, 화면 안내문과 반대로 동작했다.)"""
    now = now or datetime.now()
    day_of_week = now.weekday()  # 월=0 ... 일=6
    today = [w for w in get_time_windows(profile_id) if w["day_of_week"] == day_of_week]
    if not today:
        return True
    minute_of_day = now.hour * 60 + now.minute
    return any(w["start_minute"] <= minute_of_day <= w["end_minute"] for w in today)


def delete_all_data_for_profile(profile_id: str) -> None:
    """프로필을 지울 때 그 프로필의 profile_time_windows 행도 함께 지운다(남겨 두면 지운 프로필의 데이터가 백업에 계속 실린다)."""
    with db.db_connection() as conn:
        conn.execute("DELETE FROM profile_time_windows WHERE profile_id = ?", (profile_id,))
        conn.commit()


def export_all() -> list[dict]:
    """백업용 - 모든 프로필의 접속 가능 시간대 설정을 전부 내보낸다."""
    init_schema()
    with db.db_connection() as conn:
        rows = conn.execute(
            "SELECT profile_id, day_of_week, start_minute, end_minute FROM profile_time_windows"
        ).fetchall()
    return [{"profile_id": r[0], "day_of_week": r[1], "start_minute": r[2], "end_minute": _end_minute(r[3])} for r in rows]


def import_all(rows: list, conn=None) -> int:
    """기존 프로필 시간대 설정을 전부 지우고 백업 내용으로 교체한다. 반환값은 복원된 건수."""
    if conn is None:  # conn을 받았으면 호출한 쪽(복원)이 스키마 보장과 트랜잭션을 맡는다
        init_schema()
    with db.transaction(conn) as conn:
        conn.execute("DELETE FROM profile_time_windows")
        count = 0
        for row in rows:
            if not all(k in row for k in ("profile_id", "day_of_week", "start_minute", "end_minute")):
                continue
            conn.execute(
                "INSERT INTO profile_time_windows (profile_id, day_of_week, start_minute, end_minute) VALUES (?, ?, ?, ?)",
                (row["profile_id"], row["day_of_week"], row["start_minute"], row["end_minute"]),
            )
            count += 1
    return count
