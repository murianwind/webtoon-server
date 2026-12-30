"""
회차 번호가 건너뛴 웹툰(예: 1-2-3-7-9)의 이어보기 규칙.

약속:
  1) 회차 번호(파일명 맨 앞 숫자)가 1보다 크게 뛰면 그 사이에서 끊긴다. 회차 목록 응답의 segment는
     끊기지 않고 이어진 구간 번호이고(0부터), 구간이 같으면 스크롤로 이어서 읽을 수 있다.
  2) 같은 번호의 분할 회차와, 번호 없는 파일(번외편 등)은 끊김을 만들지 않는다.
  3) 빈 회차가 채워져 다시 이어지면, 재스캔 뒤 같은 구간이 된다.
  4) 구간의 마지막 회차를 끝까지 읽으면 마지막 화처럼 읽음 처리되고, 이어보기는 다음 구간으로 넘어가지 않는다.
"""

import asyncio
import os

from app import chapter_gaps, db, overlap
from conftest import make_chapter_zip

SERIES = "테스트웹툰"


def _add(library, *numbers):
    for n in numbers:
        make_chapter_zip(str(library / "naver" / SERIES / f"{n:03d} {SERIES} {n}화.zip"))


def _chapters(client):
    sid = client.get("/api/series").json()[0]["id"]
    return sid, client.get(f"/api/series/{sid}/chapters").json()["chapters"]


def _segments(chapters):
    return [c["segment"] for c in chapters]


def test_skipped_numbers_split_chapters_into_segments(client, library):
    """GIVEN 회차가 1-2-3-7-9로 저장된 웹툰"""
    _add(library, 1, 2, 3, 7, 9)
    client.post("/api/rescan")

    """WHEN 회차 목록을 조회하면"""
    _, chapters = _chapters(client)

    """THEN 1~3이 첫 구간, 7과 9는 각각 다음 구간이다"""
    assert _segments(chapters) == [0, 0, 0, 1, 2]


def test_filled_gap_joins_segments_after_rescan(client, library):
    """GIVEN 1-2-3-7-9 웹툰에 4,5,6이 새로 채워졌을 때"""
    _add(library, 1, 2, 3, 7, 9)
    client.post("/api/rescan")
    _add(library, 4, 5, 6)

    """WHEN 재스캔하면"""
    client.post("/api/rescan")
    _, chapters = _chapters(client)

    """THEN 1~7이 한 구간이 되고 9만 떨어져 있다"""
    assert _segments(chapters) == [0] * 7 + [1]


def test_split_chapters_with_same_number_stay_connected(client, library):
    """GIVEN 2화가 두 파일로 나뉘어 같은 번호로 저장된 웹툰"""
    folder = library / "naver" / SERIES
    make_chapter_zip(str(folder / "001 1화.zip"))
    make_chapter_zip(str(folder / "002 2화 상.zip"))
    make_chapter_zip(str(folder / "002 2화 하.zip"))
    make_chapter_zip(str(folder / "003 3화.zip"))
    client.post("/api/rescan")

    """WHEN 회차 목록을 조회하면"""
    _, chapters = _chapters(client)

    """THEN 끊김 없이 한 구간이다"""
    assert _segments(chapters) == [0, 0, 0, 0]


def test_files_without_a_number_never_cause_a_gap():
    """GIVEN 번호 없는 번외편이 맨 앞에 있고 그 뒤 번호가 101부터 시작하는 회차 목록(앞 회차는 정리됨)"""
    chapters = [
        {"sort_key": 0, "filename": "번외편.zip"},
        {"sort_key": 101, "filename": "101 101화.zip"},
        {"sort_key": 102, "filename": "102 102화.zip"},
    ]

    """WHEN 구간을 나누면"""
    segments = chapter_gaps.segment_numbers(chapters)

    """THEN 번호를 알 수 없는 번외편 때문에 끊기지 않는다"""
    assert segments == [0, 0, 0]


def test_finishing_the_end_of_a_segment_marks_it_read(client, library):
    """GIVEN 1-2-3-7 웹툰에서 3화(구간 끝)를 읽는 중"""
    _add(library, 1, 2, 3, 7)
    client.post("/api/rescan")
    sid, chapters = _chapters(client)

    """WHEN 3화 마지막 페이지까지 읽었다고 저장하면"""
    client.put(f"/api/series/{sid}/progress", json={"chapter_id": chapters[2]["id"], "page_index": 2})

    """THEN 3화는 읽음이 되고 읽는 중인 회차는 없으며, 7화는 안 읽음 그대로다"""
    updated = client.get(f"/api/series/{sid}/chapters").json()["chapters"]
    assert updated[2]["read"] is True
    assert not any(c["reading"] for c in updated)
    assert updated[3]["read"] is False


