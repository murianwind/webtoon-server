"""
읽은 회차의 파일이 옮겨지는 중인데(아카이빙 등) 서버 목록은 아직 재스캔 전인 상황의 회귀 테스트.

약속:
  1) 이어보기 기준점이 "끝까지 읽은 회차"이고 다음 회차가 있으면, 그 파일을 열 필요 없이 다음 회차의
     첫 페이지로 안내한다(옛 회차 파일이 없어도). 예전에는 파일을 열다가 500이 나서 시리즈를 눌러도
     아무 일도 일어나지 않았다.
  2) 기준점 회차를 열 수 없어도 500이 아니라 그 회차를 그대로 가리킨다(리더가 "파일이 없다"고 알릴 수 있게).
  3) 회차의 페이지 목록/이미지 요청은 파일이 없으면 500이 아니라 404 + 사유(chapter_file_missing)와
     화면에 그대로 보여줄 안내 문구로 답한다.
  4) 화면(목록/리더 사이드바)이 누르기 전에 파일이 있는지 물어볼 수 있다(availability).
"""
MESSAGE = "현재 위치에 파일이 없습니다. 새로고침으로 업데이트하세요."

import os

from app import db, scan
from conftest import make_chapter_zip


def _series(library, names):
    for name in names:
        make_chapter_zip(str(library / "카카오" / "헌터" / name))
    return scan.make_id("카카오", "헌터")


def _chapters(client, series_id):
    return client.get(f"/api/series/{series_id}/chapters").json()["chapters"]


def _save_progress(client, series_id, chapter_id, page_index):
    r = client.put(f"/api/series/{series_id}/progress", json={"chapter_id": chapter_id, "page_index": page_index})
    assert r.status_code == 200


def test_finished_chapter_moves_on_to_the_next_even_if_its_file_is_gone(client, library):
    """GIVEN 27화(끝까지 읽음)가 이어보기 기준점이고, 28화가 새로 생긴 뒤 읽은 회차 파일이 옮겨진 상태(재스캔 전)"""
    series_id = _series(library, ["0026.zip", "0027.zip"])
    client.post("/api/rescan")
    _save_progress(client, series_id, _chapters(client, series_id)[1]["id"], db.PAGE_FINISHED_SENTINEL)
    make_chapter_zip(str(library / "카카오" / "헌터" / "0028.zip"))
    client.post("/api/rescan")
    chapters = _chapters(client, series_id)
    os.remove(str(library / "카카오" / "헌터" / "0026.zip"))
    os.remove(str(library / "카카오" / "헌터" / "0027.zip"))

    """WHEN 시리즈를 열면(이어보기 조회)"""
    r = client.get(f"/api/series/{series_id}/continue")

    """THEN 오류 없이 28화 첫 페이지로 안내한다"""
    assert r.status_code == 200
    assert r.json() == {"chapter_id": chapters[2]["id"], "page_index": 0}


def test_reading_chapter_whose_file_is_gone_is_still_pointed_at_not_a_server_error(client, library):
    """GIVEN 읽는 중이던 회차의 파일이 없어진 상태(재스캔 전)"""
    series_id = _series(library, ["0001.zip", "0002.zip"])
    client.post("/api/rescan")
    reading = _chapters(client, series_id)[1]
    _save_progress(client, series_id, reading["id"], 1)
    os.remove(str(library / "카카오" / "헌터" / "0002.zip"))

    """WHEN 시리즈를 열면"""
    r = client.get(f"/api/series/{series_id}/continue")

    """THEN 500이 아니라 그 회차와 위치를 그대로 알려준다(리더가 파일이 없다고 안내한다)"""
    assert r.status_code == 200
    assert r.json() == {"chapter_id": reading["id"], "page_index": 1}


def test_finished_last_chapter_with_no_file_is_pointed_at_from_the_start(client, library):
    """GIVEN 마지막 회차를 끝까지 읽었는데 그 파일이 없어진 상태(다음 회차도 없음)"""
    series_id = _series(library, ["0001.zip", "0002.zip"])
    client.post("/api/rescan")
    last = _chapters(client, series_id)[1]
    _save_progress(client, series_id, last["id"], db.PAGE_FINISHED_SENTINEL)
    os.remove(str(library / "카카오" / "헌터" / "0002.zip"))

    """WHEN 시리즈를 열면"""
    r = client.get(f"/api/series/{series_id}/continue")

    """THEN 오류 없이 그 회차 처음을 가리킨다"""
    assert r.status_code == 200
    assert r.json() == {"chapter_id": last["id"], "page_index": 0}


def test_continue_still_works_normally_when_files_exist(client, library):
    """GIVEN 파일이 모두 있고 두 번째 회차를 읽는 중일 때(기존 동작)"""
    series_id = _series(library, ["0001.zip", "0002.zip"])
    client.post("/api/rescan")
    reading = _chapters(client, series_id)[1]
    _save_progress(client, series_id, reading["id"], 1)

    """THEN 예전처럼 그 위치로 안내한다"""
    r = client.get(f"/api/series/{series_id}/continue")
    assert r.json() == {"chapter_id": reading["id"], "page_index": 1}


def test_pages_requests_for_a_missing_file_are_404_with_a_reason(client, library):
    """GIVEN 카탈로그에는 있지만 파일은 이미 없는 회차"""
    series_id = _series(library, ["0001.zip", "0002.zip"])
    client.post("/api/rescan")
    gone = _chapters(client, series_id)[0]
    os.remove(str(library / "카카오" / "헌터" / "0001.zip"))

    """WHEN 페이지 수와 이미지를 요청하면"""
    pages = client.get(f"/api/chapters/{gone['id']}/pages")
    image = client.get(f"/api/chapters/{gone['id']}/pages/0")

    """THEN 둘 다 서버 오류(500)가 아니라 404이고, 화면이 알아볼 수 있는 사유가 들어있다"""
    expected = {"reason": "chapter_file_missing", "message": MESSAGE}
    assert pages.status_code == 404 and pages.json()["detail"] == expected
    assert image.status_code == 404 and image.json()["detail"] == expected


def test_availability_tells_whether_the_chapter_file_exists(client, library):
    """GIVEN 회차 둘 중 하나의 파일이 옮겨진 상태(재스캔 전)"""
    series_id = _series(library, ["0001.zip", "0002.zip"])
    client.post("/api/rescan")
    gone, present = _chapters(client, series_id)
    os.remove(str(library / "카카오" / "헌터" / "0001.zip"))

    """WHEN 파일이 있는지 물으면"""
    missing_answer = client.get(f"/api/chapters/{gone['id']}/availability")
    present_answer = client.get(f"/api/chapters/{present['id']}/availability")

    """THEN 없는 회차는 사유와 안내 문구가, 있는 회차는 available만 돌아온다"""
    assert missing_answer.status_code == 200
    assert missing_answer.json() == {"available": False, "message": MESSAGE}
    assert present_answer.json() == {"available": True}


def test_availability_of_an_unknown_chapter_is_404(client, library):
    """GIVEN 카탈로그에 없는 회차 ID / THEN 파일 없음과 구분되는 일반 404(chapter not found)"""
    r = client.get("/api/chapters/nonexistent/availability")
    assert r.status_code == 404 and r.json()["detail"] == "chapter not found"
