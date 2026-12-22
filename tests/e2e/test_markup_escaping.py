"""
폴더·파일 이름과 info.xml 내용에 마크업이 들어 있어도 화면은 글자로만 보여 준다(보안 점검 2026-12-22).

예전에는 시리즈 제목·플랫폼·회차 이름·info.xml 값이 innerHTML에 그대로 들어가서, 외부에서 받은 파일에 마크업이
있으면 목록 화면이나 리더에서 스크립트가 실행될 수 있었다. 원작 링크도 javascript: 주소면 링크가 됐다.
"""

import httpx
import pytest
from playwright.sync_api import Page, expect

from conftest import make_chapter_zip

SERIES_TITLE = "<img src=x onerror=window.__xssTitle=1>제목"
CHAPTER_NAME = "001 <img src=y onerror=window.__xssChapter=1>.zip"


@pytest.fixture
def markup_site(live_server, library):
    folder = library / "카카오" / SERIES_TITLE
    make_chapter_zip(str(folder / CHAPTER_NAME))
    make_chapter_zip(str(folder / "002.zip"))
    (folder / "info.xml").write_text(
        "<ComicInfo><Writer>&lt;img src=z onerror=window.__xssWriter=1&gt;작가</Writer>"
        "<Summary>&lt;b&gt;굵게&lt;/b&gt; 줄거리</Summary>"
        "<Web>javascript:window.__xssLink=1</Web></ComicInfo>",
        encoding="utf-8",
    )
    httpx.post(f"{live_server}/api/rescan", timeout=30)
    return live_server


def _no_script_ran(page: Page) -> None:
    flags = page.evaluate("() => [window.__xssTitle, window.__xssChapter, window.__xssWriter, window.__xssLink]")
    assert flags == [None, None, None, None]


def test_list_card_and_series_panel_show_markup_as_text(markup_site, page: Page):
    """GIVEN 제목·회차 이름·info.xml에 마크업이 있는 웹툰"""
    """WHEN 목록 화면에서 카드와 상세 패널을 열면"""
    page.goto(markup_site)
    card = page.locator(".card", has_text="제목")
    expect(card.locator(".title")).to_have_text(SERIES_TITLE)
    card.locator(".chapter-list-toggle").click()
    expect(page.locator("#chapterSidebar.open")).to_be_visible()
    expect(page.locator("#chapterSidebarInfo")).to_contain_text("<img src=z onerror=window.__xssWriter=1>작가")
    expect(page.locator("#chapterSidebarInfo")).to_contain_text("<b>굵게</b> 줄거리")
    expect(page.locator("#chapterSidebarList")).to_contain_text("<img src=y")

    """THEN 마크업은 글자 그대로 보이고, 요소로 만들어지거나 스크립트가 실행되지 않는다"""
    assert page.locator("#grid img[src='x'], #chapterSidebarInfo img, .series-info-summary b, #chapterSidebarList img").count() == 0
    _no_script_ran(page)

    """AND javascript: 원작 주소는 링크로 만들지 않는다"""
    expect(page.locator("#chapterSidebarOrigin")).to_be_hidden()


def test_reader_sidebar_shows_chapter_markup_as_text(markup_site, page: Page):
    """GIVEN 회차 이름에 마크업이 있는 웹툰"""
    series = httpx.get(f"{markup_site}/api/series").json()[0]
    chapters = httpx.get(f"{markup_site}/api/series/{series['id']}/chapters").json()["chapters"]

    """WHEN 리더를 열면"""
    page.goto(f"{markup_site}/reader.html?series={series['id']}&chapter={chapters[0]['id']}&page=0")
    expect(page.locator(".sidebar-row-label").first).to_contain_text("<img src=y")

    """THEN 회차 목록의 마크업은 글자로만 보인다"""
    assert page.locator(".sidebar-row-label img").count() == 0
    _no_script_ran(page)
