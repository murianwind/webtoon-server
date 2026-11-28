"""
리더에서 회차 파일이 이미 없을 때(아카이빙 등으로 옮겨졌고 서버 목록은 재스캔 전)의 브라우저 테스트.

약속:
  1) 사이드바에서 파일이 없는 회차를 고르면 "현재 위치에 파일이 없습니다. 새로고침으로 업데이트하세요."를
     토스트로 알린다. 읽던 화면과 위치는 그대로이고, 없는 회차가 읽던 위치로 저장되지도 않는다.
  2) 이어서 불러오는 다음 회차의 파일이 없을 때도 읽던 화면을 지우지 않고 같은 안내만 한다.
  3) 파일이 없는 회차를 주소로 직접 열면 화면에 같은 안내를 보여준다.
  4) 파일이 있는 회차는 예전처럼 사이드바에서 이동된다.
"""

import os

import httpx
import pytest
from playwright.sync_api import Page, expect

from conftest import make_chapter_zip

MESSAGE = "현재 위치에 파일이 없습니다. 새로고침으로 업데이트하세요."


@pytest.fixture
def reader_site(live_server, library):
    """회차 3개짜리 시리즈. 반환: (회차 목록, 리더 주소 만드는 함수, 회차 파일 삭제 함수)."""
    folder = library / "카카오" / "헌터"
    for name in ("0001.zip", "0002.zip", "0003.zip"):
        make_chapter_zip(str(folder / name), page_count=3)
    httpx.post(f"{live_server}/api/rescan", timeout=30)
    series_id = httpx.get(f"{live_server}/api/series").json()[0]["id"]
    chapters = httpx.get(f"{live_server}/api/series/{series_id}/chapters").json()["chapters"]

    def url(index: int) -> str:
        return f"{live_server}/reader.html?series={series_id}&chapter={chapters[index]['id']}&page=0"

    def remove(index: int) -> None:
        os.remove(str(folder / f"{index + 1:04d}.zip"))

    return chapters, url, remove


def _wait_images(page: Page):
    expect(page.locator("#pages img").first).to_be_visible()
    page.wait_for_function("() => [...document.querySelectorAll('#pages img')].every((i) => i.complete)")


def test_jumping_to_a_missing_chapter_shows_the_message_and_keeps_the_screen(reader_site, page: Page):
    """GIVEN 3화를 읽는 중인데 1화 파일이 옮겨진 상태(재스캔 전)"""
    chapters, url, remove = reader_site
    remove(0)
    saves = []
    page.on("request", lambda r: saves.append(r.url) if r.method == "PUT" and "/progress" in r.url else None)
    page.goto(url(2))
    _wait_images(page)
    image_count = page.locator("#pages img").count()

    """WHEN 사이드바에서 1화를 고르면"""
    page.locator("#sidebarToggle").click()
    page.locator(f'.sidebar-row[data-chapter-id="{chapters[0]["id"]}"]').click()

    """THEN 안내 메시지가 뜨고"""
    expect(page.locator("#toast.show")).to_have_text(MESSAGE)

    """AND 읽던 화면과 위치는 그대로이며"""
    assert page.locator("#pages img").count() == image_count
    assert f"chapter={chapters[2]['id']}" in page.url
    assert page.evaluate("currentChapterId") == chapters[2]["id"]

    """AND 없는 회차가 읽던 위치로 저장되지 않는다"""
    page.wait_for_timeout(1600)
    assert saves == []


def test_next_chapter_with_a_missing_file_does_not_wipe_the_reading_screen(reader_site, page: Page):
    """GIVEN 1화를 읽는 중인데 이어질 2화 파일이 옮겨진 상태"""
    chapters, url, remove = reader_site
    remove(1)
    page.goto(url(0))
    _wait_images(page)
    image_count = page.locator("#pages img").count()

    """WHEN 1화 끝까지 내려가서 2화를 이어 붙이려 하면"""
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")

    """THEN 화면을 지우지 않고 안내만 한다"""
    expect(page.locator("#toast.show")).to_have_text(MESSAGE)
    assert page.locator("#pages img").count() == image_count
    assert page.locator("#pages .empty-state").count() == 0


def test_opening_a_missing_chapter_by_address_shows_the_message_on_the_page(reader_site, page: Page):
    """GIVEN 파일이 옮겨진 회차의 주소(북마크 등)"""
    chapters, url, remove = reader_site
    remove(0)

    """WHEN 그 주소를 직접 열면"""
    page.goto(url(0))

    """THEN 화면에 같은 안내가 보인다(보여줄 읽던 화면이 없으므로 화면 안에 표시)"""
    expect(page.locator("#pages .empty-state")).to_have_text(MESSAGE)


def test_jumping_to_an_existing_chapter_still_works(reader_site, page: Page):
    """GIVEN 1화를 읽는 중이고 3화 파일은 그대로 있을 때"""
    chapters, url, remove = reader_site
    page.goto(url(0))
    _wait_images(page)

    """WHEN 사이드바에서 3화를 고르면"""
    page.locator("#sidebarToggle").click()
    page.locator(f'.sidebar-row[data-chapter-id="{chapters[2]["id"]}"]').click()

    """THEN 3화로 이동하고 안내는 뜨지 않는다"""
    page.wait_for_function(f"() => currentChapterId === '{chapters[2]['id']}'")
    expect(page.locator(f'#pages img[data-chapter="{chapters[2]["id"]}"]').first).to_be_visible()
    assert page.locator("#toast.show").count() == 0