def test_continue_stops_at_the_end_of_a_segment(client, library):
    """GIVEN 1-2-3-7 웹툰에서 3화(구간 끝)를 끝까지 읽은 상태"""
    _add(library, 1, 2, 3, 7)
    client.post("/api/rescan")
    sid, chapters = _chapters(client)
    client.put(f"/api/series/{sid}/progress", json={"chapter_id": chapters[2]["id"], "page_index": 2})

    """WHEN 목록에서 웹툰을 다시 열면(이어보기 조회)"""
    result = client.get(f"/api/series/{sid}/continue").json()

    """THEN 7화가 아니라 3화 마지막 페이지가 열린다"""
    assert result == {"chapter_id": chapters[2]["id"], "page_index": 2}


def test_continue_moves_on_once_the_gap_is_filled(client, library):
    """GIVEN 1-2-3-7 웹툰에서 3화를 끝까지 읽은 뒤 4,5,6이 채워졌을 때"""
    _add(library, 1, 2, 3, 7)
    client.post("/api/rescan")
    sid, chapters = _chapters(client)
    client.put(f"/api/series/{sid}/progress", json={"chapter_id": chapters[2]["id"], "page_index": 2})
    _add(library, 4, 5, 6)
    client.post("/api/rescan")

    """WHEN 이어보기를 조회하면"""
    result = client.get(f"/api/series/{sid}/continue").json()

    """THEN 이제 이어진 4화부터 열린다"""
    _, refreshed = _chapters(client)
    assert result == {"chapter_id": refreshed[3]["id"], "page_index": 0}


def test_middle_chapter_last_page_still_counts_as_reading(client, library):
    """GIVEN 1-2-3 웹툰(끊김 없음)에서 2화를 읽는 중"""
    _add(library, 1, 2, 3)
    client.post("/api/rescan")
    sid, chapters = _chapters(client)

    """WHEN 2화 마지막 페이지라고 저장하면"""
    client.put(f"/api/series/{sid}/progress", json={"chapter_id": chapters[1]["id"], "page_index": 2})

    """THEN 예전처럼 2화는 읽는 중으로 남는다(다음 화로 넘어갈 때 읽음 처리됨)"""
    updated = client.get(f"/api/series/{sid}/chapters").json()["chapters"]
    assert updated[1]["reading"] is True and updated[1]["read"] is False


def test_list_card_shows_the_chapter_that_opens_after_stopping_at_a_gap(client, library):
    """GIVEN 1-2-3-7 웹툰에서 3화(구간 끝)를 끝까지 읽은 상태"""
    _add(library, 1, 2, 3, 7)
    client.post("/api/rescan")
    sid, chapters = _chapters(client)
    client.put(f"/api/series/{sid}/progress", json={"chapter_id": chapters[2]["id"], "page_index": 2})

    """WHEN 목록을 조회하면"""
    card = client.get("/api/series").json()[0]

    """THEN 카드에는 눌렀을 때 열리는 3화가 적힌다(안 읽은 첫 회차인 7화가 아니라)"""
    assert card["progress_display"] == "3화/7화"


def test_chapter_list_points_at_the_chapter_that_opens_next(client, library):
    """GIVEN 1-2-3-7 웹툰에서 7화(뒤 구간)를 읽은 뒤 3화(구간 끝)를 다시 끝까지 읽은 상태"""
    _add(library, 1, 2, 3, 7)
    client.post("/api/rescan")
    sid, chapters = _chapters(client)
    client.put(f"/api/series/{sid}/progress", json={"chapter_id": chapters[3]["id"], "page_index": 2})
    client.put(f"/api/series/{sid}/progress", json={"chapter_id": chapters[2]["id"], "page_index": 2})

    """WHEN 회차 목록을 조회하면"""
    data = client.get(f"/api/series/{sid}/chapters").json()

    """THEN 이어보기로 열리는 회차는 7화가 아니라 3화다(목록 사이드바의 연한 색 기준)"""
    assert data["resume_chapter_id"] == chapters[2]["id"]
    assert client.get(f"/api/series/{sid}/continue").json()["chapter_id"] == chapters[2]["id"]


def test_chapter_list_resume_moves_to_the_next_connected_chapter(client, library):
    """GIVEN 1-2-3-7 웹툰에서 2화를 끝까지 읽어 3화로 넘어갈 차례인 상태와, 아무것도 안 읽은 상태"""
    _add(library, 1, 2, 3, 7)
    client.post("/api/rescan")
    sid, chapters = _chapters(client)

    """THEN 안 읽었으면 1화, 2화를 완독 처리했으면 3화를 가리킨다"""
    assert client.get(f"/api/series/{sid}/chapters").json()["resume_chapter_id"] == chapters[0]["id"]
    client.put(f"/api/series/{sid}/read-state", json={"scope": "chapter", "read": True, "chapter_id": chapters[1]["id"]})
    assert client.get(f"/api/series/{sid}/chapters").json()["resume_chapter_id"] == chapters[2]["id"]


def _card(client):
    return client.get("/api/series").json()[0]


