"""
목록 화면의 회차 사이드바에서 파일이 이미 없는 회차를 눌렀을 때의 브라우저 테스트.

이 사이드바의 행은 리더로 이동하는 게 아니라 읽음/안읽음을 바꾼다. 파일이 없는 회차(아카이빙 등으로 옮겨졌고
서버 목록은 재스캔 전)를 누르면 "현재 위치에 파일이 없습니다. 새로고침으로 업데이트하세요."를 토스트로 알리고,
읽음/안읽음은 바꾸지 않는다. 파일이 있는 회차는 예전처럼 바뀐다.
"""

import os

import httpx
from playwright.sync_api import Page, expect

MESSAGE = "현재 위치에 파일이 없습니다. 새로고침으로 업데이트하세요."


def _open_sidebar(page: Page, site: str, title: str):
    page.goto(site)
    page.locator(".card", has_text=title).locator(".chapter-list-toggle").click()
    expect(page.locator("#chapterSidebar.open")).to_be_visible()
    expect(page.locator("#chapterSidebarList .sidebar-row").first).to_be_visible()


def _read_flags(site: str, title: str) -> list:
    series = next(s for s in httpx.get(f"{site}/api/series").json() if s["title"] == title)
    chapters = httpx.get(f"{site}/api/series/{series['id']}/chapters").json()["chapters"]
    return [c["read"] for c in chapters]


def test_clicking_a_missing_chapter_shows_the_message_and_does_not_toggle_read_state(webtoon_site, library, page: Page):
    """GIVEN 1화 파일이 옮겨진 상태(재스캔 전)에서 열린 회차 사이드바"""
    before = _read_flags(webtoon_site, "열렙전사")
    os.remove(str(library / "카카오" / "열렙전사" / "001.zip"))
    _open_sidebar(page, webtoon_site, "열렙전사")

    """WHEN 1화 행을 누르면"""
    page.locator("#chapterSidebarList .sidebar-row").first.click()

    """THEN 안내 토스트가 뜨고"""
    expect(page.locator("#toast.show")).to_have_text(MESSAGE)

    """AND 읽음/안읽음은 바뀌지 않는다"""
    page.wait_for_timeout(500)
    assert _read_flags(webtoon_site, "열렙전사") == before


def test_clicking_an_existing_chapter_still_toggles_read_state(webtoon_site, library, page: Page):
    """GIVEN 모든 파일이 있는 시리즈의 회차 사이드바"""
    before = _read_flags(webtoon_site, "열렙전사")
    _open_sidebar(page, webtoon_site, "열렙전사")

    """WHEN 1화 행을 누르면"""
    page.locator("#chapterSidebarList .sidebar-row").first.click()

    """THEN 예전처럼 읽음 상태가 바뀌고 안내는 뜨지 않는다"""
    page.wait_for_function(
        "async ([site, before]) => {"
        "  const s = (await (await fetch(site + '/api/series')).json()).find((x) => x.title === '열렙전사');"
        "  const c = (await (await fetch(site + '/api/series/' + s.id + '/chapters')).json()).chapters;"
        "  return JSON.stringify(c.map((x) => x.read)) !== JSON.stringify(before);"
        "}",
        arg=[webtoon_site, before],
    )
    assert page.locator("#toast.show").count() == 0
