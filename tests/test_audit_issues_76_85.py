"""
2026-12 점검 이슈(#76, #77, #79, #81, #82, #83, #85) 리그레션 테스트. 화면 쪽(#78, #80, #84, #81 편집 화면)은
tests/e2e/test_audit_issues_76_85.py에 있다.
"""

import asyncio
import errno
import os
import threading
from datetime import datetime

import pytest

from app import catalog, db, overlap, profile_time_restrictions as time_restrictions, profiles, scan, services
from conftest import make_chapter_zip


def _restore(client, **extra):
    return client.post("/api/restore", json={"version": 3, "progress": [], "app_settings": [], **extra})


def _day(day, start_hour, end_hour):
    return {"day_of_week": day, "start_minute": start_hour * 60, "end_minute": end_hour * 60}


def _scan():
    return asyncio.run(services.scan_all_platforms_incrementally())


def _only_series():
    (series,) = catalog.get_series_map().values()
    return series


# ── #76 차단 목록이 없는 옛 백업 ──────────────────────────────────────


def test_restoring_a_backup_without_blocked_series_keeps_the_current_blocks(client):
    """GIVEN 차단 시리즈가 있는 프로필 둘, 그중 하나만 담긴 옛 백업(차단 항목 자체가 없음)"""
    profiles.init_schema()
    kept = profiles.create_profile("남는 프로필")
    gone = profiles.create_profile("백업에 없는 프로필")
    profiles.set_blocked_series(kept["id"], ["s1"])
    profiles.set_blocked_series(gone["id"], ["s2"])
    row = next(p for p in profiles.export_all()["profiles"] if p["id"] == kept["id"])

    """WHEN 복원하면(백업의 허용 목록에는 지금 차단 중인 s1도 있다)"""
    response = _restore(
        client,
        profiles=[row],
        profile_allowed_series=[{"profile_id": kept["id"], "series_id": s} for s in ("s1", "s3")],
    )

    """THEN 복원된 프로필의 차단은 남고(차단이 우선), 백업에 없는 프로필의 차단은 남지 않는다"""
    assert response.status_code == 200
    assert profiles.get_blocked_series_ids(kept["id"]) == {"s1"}
    assert profiles.get_allowed_series_ids(kept["id"]) == {"s3"}
    assert profiles.get_blocked_series_ids(gone["id"]) == set()


def test_restoring_an_empty_blocked_list_still_clears_blocks(client):
    """GIVEN 차단 항목이 빈 목록으로 들어 있는 백업"""
    profiles.init_schema()
    profile = profiles.create_profile("p")
    profiles.set_blocked_series(profile["id"], ["s1"])

    """WHEN 복원하면 THEN 백업대로 차단이 없어진다"""
    assert _restore(client, profiles=profiles.export_all()["profiles"], profile_blocked_series=[]).status_code == 200
    assert profiles.get_blocked_series_ids(profile["id"]) == set()


# ── #77 플랫폼 폴더의 stat 오류 ───────────────────────────────────────


@pytest.mark.parametrize("code", [errno.ENOTCONN, errno.EIO, errno.EACCES])
def test_platform_stat_error_does_not_prune_its_series(library, monkeypatch, code):
    """GIVEN 한 번 스캔된 플랫폼이, 플랫폼 목록을 읽은 뒤 자기 차례 전에 stat 오류를 내게 된 상태"""
    make_chapter_zip(str(library / "네이버" / "웹툰" / "001.zip"))
    _scan()
    platform_path = os.path.join(str(library), "네이버")
    monkeypatch.setattr(scan, "list_platforms_with_status", lambda: (["네이버"], True))
    real_stat = os.stat

    def broken_stat(path, *args, **kwargs):
        if os.fspath(path) == platform_path:
            raise OSError(code, os.strerror(code), platform_path)
        return real_stat(path, *args, **kwargs)

    """WHEN 다시 스캔하면"""
    with monkeypatch.context() as m:
        m.setattr(os, "stat", broken_stat)
        _scan()

    """THEN 시리즈와 폴더 목록이 그대로 남는다"""
    assert [s["title"] for s in catalog.get_series_map().values()] == ["웹툰"]


