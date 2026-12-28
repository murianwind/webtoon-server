"""
주간 점검 이슈(2026-12) 재현 테스트 - 스캔, 겹침 캐시, 진행률, 복원.

#44 복원 파일에 키가 없으면 해당 데이터가 전부 삭제됨
#45 읽을 수 없는 회차 파일 하나가 플랫폼의 나머지 스캔을 중단시킴
#46 안읽음 처리 후 읽지 않은 앞 회차들이 읽음으로 바뀔 수 있음
#47 겹침 계산 실패가 '겹침 없음'으로 영구 캐시됨
#48 이전 회차가 바뀌어도 옛 겹침 값을 계속 사용함
#49 겹침 사전계산이 네트워크 파일을 기본 스레드풀에서 제한 시간 없이 읽음
#51 마지막 회차 파일이 없으면 진행률 저장이 500으로 실패함
#53 삭제하거나 이름을 바꾼 플랫폼의 시리즈가 재스캔 후에도 남음
#56 폴더 탐색 오류를 무시한 채 완주로 처리해 시리즈가 목록에서 사라짐
"""

import asyncio
import os
import shutil
import time

from app import catalog, db, overlap, scan, services
from conftest import make_chapter_zip


def _titles(client):
    return sorted(s["title"] for s in client.get("/api/series").json())


def _chapters(client, series_id):
    return client.get(f"/api/series/{series_id}/chapters").json()["chapters"]


# ── #44 복원 ──────────────────────────────────────────────────────────────


def test_restore_without_backup_keys_is_rejected_and_changes_nothing(client):
    """GIVEN 설정이 저장돼 있을 때"""
    db.set_setting("existing_key", "keep")

    """WHEN 백업 파일이 아닌 JSON(필수 항목 없음)을 복원하면"""
    responses = [client.post("/api/restore", json=payload) for payload in ({}, {"version": 3}, {"progress": [], "app_settings": []})]

    """THEN 400으로 거절하고 기존 데이터는 그대로다"""
    assert [r.status_code for r in responses] == [400, 400, 400]
    assert db.get_setting("existing_key") == "keep"


def test_restore_keeps_data_for_keys_missing_from_an_older_backup(client, library):
    """GIVEN 회차 읽음 기록이 있을 때"""
    make_chapter_zip(str(library / "naver" / "복원웹툰" / "001.zip"))
    make_chapter_zip(str(library / "naver" / "복원웹툰" / "002.zip"))
    client.post("/api/rescan")
    series_id = client.get("/api/series").json()[0]["id"]
    chapters = _chapters(client, series_id)
    db.mark_chapters_read(series_id, [chapters[0]["id"]])

    """WHEN 읽음 기록 항목이 없던 옛 버전(v1) 백업을 복원하면"""
    r = client.post("/api/restore", json={"version": 1, "progress": [], "app_settings": [{"key": "k", "value": "v"}]})

    """THEN 백업에 있는 설정은 교체되고, 백업에 없는 읽음 기록은 지우지 않고 그대로 둔다"""
    assert r.status_code == 200
    assert db.get_setting("k") == "v"
    assert db.get_read_chapter_ids(series_id) == {chapters[0]["id"]}


# ── #45 / #56 스캔 오류 ──────────────────────────────────────────────────


def test_unreadable_chapter_file_skips_only_that_series(client, library):
    """GIVEN 한 플랫폼에 시리즈 셋이 있고 모두 한 번 스캔된 상태"""
    for title in ("가웹툰", "나웹툰", "다웹툰"):
        make_chapter_zip(str(library / "naver" / title / "001.zip"))
    client.post("/api/rescan")
    assert _titles(client) == ["가웹툰", "나웹툰", "다웹툰"]

    """WHEN 가운데 시리즈에 읽을 수 없는 회차 파일(끊긴 링크)이 생기고 새 시리즈가 추가된 뒤 다시 스캔하면"""
    os.symlink(str(library / "없는파일.zip"), str(library / "naver" / "나웹툰" / "002.zip"))
    make_chapter_zip(str(library / "naver" / "라웹툰" / "001.zip"))
    client.post("/api/rescan")

    """THEN 나머지 폴더 스캔은 계속돼 새 시리즈가 반영되고, 읽지 못한 시리즈도 기존 항목이 그대로 남는다"""
    assert _titles(client) == ["가웹툰", "나웹툰", "다웹툰", "라웹툰"]


