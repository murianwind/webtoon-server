"""
읽던 회차는 접속 시간이 끝나도 끝까지 볼 수 있다. 끝에서 다음 화를 이어 붙이려다 시간 제한(403)에 걸리면 읽던 화면을
지우지 않고 그 아래에 안내 카드만 붙인다(#54). 처음 여는 회차가 막히면 예전처럼 화면 전체를 안내로 바꾼다.
브라우저 테스트 서버는 공유 프로필 기능을 켜지 않으므로 서버의 시간 제한 응답을 흉내 낸다.
"""

import json

import httpx
import pytest
from playwright.sync_api import Page, expect

from conftest import make_chapter_zip

BLOCKED = {
    "status": 403,
    "content_type": "application/json",
    "body": json.dumps(
        {"detail": {"reason": "outside_allowed_reading_time", "windows": [{"day_of_week": 0, "start_minute": 1140, "end_minute": 1260}]}}
    ),
}


@pytest.fixture
def two_chapters(live_server, library):
    folder = library / "카카오" / "시간웹툰"
    for name in ("0001.zip", "0002.zip"):
        make_chapter_zip(str(folder / name), page_count=3)
    httpx.post(f"{live_server}/api/rescan", timeout=30)
    series_id = httpx.get(f"{live_server}/api/series").json()[0]["id"]
    chapters = httpx.get(f"{live_server}/api/series/{series_id}/chapters").json()["chapters"]
    return live_server, series_id, chapters


def test_next_chapter_blocked_by_time_keeps_the_reading_screen(two_chapters, page: Page):
    site, series_id, chapters = two_chapters
    """GIVEN 1화를 읽는 중이고 2화는 시간 제한으로 막힌 상태"""
    page.route(f"**/api/chapters/{chapters[1]['id']}/pages", lambda route: route.fulfill(**BLOCKED))
    page.goto(f"{site}/reader.html?series={series_id}&chapter={chapters[0]['id']}&page=0")
    expect(page.locator("#pages img").first).to_be_visible()
    page.wait_for_function("() => [...document.querySelectorAll('#pages img')].every((i) => i.complete)")
    image_count = page.locator("#pages img").count()

    """WHEN 1화 끝까지 내려가 2화를 이어 붙이려 하면"""
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")

    """THEN 읽던 1화 화면은 그대로이고, 그 아래에 시간 안내 카드가 붙는다"""
    expect(page.locator("#pages .time-restricted-card")).to_contain_text("지금은 웹툰 보는 시간이 아니에요")
    expect(page.locator("#pages .time-restricted-card")).to_contain_text("월요일 19:00~21:00")
    assert page.locator("#pages img").count() == image_count
    assert page.locator("#pages .empty-state").count() == 0


def test_first_chapter_blocked_by_time_shows_the_full_notice(two_chapters, page: Page):
    site, series_id, chapters = two_chapters
    """GIVEN 처음 여는 회차가 시간 제한으로 막힌 상태"""
    page.route(f"**/api/chapters/{chapters[0]['id']}/pages", lambda route: route.fulfill(**BLOCKED))

    """WHEN 그 회차를 열면"""
    page.goto(f"{site}/reader.html?series={series_id}&chapter={chapters[0]['id']}&page=0")

    """THEN 보여줄 읽던 화면이 없으니 화면 전체를 안내로 바꾼다"""
    expect(page.locator("#pages .empty-state")).to_contain_text("지금은 웹툰 보는 시간이 아니에요")
