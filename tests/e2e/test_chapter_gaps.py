"""
회차 번호가 건너뛴 웹툰(예: 1-2-3-7)의 화면 동작 브라우저 테스트.

약속:
  1) 리더에서 스크롤로 읽으면 끊기기 전 회차(3화)까지만 이어지고, 7화는 붙지 않는다. 대신
     "이어지는 회차가 아직 없습니다" 카드가 보인다.
  2) 끊긴 뒤 회차(7화)는 리더 사이드바와 목록 화면 사이드바 모두에서 연한 색(detached)으로 보인다.
  3) 리더 사이드바에서 7화를 직접 고르면 예전처럼 열리고, 그때부터 7화는 원래 색으로 바뀐다.
"""

import httpx
import pytest
from playwright.sync_api import Page, expect

from conftest import make_chapter_zip

TITLE = "건너뛴웹툰"


@pytest.fixture
def gap_site(live_server, library):
    """1-2-3-7 회차 웹툰. 반환: (서버 주소, 회차 목록, 리더 주소 만드는 함수)."""
    folder = library / "카카오" / TITLE
    for n in (1, 2, 3, 7):
        make_chapter_zip(str(folder / f"{n:04d}_{n}화.zip"), page_count=2)
    httpx.post(f"{live_server}/api/rescan", timeout=30)
    series_id = httpx.get(f"{live_server}/api/series").json()[0]["id"]
    chapters = httpx.get(f"{live_server}/api/series/{series_id}/chapters").json()["chapters"]

    def url(index: int) -> str:
        return f"{live_server}/reader.html?series={series_id}&chapter={chapters[index]['id']}&page=0"

    return live_server, chapters, url


def _scroll_to_end(page: Page):
    page.wait_for_function("() => [...document.querySelectorAll('#pages img')].every((i) => i.complete)")
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")


def test_reader_stops_before_the_gap_and_shows_the_end_card(gap_site, page: Page):
    """GIVEN 1-2-3-7 웹툰의 3화를 연 리더"""
    _, chapters, url = gap_site
    page.goto(url(2))
    expect(page.locator(f'#pages img[data-chapter="{chapters[2]["id"]}"]').first).to_be_visible()

    """WHEN 3화 끝까지 스크롤하면"""
    _scroll_to_end(page)

    """THEN 7화는 이어 붙지 않고 끊김 안내 카드가 보인다"""
    expect(page.locator(".next-chapter .eyebrow")).to_have_text("이어지는 회차가 아직 없습니다")
    page.wait_for_timeout(500)
    assert page.locator(f'#pages img[data-chapter="{chapters[3]["id"]}"]').count() == 0


def test_reader_continues_within_a_segment(gap_site, page: Page):
    """GIVEN 1-2-3-7 웹툰의 2화를 연 리더"""
    _, chapters, url = gap_site
    page.goto(url(1))
    expect(page.locator(f'#pages img[data-chapter="{chapters[1]["id"]}"]').first).to_be_visible()

    """WHEN 2화 끝까지 스크롤하면"""
    _scroll_to_end(page)

    """THEN 예전처럼 3화가 이어 붙는다"""
    expect(page.locator(f'#pages img[data-chapter="{chapters[2]["id"]}"]').first).to_be_attached()


def test_reader_sidebar_dims_chapters_after_the_gap_until_selected(gap_site, page: Page):
    """GIVEN 1-2-3-7 웹툰의 1화를 연 리더"""
    _, chapters, url = gap_site
    page.goto(url(0))
    expect(page.locator(f'#pages img[data-chapter="{chapters[0]["id"]}"]').first).to_be_visible()
    page.locator("#sidebarToggle").click()

    """THEN 사이드바에서 7화만 연한 색이고"""
    rows = page.locator("#sidebarList .sidebar-row")
    expect(rows.nth(3)).to_have_class("sidebar-row detached")
    for i in range(3):
        assert "detached" not in (rows.nth(i).get_attribute("class") or "")

    """WHEN 7화를 직접 고르면"""
    rows.nth(3).click()

    """THEN 예전처럼 7화가 열리고 7화는 원래 색으로 바뀐다"""
    page.wait_for_function(f"() => currentChapterId === '{chapters[3]['id']}'")
    expect(page.locator(f'#pages img[data-chapter="{chapters[3]["id"]}"]').first).to_be_visible()
    assert "detached" not in (page.locator(f'#sidebarList .sidebar-row[data-chapter-id="{chapters[3]["id"]}"]').get_attribute("class") or "")


def test_list_sidebar_dims_chapters_after_the_gap(gap_site, page: Page):
    """GIVEN 1-2-3-7 웹툰이 있는 목록 화면"""
    site, chapters, _ = gap_site
    page.goto(site)

    """WHEN 회차 목록 사이드바를 열면"""
    page.locator(".card", has_text=TITLE).locator(".chapter-list-toggle").click()
    rows = page.locator("#chapterSidebarList .sidebar-row")
    expect(rows.first).to_be_visible()

    """THEN 7화만 연한 색이다"""
    expect(rows.nth(3)).to_have_class("sidebar-row detached")
    for i in range(3):
        assert "detached" not in (rows.nth(i).get_attribute("class") or "")