def test_folder_listing_error_prevents_pruning(client, library, monkeypatch):
    """GIVEN 두 시리즈가 스캔된 상태"""
    make_chapter_zip(str(library / "naver" / "가웹툰" / "001.zip"))
    make_chapter_zip(str(library / "naver" / "묶음" / "나웹툰" / "001.zip"))
    client.post("/api/rescan")
    assert _titles(client) == ["가웹툰", "나웹툰"]

    """WHEN 다음 스캔에서 하위 폴더 하나('묶음')의 목록을 읽지 못하면(os.walk가 오류를 onerror로 넘김)"""
    real_walk = os.walk

    def walk_with_error(top, onerror=None, **kwargs):
        for dirpath, dirnames, filenames in real_walk(top, onerror=onerror, **kwargs):
            if "묶음" in dirnames:
                dirnames.remove("묶음")
                if onerror is not None:  # os.walk 기본값(onerror 없음)은 오류를 조용히 건너뛴다 - 그 동작을 그대로 흉내 낸다
                    onerror(PermissionError(13, "Permission denied", os.path.join(dirpath, "묶음")))
            yield dirpath, dirnames, filenames

    monkeypatch.setattr(scan.os, "walk", walk_with_error)
    client.post("/api/rescan")

    """THEN 못 읽은 폴더 아래 시리즈는 지워진 것으로 정리되지 않고 목록에 남는다"""
    assert _titles(client) == ["가웹툰", "나웹툰"]


def test_an_always_unreadable_folder_still_lets_deleted_series_be_pruned(client, library, monkeypatch):
    """GIVEN 시리즈 셋이 스캔됐고 그중 하나는 늘 목록을 못 읽는 폴더('묶음') 아래에 있는 상황"""
    make_chapter_zip(str(library / "naver" / "가웹툰" / "001.zip"))
    make_chapter_zip(str(library / "naver" / "다웹툰" / "001.zip"))
    make_chapter_zip(str(library / "naver" / "묶음" / "나웹툰" / "001.zip"))
    client.post("/api/rescan")
    real_walk = os.walk

    def walk_with_error(top, onerror=None, **kwargs):
        for dirpath, dirnames, filenames in real_walk(top, onerror=onerror, **kwargs):
            if "묶음" in dirnames:
                dirnames.remove("묶음")
                if onerror is not None:
                    onerror(PermissionError(13, "Permission denied", os.path.join(dirpath, "묶음")))
            yield dirpath, dirnames, filenames

    monkeypatch.setattr(scan.os, "walk", walk_with_error)

    """WHEN 다른 시리즈 하나(다웹툰)를 지우고 다시 스캔하면"""
    shutil.rmtree(str(library / "naver" / "다웹툰"))
    client.post("/api/rescan")

    """THEN 지운 시리즈는 정리되고, 못 읽은 폴더 아래 시리즈는 그대로 남는다"""
    assert _titles(client) == ["가웹툰", "나웹툰"]


# ── #53 지워진 플랫폼 ─────────────────────────────────────────────────────


def test_series_of_a_renamed_platform_are_removed_after_rescan(client, library):
    """GIVEN 두 플랫폼의 시리즈가 스캔된 상태"""
    make_chapter_zip(str(library / "naver" / "가웹툰" / "001.zip"))
    make_chapter_zip(str(library / "kakao" / "나웹툰" / "001.zip"))
    client.post("/api/rescan")

    """WHEN 플랫폼 폴더 하나의 이름을 바꾸고 다시 스캔하면"""
    os.rename(str(library / "kakao"), str(library / "카카오"))
    client.post("/api/rescan")

    """THEN 옛 플랫폼의 시리즈와 폴더 목록은 사라지고 새 이름으로 한 번만 보인다"""
    series = client.get("/api/series").json()
    assert sorted((s["platform"], s["title"]) for s in series) == [("naver", "가웹툰"), ("카카오", "나웹툰")]
    assert ("kakao", "나웹툰") not in catalog.get_all_folder_refs()


def test_platforms_are_not_pruned_when_the_library_listing_is_empty(client, library):
    """GIVEN 시리즈가 스캔된 상태"""
    make_chapter_zip(str(library / "naver" / "가웹툰" / "001.zip"))
    client.post("/api/rescan")

    """WHEN 라이브러리 폴더가 잠깐 비어 보이는 상태(마운트 빠짐 등)로 다시 스캔하면"""
    shutil.move(str(library / "naver"), str(library.parent / "naver_backup"))
    client.post("/api/rescan")

    """THEN 목록을 통째로 지우지 않고 기존 시리즈를 그대로 둔다"""
    assert _titles(client) == ["가웹툰"]