def test_platform_folder_that_no_longer_exists_is_still_pruned(library, monkeypatch):
    """GIVEN 스캔된 뒤 폴더가 정말 없어진 플랫폼"""
    make_chapter_zip(str(library / "네이버" / "웹툰" / "001.zip"))
    _scan()
    monkeypatch.setattr(scan, "list_platforms_with_status", lambda: (["네이버"], True))
    os.remove(str(library / "네이버" / "웹툰" / "001.zip"))
    os.rmdir(str(library / "네이버" / "웹툰"))
    os.rmdir(str(library / "네이버"))

    """WHEN 다시 스캔하면 THEN 목록에서 빠진다"""
    _scan()
    assert catalog.get_series_map() == {}


# ── #79 회차 파일 하나를 못 읽음 ──────────────────────────────────────


def _unreadable(monkeypatch, *filenames):
    real_getmtime = os.path.getmtime

    def getmtime_or_fail(path):
        if os.path.basename(path) in filenames:
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_getmtime(path)

    real_stat = os.stat

    def stat_or_fail(path, *args, **kwargs):
        if isinstance(path, str) and os.path.basename(path) in filenames:
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "getmtime", getmtime_or_fail)
    monkeypatch.setattr(os, "stat", stat_or_fail)


def test_one_unreadable_chapter_does_not_hide_a_new_series(library, monkeypatch):
    """GIVEN 처음 보는 시리즈의 회차 하나를 못 읽는 상태"""
    for name in ("001.zip", "002.zip", "003.zip"):
        make_chapter_zip(str(library / "네이버" / "웹툰" / name))
    _unreadable(monkeypatch, "002.zip")

    """WHEN 스캔하면 THEN 읽을 수 있는 회차는 목록에 나온다"""
    _scan()
    assert [c["filename"] for c in _only_series()["chapters"]] == ["001.zip", "003.zip"]


def test_one_unreadable_chapter_keeps_its_previous_entry_and_new_chapters_appear(library, monkeypatch):
    """GIVEN 스캔돼 있던 시리즈에 새 회차가 추가됐고, 기존 회차 하나를 못 읽게 된 상태"""
    for name in ("001.zip", "002.zip"):
        make_chapter_zip(str(library / "네이버" / "웹툰" / name))
    _scan()
    make_chapter_zip(str(library / "네이버" / "웹툰" / "003.zip"))
    _unreadable(monkeypatch, "002.zip")

    """WHEN 다시 스캔하면 THEN 기존 회차는 남고 새 회차가 반영된다"""
    _scan()
    assert [c["filename"] for c in _only_series()["chapters"]] == ["001.zip", "002.zip", "003.zip"]


def test_series_with_every_chapter_unreadable_keeps_the_previous_entry(library, monkeypatch):
    """GIVEN 스캔돼 있던 시리즈의 모든 회차를 못 읽게 된 상태(마운트 오류 등)"""
    for name in ("001.zip", "002.zip"):
        make_chapter_zip(str(library / "네이버" / "웹툰" / name))
    _scan()
    before = _only_series()
    _unreadable(monkeypatch, "001.zip", "002.zip")

    """WHEN 다시 스캔하면 THEN 이전 항목이 그대로다"""
    _scan()
    assert _only_series() == before


# ── #81 자정 넘김 시간대 ──────────────────────────────────────────────


