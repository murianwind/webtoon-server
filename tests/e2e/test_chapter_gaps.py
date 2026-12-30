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


def test_reaching_a_temporary_end_while_images_load_does_not_finish_the_chapter(gap_site, page: Page):
    """GIVEN 1-2-3-7 웹툰의 3화(구간 끝)를 연 리더에서, 3화 마지막 페이지 이미지가 아직 오지 않는 상태"""
    _, chapters, url = gap_site
    last_page = f"/api/chapters/{chapters[2]['id']}/pages/1"
    held = []
    page.route(f"**{last_page}", lambda route: held.append(route))
    saves = []
    page.on("request", lambda r: saves.append(r.post_data_json) if r.method == "PUT" and "/progress" in r.url else None)
    # 붙잡은 이미지가 load 이벤트를 막을 수 있으니 DOM 준비까지만 기다린다
    page.goto(url(2), wait_until="domcontentloaded")
    expect(page.locator(f'#pages img[data-chapter="{chapters[2]["id"]}"]').first).to_be_visible()

    """WHEN 높이가 정해지지 않은 임시 문서 끝까지 스크롤하면"""
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_timeout(800)

    """THEN 마지막 페이지로 저장(완독 처리)하지 않는다"""
    assert all(body.get("page_index") != 1 for body in saves)
    for route in held:
        route.continue_()


def test_list_sidebar_follows_the_chapter_that_opens_next(gap_site, page: Page):
    """GIVEN 1-2-3-7 웹툰에서 7화를 읽은 뒤 3화를 다시 끝까지 읽은 상태"""
    site, chapters, _ = gap_site
    series_id = httpx.get(f"{site}/api/series").json()[0]["id"]
    httpx.put(f"{site}/api/series/{series_id}/progress", json={"chapter_id": chapters[3]["id"], "page_index": 1})
    httpx.put(f"{site}/api/series/{series_id}/progress", json={"chapter_id": chapters[2]["id"], "page_index": 1})
    page.goto(site)

    """WHEN 회차 목록 사이드바를 열면"""
    page.locator(".card", has_text=TITLE).locator(".chapter-list-toggle").click()
    rows = page.locator("#chapterSidebarList .sidebar-row")
    expect(rows.first).to_be_visible()

    """THEN 이어보기로 열리는 3화 기준으로 7화가 연한 색이다"""
    expect(rows.nth(3)).to_have_class("sidebar-row detached")


def test_reader_continues_once_the_gap_is_filled(gap_site, library, page: Page):
    """GIVEN 1-2-3-7 웹툰에 빈 회차 4~6이 채워지고 재스캔된 상태"""
    site, chapters, _ = gap_site
    folder = library / "카카오" / TITLE
    for n in (4, 5, 6):
        make_chapter_zip(str(folder / f"{n:04d}_{n}화.zip"), page_count=2)
    httpx.post(f"{site}/api/rescan", timeout=30)
    series_id = httpx.get(f"{site}/api/series").json()[0]["id"]
    refreshed = httpx.get(f"{site}/api/series/{series_id}/chapters").json()["chapters"]
    page.goto(f"{site}/reader.html?series={series_id}&chapter={refreshed[2]['id']}&page=0")
    expect(page.locator(f'#pages img[data-chapter="{refreshed[2]["id"]}"]').first).to_be_visible()

    """WHEN 3화 끝까지 스크롤하면"""
    _scroll_to_end(page)

    """THEN 4화가 이어 붙는다"""
    expect(page.locator(f'#pages img[data-chapter="{refreshed[3]["id"]}"]').first).to_be_attached()


def _series_id(site: str) -> str:
    return httpx.get(f"{site}/api/series").json()[0]["id"]


def _badge(page: Page):
    return page.locator(".card", has_text=TITLE).locator(".unread-badge")


def test_card_badge_turns_gray_only_when_just_cut_off_chapters_are_left(gap_site, page: Page):
    """GIVEN 1-2-3-7 웹툰에서 1화만 읽어 이어 읽을 2, 3화가 남은 목록 화면"""
    site, chapters, _ = gap_site
    httpx.put(f"{site}/api/series/{_series_id(site)}/read-state", json={"scope": "chapter", "read": True, "chapter_id": chapters[0]["id"]})
    page.goto(site)
    expect(_badge(page)).to_have_text("3")
    expect(_badge(page)).not_to_have_css("background-color", "rgb(58, 62, 70)")

    """WHEN 이어진 2, 3화까지 읽어 끊긴 7화만 남으면"""
    for chapter in chapters[1:3]:
        httpx.put(f"{site}/api/series/{_series_id(site)}/read-state", json={"scope": "chapter", "read": True, "chapter_id": chapter["id"]})
    page.goto(site)

    """THEN 배지가 초록색에서 무채색으로 바뀐다(부팅 캐시가 먼저 그린 예전 배지가 아니라 갱신된 배지를 기다린다)"""
    expect(_badge(page)).to_have_text("1")
    expect(_badge(page)).to_have_css("background-color", "rgb(58, 62, 70)")


def _toggle_filter(page: Page, label: str) -> None:
    page.locator(".filter-tab", has_text=label).first.click()


def _toggle_filter_and_wait_for_save(page: Page, label: str) -> None:
    """필터 저장은 화면이 기다리지 않고 보내므로, 새로고침하기 전에 저장이 끝난 것을 확인한다."""
    with page.expect_response(lambda r: r.request.method == "PUT" and "/api/settings/" in r.url):
        _toggle_filter(page, label)


def test_caught_up_gap_series_is_listed_only_under_all(gap_site, page: Page):
    """GIVEN 1-2-3-7 웹툰에서 이어지는 1~3화를 모두 읽어 끊긴 7화만 남은 목록 화면"""
    site, chapters, _ = gap_site
    series_id = _series_id(site)
    for chapter in chapters[:3]:
        httpx.put(f"{site}/api/series/{series_id}/read-state", json={"scope": "chapter", "read": True, "chapter_id": chapter["id"]})
    page.goto(site)
    card = page.locator(".card", has_text=TITLE)
    expect(card).to_be_visible()

    """THEN 읽지 않음·읽는 중·완독 어느 필터에도 나오지 않고"""
    for label in ("읽지 않음", "읽는 중", "완독"):
        _toggle_filter_and_wait_for_save(page, label)
        expect(card).to_have_count(0)
        _toggle_filter_and_wait_for_save(page, label)

    """AND 필터를 끄면(전체) 보인다"""
    expect(card).to_be_visible()

    """WHEN 끊긴 7화를 직접 열어 읽는 중이 되면"""
    httpx.put(f"{site}/api/series/{series_id}/progress", json={"chapter_id": chapters[3]["id"], "page_index": 0})
    page.goto(site)
    expect(_badge(page)).not_to_have_css("background-color", "rgb(58, 62, 70)")
    _toggle_filter(page, "읽는 중")

    """THEN 다시 읽는 중에 나온다"""
    expect(card).to_be_visible()