# ── #46 예전 진행률 옮기기는 한 번만 ─────────────────────────────────────


def test_unreading_every_chapter_does_not_mark_earlier_chapters_read_again(client, library):
    """GIVEN 회차 셋 중 3화만 읽음 기록이 있고 이어보기도 3화인 상태(읽음 기록이 있으니 옛 진행률 옮기기는 이미 끝남)"""
    for name in ("001.zip", "002.zip", "003.zip"):
        make_chapter_zip(str(library / "naver" / "가웹툰" / name))
    client.post("/api/rescan")
    series_id = client.get("/api/series").json()[0]["id"]
    chapters = _chapters(client, series_id)
    client.post(f"/api/series/{series_id}/chapters/{chapters[2]['id']}/toggle-read")
    client.get("/api/series")  # 목록을 한 번 열어 옮기기 판단을 거친 상태

    """WHEN 3화를 다시 안 읽음으로 돌려 읽음 기록이 비게 되고 목록을 다시 열면"""
    client.post(f"/api/series/{series_id}/chapters/{chapters[2]['id']}/toggle-read")
    client.get("/api/series")

    """THEN 1·2화는 그대로 안 읽음이다(옮기기가 다시 돌아 앞 회차를 읽음으로 채우지 않는다)"""
    assert [c["read"] for c in _chapters(client, series_id)] == [False, False, False]


def test_legacy_progress_is_still_migrated_once(client, library):
    """GIVEN 예전 버전처럼 진행률(2화 읽는 중)만 있고 읽음 기록은 없는 시리즈"""
    for name in ("001.zip", "002.zip", "003.zip"):
        make_chapter_zip(str(library / "naver" / "옛웹툰" / name))
    client.post("/api/rescan")
    series_id = client.get("/api/series").json()[0]["id"]
    chapters = _chapters(client, series_id)
    db.set_progress(series_id, chapters[1]["id"], 1, 0)
    db.clear_all_read_chapters(series_id)
    with db.db_connection() as conn:
        conn.execute("DELETE FROM legacy_progress_migrated")
        conn.commit()

    """WHEN 목록을 열면"""
    client.get("/api/series")

    """THEN 예전처럼 1화가 읽음으로 옮겨진다"""
    assert db.get_read_chapter_ids(series_id) == {chapters[0]["id"]}


def test_unread_state_survives_backup_and_restore(client, library):
    """GIVEN 3화만 읽음이었다가 3화를 안 읽음으로 돌려 읽음 기록이 비어 있는 시리즈(이어보기는 3화 0페이지)"""
    for name in ("001.zip", "002.zip", "003.zip"):
        make_chapter_zip(str(library / "naver" / "가웹툰" / name))
    client.post("/api/rescan")
    series_id = client.get("/api/series").json()[0]["id"]
    chapters = _chapters(client, series_id)
    client.post(f"/api/series/{series_id}/chapters/{chapters[2]['id']}/toggle-read")
    client.get("/api/series")
    client.post(f"/api/series/{series_id}/chapters/{chapters[2]['id']}/toggle-read")

    """WHEN 백업을 받아 복원한 뒤 목록을 열면"""
    backup = client.get("/api/backup").json()
    assert client.post("/api/restore", json=backup).status_code == 200
    client.get("/api/series")

    """THEN 1·2화는 계속 안 읽음이다(옮김 표시가 백업과 함께 돌아와 옛 진행률 옮기기가 다시 돌지 않는다)"""
    assert [c["read"] for c in _chapters(client, series_id)] == [False, False, False]


# ── #47 / #48 / #49 겹침 캐시 ────────────────────────────────────────────


def _two_chapter_series(client, library):
    # 재스캔 뒤의 백그라운드 사전계산이 같은 회차 쌍을 먼저 캐시에 넣으면 아래 테스트들의 전제(캐시 없음/지정한 값)가 깨진다
    db.set_setting("overlap_precompute_enabled", "false")
    make_chapter_zip(str(library / "naver" / "겹침웹툰" / "001.zip"))
    make_chapter_zip(str(library / "naver" / "겹침웹툰" / "003.zip"))
    client.post("/api/rescan")
    series_id = client.get("/api/series").json()[0]["id"]
    return series_id, _chapters(client, series_id)


