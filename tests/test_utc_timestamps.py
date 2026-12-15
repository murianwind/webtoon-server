"""
#36 회귀 테스트: Python 3.12부터 폐기 예정인 `datetime.utcnow()`를 쓰지 않으면서, DB에 저장하는 시각 문자열 형식은 그대로
유지하고(시간대 표시 없는 UTC ISO 문자열), 로그인 잠금 기록은 서버 시간대(TZ)와 무관한 실제 시각으로 남는지 확인한다.
"""

import os
import time
import warnings
from datetime import datetime, timedelta, timezone

import pytest

from app import auth, db


@pytest.fixture
def seoul_tz():
    """서버 시간대를 README 예시처럼 Asia/Seoul로 바꾸고, 테스트가 끝나면(실패해도) 원래대로 돌린다."""
    original = os.environ.get("TZ")
    os.environ["TZ"] = "Asia/Seoul"
    time.tzset()
    yield
    if original is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = original
    time.tzset()


def test_stored_timestamp_keeps_naive_utc_iso_format():
    """GIVEN 기존 DB에는 시간대 표시 없는 UTC ISO 문자열(예: 2026-12-15T03:54:33.123456)이 저장되어 있다"""

    """WHEN 저장용 현재 시각 문자열을 만들면"""
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        stamp = db.utc_now_iso()

    """THEN 폐기 예정 경고 없이, 시간대 표시가 없고(+00:00 없음) 지금 UTC 시각과 같은 형식의 문자열이다"""
    parsed = datetime.fromisoformat(stamp)
    assert parsed.tzinfo is None
    assert "+" not in stamp
    now_utc_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    assert abs(now_utc_naive - parsed) < timedelta(seconds=5)


def test_failed_login_is_recorded_with_real_epoch_time_regardless_of_tz(library, seoul_tz, monkeypatch):
    """GIVEN 서버 시간대가 UTC가 아닌 환경(README 예시: TZ=Asia/Seoul)에서 관리자 비밀번호가 있을 때"""
    monkeypatch.setattr(auth, "_failed_attempts", {})
    auth.init_schema()
    auth.ensure_admin_password_exists()

    """WHEN 비밀번호를 한 번 틀리면"""
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        before = time.time()
        assert auth.verify_admin_password("틀린-비밀번호", client_key="3.3.3.3") is False
        after = time.time()

    """THEN 폐기 예정 경고 없이, 실패 기록은 시간대에 따라 몇 시간씩 어긋나지 않은 실제 시각(epoch 초)으로 남는다"""
    recorded = auth._failed_attempts["3.3.3.3"]
    assert len(recorded) == 1
    assert before <= recorded[0] <= after


def test_admin_device_registration_does_not_use_deprecated_utcnow(library):
    """GIVEN 관리자 기기 테이블이 준비되어 있을 때"""
    auth.init_schema()

    """WHEN 폐기 예정 경고를 오류로 다루는 상태에서 기기를 등록하고, 접속 시각을 갱신하면"""
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        device_id = auth.create_remembered_device(label="Chrome · Windows")
        auth.touch_device(device_id)

    """THEN 오류 없이 등록되고, 저장된 시각은 기존과 같은 시간대 표시 없는 ISO 문자열이다"""
    device = next(d for d in auth.list_remembered_devices() if d["device_id"] == device_id)
    assert datetime.fromisoformat(device["created_at"]).tzinfo is None
    assert datetime.fromisoformat(device["last_seen_at"]).tzinfo is None


def test_lockout_lifts_exactly_after_lockout_seconds_regardless_of_tz(library, seoul_tz, monkeypatch):
    """GIVEN 서버 시간대가 Asia/Seoul이고, 한 IP가 잠금 한도만큼 비밀번호를 틀렸을 때"""
    monkeypatch.setattr(auth, "_failed_attempts", {})
    auth.init_schema()
    password = auth.ensure_admin_password_exists()
    clock = {"now": 1_800_000_000.0}
    monkeypatch.setattr(auth.time, "time", lambda: clock["now"])
    for _ in range(auth.MAX_FAILED_ATTEMPTS):
        assert auth.verify_admin_password("틀린-비밀번호", client_key="4.4.4.4") is False

    """WHEN 잠금 시간이 끝나기 1초 전에 맞는 비밀번호를 넣으면"""
    clock["now"] += auth.LOCKOUT_SECONDS - 1

    """THEN 아직 잠겨 있어 거절된다"""
    assert auth.verify_admin_password(password, client_key="4.4.4.4") is False

    """WHEN 잠금 시간이 지난 직후에 맞는 비밀번호를 넣으면"""
    clock["now"] += 2

    """THEN 시간대 때문에 몇 시간씩 더 잠겨 있지 않고 바로 통과한다"""
    assert auth.verify_admin_password(password, client_key="4.4.4.4") is True