def _windows_of(profile_id):
    return [(w["day_of_week"], w["start_minute"] // 60, w["end_minute"] // 60)
            for w in time_restrictions.get_time_windows(profile_id)]


@pytest.mark.parametrize(
    "stored, expected",
    [
        # 다음 날에 창이 없으면 00:00~끝을 더하지 않는다(그 요일은 계속 무제한)
        ([_day(0, 22, 2)], [(0, 22, 24)]),
        # 다음 날에 창이 있으면 더한다
        ([_day(0, 22, 2), _day(1, 18, 21)], [(0, 22, 24), (1, 0, 2), (1, 18, 21)]),
        # 일요일 → 월요일 순환
        ([_day(6, 22, 2), _day(0, 18, 21)], [(0, 0, 2), (0, 18, 21), (6, 22, 24)]),
        # 겹치면 합친다
        ([_day(0, 22, 2), _day(1, 1, 5)], [(0, 22, 24), (1, 0, 5)]),
        # 연속한 자정 넘김: 판단은 변환 전 원본 기준
        ([_day(0, 22, 2), _day(1, 23, 1)], [(0, 22, 24), (1, 0, 2), (1, 23, 24)]),
        # 예전 화면의 끝 00:00(0)은 자정이지 넘김이 아니다
        ([_day(0, 19, 0)], [(0, 19, 24)]),
    ],
)
def test_stored_overnight_windows_are_split(library, stored, expected):
    """GIVEN 저장돼 있는 시간대"""
    time_restrictions.init_schema()
    time_restrictions.set_time_windows("p1", stored)

    """WHEN 마이그레이션하면(두 번 돌려도) THEN 두 요일의 구간으로 나뉜다"""
    time_restrictions.migrate_overnight_windows()
    time_restrictions.migrate_overnight_windows()
    assert _windows_of("p1") == expected


def test_server_start_splits_stored_overnight_windows(library, monkeypatch):
    """GIVEN 예전에 저장한 월 22:00~02:00"""
    from app import main

    time_restrictions.init_schema()
    time_restrictions.set_time_windows("p1", [_day(0, 22, 2)])
    monkeypatch.setattr(main, "PROFILES_ENABLED", True)

    """WHEN 서버가 시작하면 THEN 월요일 밤에 읽을 수 있다"""
    main._init_schemas()
    assert time_restrictions.is_within_allowed_time("p1", now=datetime(2026, 1, 5, 23, 0)) is True


def test_restoring_overnight_windows_splits_them(client):
    """GIVEN 자정 넘김 시간대가 든 백업"""
    rows = [{"profile_id": "p1", **_day(0, 22, 2)}, {"profile_id": "p1", **_day(1, 18, 21)}]

    """WHEN 복원하면 THEN 나뉘어 저장된다"""
    assert _restore(client, profile_time_windows=rows).status_code == 200
    assert _windows_of("p1") == [(0, 22, 24), (1, 0, 2), (1, 18, 21)]


def test_new_overnight_input_is_split_before_saving(library):
    """GIVEN 새로 입력한 일요일 22:00~02:00 + 월요일 18~21시"""
    cleaned = time_restrictions.validate_windows([_day(6, 22, 2), _day(0, 18, 21)])

    """THEN 저장할 목록이 요일 안의 구간으로 나뉘어 있다"""
    assert cleaned == [_day(0, 0, 2), _day(0, 18, 21), _day(6, 22, 24)]


# ── #82 같은 이름으로 교체한 회차 ─────────────────────────────────────


def _two_chapters(library):
    paths = [str(library / "네이버" / "웹툰" / name) for name in ("001.zip", "002.zip")]
    for path in paths:
        make_chapter_zip(path)
    _scan()
    return paths, _only_series()["chapters"]


def _replace(path):
    make_chapter_zip(path, page_count=5)
    later = os.stat(path).st_mtime + 60
    os.utime(path, (later, later))


@pytest.mark.parametrize("replaced", [0, 1])
def test_replaced_chapter_is_recomputed_by_the_reader(client, library, monkeypatch, replaced):
    """GIVEN 겹침 값이 한 번 계산·저장된 두 회차"""
    paths, chapters = _two_chapters(library)
    values = iter([2, 0])
    monkeypatch.setattr(overlap, "compute_overlap_pages", lambda *_: next(values))
    url = f"/api/chapters/{chapters[1]['id']}/overlap"
    assert client.get(url).json() == {"skip_pages": 2}
    assert client.get(url).json() == {"skip_pages": 2}  # 그대로면 다시 계산하지 않는다

    """WHEN 이전 화나 다음 화를 같은 이름으로 다시 받으면 THEN 새로 계산한다"""
    _replace(paths[replaced])
    assert client.get(url).json() == {"skip_pages": 0}


def test_replaced_chapter_is_recomputed_by_precompute_after_rescan(library, monkeypatch):
    """GIVEN 사전계산이 끝난 두 회차"""
    paths, chapters = _two_chapters(library)
    calls = []
    monkeypatch.setattr(overlap, "compute_overlap_pages", lambda *a: calls.append(a) or 0)
    asyncio.run(overlap.precompute_overlaps())
    asyncio.run(overlap.precompute_overlaps())
    assert len(calls) == 1

    """WHEN 파일을 교체하고 재스캔하면 THEN 다시 계산한다"""
    _replace(paths[0])
    _scan()
    asyncio.run(overlap.precompute_overlaps())
    assert len(calls) == 2


@pytest.mark.parametrize("computed_at, kept", [("2999-01-01T00:00:00+00:00", True), ("2000-01-01T00:00:00+00:00", False)])
def test_cache_saved_before_signatures_is_kept_only_if_files_are_older(library, monkeypatch, computed_at, kept):
    """GIVEN 파일 정보 없이 저장돼 있던 예전 캐시"""
    paths, chapters = _two_chapters(library)
    prev_id, next_id = chapters[0]["id"], chapters[1]["id"]
    with db.db_connection() as conn:
        conn.execute(
            "INSERT INTO chapter_overlap (next_chapter_id, prev_chapter_id, skip_pages, computed_at) VALUES (?, ?, 2, ?)",
            (next_id, prev_id, computed_at),
        )
        conn.commit()

    """THEN 계산 뒤에 파일이 바뀌지 않았으면 그대로 쓰고, 바뀌었으면 버린다"""
    signature = scan.pair_signature(scan.file_signature(paths[0]), scan.file_signature(paths[1]))
    assert db.get_cached_overlap(next_id, prev_id, signature) == (2 if kept else None)


def test_old_database_gets_the_signature_column(library):
    """GIVEN 파일 정보 열이 없는 예전 DB"""
    with db.db_connection() as conn:
        conn.execute("DROP TABLE chapter_overlap")
        conn.execute(
            "CREATE TABLE chapter_overlap (next_chapter_id TEXT PRIMARY KEY, prev_chapter_id TEXT NOT NULL, "
            "skip_pages INTEGER NOT NULL, computed_at TEXT NOT NULL)"
        )
        conn.commit()

    """WHEN 다시 초기화하면 THEN 저장과 조회가 된다"""
    db.init_schema()
    db.set_cached_overlap("n", "p", 1, "sig")
    assert db.get_cached_overlap("n", "p", "sig") == 1
    assert db.get_cached_overlap("n", "p", "other") is None


# ── #83 멈춘 읽기 ────────────────────────────────────────────────────


def test_a_read_that_never_returns_does_not_block_later_precompute(library, monkeypatch):
    """GIVEN 네트워크 드라이브 플랫폼의 읽기가 영영 돌아오지 않고, 로컬 플랫폼에도 계산할 것이 있는 상태"""
    for platform in ("원격", "로컬"):
        for name in ("001.zip", "002.zip"):
            make_chapter_zip(str(library / platform / "웹툰" / name))
    monkeypatch.setenv("SLOW_PLATFORMS", "원격")
    _scan()
    catalog._state["series"] = dict(
        sorted(catalog._state["series"].items(), key=lambda item: item[1]["platform"] != "원격")
    )
    monkeypatch.setattr(services, "scan_timeout_for", lambda platform: 0.2)
    monkeypatch.setattr(overlap, "_timed_out_pairs", set())
    release = threading.Event()
    real_read = overlap.read_overlap_inputs

    def hanging_read(prev_path, next_path):
        if "원격" in prev_path:
            release.wait(10)
        return real_read(prev_path, next_path)

    monkeypatch.setattr(overlap, "read_overlap_inputs", hanging_read)

    async def run():
        try:
            """WHEN 사전계산하면"""
            await asyncio.wait_for(overlap.precompute_overlaps(), timeout=5)
            """THEN 원격 읽기를 기다리지 않고 끝나며 로컬 전환은 계산된다"""
            return overlap._precompute_lock.locked()
        finally:
            release.set()

    assert asyncio.run(run()) is False
    local = next(s for s in catalog.get_series_map().values() if s["platform"] == "로컬")
    assert db.get_cached_overlap(local["chapters"][1]["id"], local["chapters"][0]["id"]) is not None


# ── #85 스캔 중 복원 ─────────────────────────────────────────────────


def test_restore_applies_excluded_list_even_when_joining_a_running_scan(client, library, monkeypatch):
    """GIVEN 시리즈가 이미 스캔됐고, 복원의 재스캔은 진행 중인 스캔에 합류해 폴더를 다시 읽지 않는 상태"""
    make_chapter_zip(str(library / "네이버" / "웹툰" / "001.zip"))
    client.post("/api/rescan")

    async def joined_scan():
        return {}, {}

    monkeypatch.setattr(services, "scan_all_platforms_incrementally", joined_scan)
    excluded = '[{"platform": "네이버", "series": "웹툰"}]'

    """WHEN 그 시리즈를 제외한 백업을 복원하면 THEN 바로 제외로 바뀐다"""
    assert _restore(client, app_settings=[{"key": db._EXCLUDED_SERIES_SETTING_KEY, "value": excluded}]).status_code == 200
    assert _only_series()["excluded"] is True

    """AND 제외가 없는 백업을 복원하면 다시 보인다"""
    assert _restore(client, app_settings=[]).status_code == 200
    assert _only_series()["excluded"] is False


# ── PR #86 리뷰 지적 ─────────────────────────────────────────────────


def test_saved_overlap_is_used_when_the_previous_file_was_moved_away(client, library, monkeypatch):
    """GIVEN 겹침 값이 저장된 두 회차에서, 읽은 이전 화 파일이 옮겨진 상태(재스캔 전)"""
    paths, chapters = _two_chapters(library)
    monkeypatch.setattr(overlap, "compute_overlap_pages", lambda *_: 2)
    url = f"/api/chapters/{chapters[1]['id']}/overlap"
    assert client.get(url).json() == {"skip_pages": 2}
    os.remove(paths[0])

    """WHEN 다음 화의 겹침을 조회하면 THEN 저장된 값을 쓴다"""
    assert client.get(url).json() == {"skip_pages": 2}


def _cover_targets(library, monkeypatch, slow="원격"):
    for platform, title in ((slow, "가"), (slow, "나"), ("로컬", "다")):
        make_chapter_zip(str(library / platform / title / "001.zip"))
    monkeypatch.setenv("SLOW_PLATFORMS", slow)
    for platform in (slow, "로컬"):
        for _, series_entry, chapters_map in scan.iter_platform_series_streaming(platform):
            catalog.add_series(series_entry, chapters_map)


def test_covers_are_not_read_from_a_platform_with_a_hung_overlap_read(library, monkeypatch):
    """GIVEN 네트워크 플랫폼의 겹침 읽기가 아직 돌아오지 않은 상태"""
    _cover_targets(library, monkeypatch)
    asked = []

    async def fake_ensure(series):
        asked.append(series["platform"])

    monkeypatch.setattr(services, "ensure_cover_cached", fake_ensure)

    async def run():
        overlap._hung_reads["원격"] = asyncio.get_running_loop().create_future()
        await services.precompute_covers()

    """WHEN 커버를 사전 생성하면 THEN 그 플랫폼에는 읽기를 보내지 않는다"""
    asyncio.run(run())
    assert asked == ["로컬"]


def test_a_timed_out_cover_skips_the_rest_of_that_network_platform(library, monkeypatch):
    """GIVEN 네트워크 플랫폼의 커버 읽기가 제한 시간을 넘기는 상태"""
    _cover_targets(library, monkeypatch)
    asked = []

    async def fake_ensure(series):
        asked.append(series["platform"])
        if series["platform"] == "원격":
            await asyncio.sleep(1)

    monkeypatch.setattr(services, "ensure_cover_cached", fake_ensure)
    monkeypatch.setattr(services, "scan_timeout_for", lambda platform: 0.05)

    """WHEN 커버를 사전 생성하면 THEN 그 플랫폼은 한 번만 시도하고 다른 플랫폼은 계속한다"""
    asyncio.run(services.precompute_covers())
    assert sorted(asked) == ["로컬", "원격"]


def test_an_always_slow_cover_does_not_starve_the_ones_after_it(library, monkeypatch):
    """GIVEN 네트워크 플랫폼의 첫 시리즈 커버가 늘 제한 시간을 넘기는 상태"""
    _cover_targets(library, monkeypatch)
    slow_series = [s for s in catalog.get_series_map().values() if s["platform"] == "원격"]
    asked = []

    async def fake_ensure(series):
        asked.append(series["title"])
        if series["id"] == slow_series[0]["id"]:
            await asyncio.sleep(1)

    monkeypatch.setattr(services, "ensure_cover_cached", fake_ensure)
    monkeypatch.setattr(services, "scan_timeout_for", lambda platform: 0.05)

    async def run():
        await services.precompute_covers()
        asked.clear()
        await services.precompute_covers()

    """WHEN 사전 생성을 두 번 돌리면 THEN 두 번째에는 늘 느린 것을 맨 뒤로 보내 뒤 시리즈도 시도한다"""
    asyncio.run(run())
    assert slow_series[1]["title"] in asked
    assert asked[-1] == slow_series[0]["title"]