def test_failed_overlap_computation_is_not_cached(client, library, monkeypatch):
    """GIVEN 겹침 계산이 실패하는 상황(파일을 읽지 못함)"""
    series_id, chapters = _two_chapter_series(client, library)
    monkeypatch.setattr(overlap.zipfile, "ZipFile", lambda *a, **k: (_ for _ in ()).throw(OSError("read error")))

    """WHEN 리더가 겹침을 물으면"""
    r = client.get(f"/api/chapters/{chapters[1]['id']}/overlap")

    """THEN 이번에는 건너뛰지 않고(0) 결과를 캐시에 남기지 않는다(다음에 다시 계산)"""
    assert r.json() == {"skip_pages": 0}
    assert db.get_cached_overlap(chapters[1]["id"], chapters[0]["id"]) is None
    assert overlap.compute_overlap_pages("없는.zip", "없는2.zip") is None


def test_cached_overlap_is_ignored_when_the_previous_chapter_changes(client, library, monkeypatch):
    """GIVEN 1화→3화 겹침이 3페이지로 캐시된 상태"""
    series_id, chapters = _two_chapter_series(client, library)
    db.set_cached_overlap(chapters[1]["id"], chapters[0]["id"], 2)
    assert client.get(f"/api/chapters/{chapters[1]['id']}/overlap").json() == {"skip_pages": 2}

    """WHEN 사이에 빠졌던 2화가 채워져 3화의 이전 회차가 바뀌면"""
    make_chapter_zip(str(library / "naver" / "겹침웹툰" / "002.zip"))
    client.post("/api/rescan")
    chapters = _chapters(client, series_id)
    calls = []
    monkeypatch.setattr(overlap, "compute_overlap_pages", lambda prev, nxt: calls.append((prev, nxt)) or 0)

    """THEN 옛 값을 쓰지 않고 새 이전 회차(2화)와 다시 계산한다"""
    assert client.get(f"/api/chapters/{chapters[2]['id']}/overlap").json() == {"skip_pages": 0}
    assert (catalog.get_chapter_zip_path(chapters[1]["id"]), catalog.get_chapter_zip_path(chapters[2]["id"])) in calls


def test_precompute_uses_platform_io_and_gives_up_on_a_stalled_platform(library, monkeypatch):
    """GIVEN 네트워크 드라이브로 지정한 플랫폼에 회차 전환이 셋 있고, 첫 전환의 파일 읽기가 제한 시간을 넘긴 뒤 늦게 끝나는 상황"""
    monkeypatch.setenv("SLOW_PLATFORMS", "원드라이브")
    for name in ("001.zip", "002.zip", "003.zip", "004.zip"):
        make_chapter_zip(str(library / "원드라이브" / "느린웹툰" / name))
    # 스캔 뒤 자동 사전계산이 먼저 돌지 않도록 서버를 띄우지 않고 카탈로그만 채운다
    for _, series_entry, chapters_map in scan.iter_platform_series_streaming("원드라이브"):
        catalog.add_series(series_entry, chapters_map)
    chapters = next(iter(catalog.get_series_map().values()))["chapters"]
    pairs = list(zip(chapters, chapters[1:]))
    used_platforms = []
    real_run = services.run_platform_io

    async def tracking_run(platform, func, *args):
        used_platforms.append(platform)
        return await real_run(platform, func, *args)

    def read(prev, nxt):
        if prev == pairs[0][0]["path"]:
            time.sleep(0.5)  # 늘 제한 시간(0.2초)을 넘기는 전환
        return [], [], 1

    monkeypatch.setattr(services, "run_platform_io", tracking_run)
    monkeypatch.setattr(services, "scan_timeout_for", lambda platform: 0.2)
    monkeypatch.setattr(overlap, "read_overlap_inputs", read)

    def cached():
        return [db.get_cached_overlap(b["id"], a["id"]) for a, b in pairs]

    async def run():
        """WHEN 사전계산을 한 번 돌리면"""
        await overlap.precompute_overlaps()

        """THEN 파일 작업은 플랫폼 전용 풀(run_platform_io)로 가고, 읽기를 기다리지 않고 그 플랫폼의 나머지는 건너뛴다"""
        assert used_platforms == ["원드라이브"]
        assert cached() == [None, None, None]

        """AND 늦게 읽힌 첫 전환은 계산해 저장한다"""
        await asyncio.sleep(0.8)
        assert cached() == [0, None, None]

        """WHEN 다시 돌리면 THEN 남은 뒤 전환들이 계산된다(저장된 첫 전환은 다시 계산하지 않는다)"""
        await overlap.precompute_overlaps()
        assert cached() == [0, 0, 0]
        assert used_platforms == ["원드라이브"] * 3

    asyncio.run(run())