def test_card_flags_unread_chapters_that_are_all_cut_off_from_the_resume_point(client, library):
    """GIVEN 1-2-3-7 웹툰에서 1~3화를 모두 읽어 이어지는 구간에는 안 읽은 회차가 없고, 끊긴 7화만 남은 상태"""
    _add(library, 1, 2, 3, 7)
    client.post("/api/rescan")
    sid, chapters = _chapters(client)
    for chapter in chapters[:3]:
        client.put(f"/api/series/{sid}/read-state", json={"scope": "chapter", "read": True, "chapter_id": chapter["id"]})

    """WHEN 목록을 조회하면"""
    card = _card(client)

    """THEN 안 읽은 회차 수는 그대로 1이고, 남은 회차가 모두 끊긴 회차라는 표시가 붙는다(배지를 무채색으로 그리는 기준)"""
    assert card["unread_count"] == 1
    assert card["unread_only_detached"] is True


def test_card_keeps_normal_badge_while_connected_unread_chapters_remain(client, library):
    """GIVEN 1-2-3-7 웹툰에서 1화만 읽어 이어지는 구간에 안 읽은 회차(2, 3화)가 남은 상태"""
    _add(library, 1, 2, 3, 7)
    client.post("/api/rescan")
    sid, chapters = _chapters(client)
    client.put(f"/api/series/{sid}/read-state", json={"scope": "chapter", "read": True, "chapter_id": chapters[0]["id"]})

    """WHEN 목록을 조회하면"""
    card = _card(client)

    """THEN 끊긴 7화까지 합쳐 안 읽은 회차는 3개지만, 이어진 회차가 남아 있으니 끊김 표시는 없다"""
    assert card["unread_count"] == 3
    assert card["unread_only_detached"] is False


def test_card_has_no_detached_flag_when_nothing_is_cut_off_or_nothing_is_unread(client, library):
    """GIVEN 끊김이 없는 1-2-3 웹툰(전부 안 읽음)"""
    _add(library, 1, 2, 3)
    client.post("/api/rescan")
    sid, chapters = _chapters(client)

    """THEN 안 읽은 회차가 이어진 구간에 있으니 표시가 없다"""
    assert _card(client)["unread_only_detached"] is False

    """WHEN 전부 읽으면"""
    client.put(f"/api/series/{sid}/read-state", json={"scope": "all", "read": True})

    """THEN 안 읽은 회차가 없으니 역시 표시가 없다"""
    assert _card(client)["unread_only_detached"] is False


def test_card_keeps_normal_badge_when_reading_inside_the_cut_off_segment(client, library):
    """GIVEN 1-2-3-7 웹툰에서 1~3화를 읽은 뒤 끊긴 7화를 읽는 중인 상태"""
    _add(library, 1, 2, 3, 7)
    client.post("/api/rescan")
    sid, chapters = _chapters(client)
    for chapter in chapters[:3]:
        client.put(f"/api/series/{sid}/read-state", json={"scope": "chapter", "read": True, "chapter_id": chapter["id"]})
    client.put(f"/api/series/{sid}/progress", json={"chapter_id": chapters[3]["id"], "page_index": 0})

    """THEN 이어보기 위치가 끊긴 구간 안으로 옮겨갔으니 7화는 이어 읽을 회차라 끊김 표시가 없다"""
    assert _card(client)["unread_only_detached"] is False


def test_card_keeps_normal_badge_while_the_last_chapter_of_a_segment_is_unread(client, library):
    """GIVEN 1-2-3-7 웹툰에서 1~2화를 읽고 3화(구간의 마지막 회차)를 읽는 중인 상태"""
    _add(library, 1, 2, 3, 7)
    client.post("/api/rescan")
    sid, chapters = _chapters(client)
    for chapter in chapters[:2]:
        client.put(f"/api/series/{sid}/read-state", json={"scope": "chapter", "read": True, "chapter_id": chapter["id"]})
    client.put(f"/api/series/{sid}/progress", json={"chapter_id": chapters[2]["id"], "page_index": 0})

    """THEN 3화가 아직 남았으니 끊김 표시가 없다"""
    assert _card(client)["unread_only_detached"] is False


def _record_overlap_calls(monkeypatch):
    """겹침 비교를 실제로 돌리지 않고, 비교한 (이전 파일명, 다음 파일명)만 기록한다."""
    calls = []

    def fake_compute(prev_path, next_path):
        calls.append((os.path.basename(prev_path), os.path.basename(next_path)))
        return 0

    monkeypatch.setattr(overlap, "compute_overlap_pages", fake_compute)
    return calls


def test_precompute_skips_overlap_across_a_number_gap(client, library, monkeypatch):
    """GIVEN 회차가 250, 251, 303으로 저장되어 251과 303이 이어지지 않는 웹툰 (재스캔 뒤의 자동 사전 계산은 끈다)"""
    db.set_setting("overlap_precompute_enabled", "false")
    _add(library, 250, 251, 303)
    client.post("/api/rescan")
    calls = _record_overlap_calls(monkeypatch)
    db.set_setting("overlap_precompute_enabled", "true")

    """WHEN 회차 겹침을 사전 계산하면"""
    asyncio.run(overlap.precompute_overlaps())

    """THEN 이어진 250→251만 비교하고, 251→303은 비교하지 않는다"""
    assert calls == [(f"250 {SERIES} 250화.zip", f"251 {SERIES} 251화.zip")]