def test_a_timed_out_overlap_that_fails_is_skipped_from_then_on(library, monkeypatch):
    """GIVEN 네트워크 드라이브 플랫폼에서 첫 전환의 읽기가 제한 시간을 넘기고 끝내 실패하는 상황"""
    monkeypatch.setenv("SLOW_PLATFORMS", "원드라이브")
    for name in ("001.zip", "002.zip", "003.zip"):
        make_chapter_zip(str(library / "원드라이브" / "실패웹툰" / name))
    for _, series_entry, chapters_map in scan.iter_platform_series_streaming("원드라이브"):
        catalog.add_series(series_entry, chapters_map)
    chapters = next(iter(catalog.get_series_map().values()))["chapters"]
    first_prev = chapters[0]["path"]
    calls = []

    def read(prev, nxt):
        calls.append(prev)
        if prev == first_prev:
            time.sleep(0.3)
            return None  # 읽기 실패
        return [], [], 1

    monkeypatch.setattr(services, "scan_timeout_for", lambda platform: 0.1)
    monkeypatch.setattr(overlap, "read_overlap_inputs", read)

    async def run():
        """WHEN 사전계산을 두 번 돌리면(두 번째는 멈췄던 읽기가 끝난 뒤)"""
        await overlap.precompute_overlaps()
        await asyncio.sleep(0.4)
        await overlap.precompute_overlaps()

    asyncio.run(run())

    """THEN 실패한 첫 전환은 두 번째부터 건너뛰고, 뒤 전환은 계산된다"""
    assert calls.count(first_prev) == 1
    assert db.get_cached_overlap(chapters[2]["id"], chapters[1]["id"]) == 0


def test_local_platform_overlap_has_no_time_limit(library, monkeypatch):
    """GIVEN 로컬 플랫폼(네트워크 드라이브 아님)의 느린 계산"""
    make_chapter_zip(str(library / "naver" / "느린웹툰" / "001.zip"))
    make_chapter_zip(str(library / "naver" / "느린웹툰" / "002.zip"))
    for _, series_entry, chapters_map in scan.iter_platform_series_streaming("naver"):
        catalog.add_series(series_entry, chapters_map)
    monkeypatch.setattr(services, "scan_timeout_for", lambda platform: 0.05)
    monkeypatch.setattr(overlap, "compute_overlap_pages", lambda prev, nxt: time.sleep(0.2) or 1)

    """WHEN 사전계산을 돌리면 THEN 제한 시간 없이 끝까지 기다려 결과를 캐시한다"""
    asyncio.run(overlap.precompute_overlaps())
    chapters = next(iter(catalog.get_series_map().values()))["chapters"]
    assert db.get_cached_overlap(chapters[1]["id"], chapters[0]["id"]) == 1


# ── #51 진행률 저장 ──────────────────────────────────────────────────────


def test_progress_on_last_chapter_whose_file_is_gone_is_still_saved(client, library):
    """GIVEN 마지막 회차 파일이 지워졌는데 재스캔 전인 상태"""
    make_chapter_zip(str(library / "naver" / "가웹툰" / "001.zip"))
    make_chapter_zip(str(library / "naver" / "가웹툰" / "002.zip"))
    client.post("/api/rescan")
    series_id = client.get("/api/series").json()[0]["id"]
    chapters = _chapters(client, series_id)
    os.remove(str(library / "naver" / "가웹툰" / "002.zip"))

    """WHEN 마지막 회차의 진행률을 저장하면"""
    r = client.put(f"/api/series/{series_id}/progress", json={"chapter_id": chapters[1]["id"], "page_index": 1})

    """THEN 500이 아니라 받은 위치 그대로 저장된다(완독 판정만 건너뜀)"""
    assert r.status_code == 200
    assert db.get_progress(series_id)["page_index"] == 1
    assert db.get_progress(series_id)["chapter_id"] == chapters[1]["id"]
