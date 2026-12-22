"""
프로필의 접속 가능 시간 밖이라 서버가 읽음 표시 변경을 거절하면(403, reason=outside_allowed_reading_time) 목록 화면이
조용히 넘어가지 않고 안내를 띄운다. 서버의 거절 자체는 tests/test_security_hardening.py가 확인하고, 여기서는 그 응답을
흉내 내서 화면 반응만 본다(브라우저 테스트 서버는 공유 프로필 기능을 켜지 않으므로).
"""

import json

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.usefixtures("webtoon_site")

BLOCKED = {
    "status": 403,
    "content_type": "application/json",
    "body": json.dumps({"detail": {"reason": "outside_allowed_reading_time", "windows": []}}),
}


def test_bulk_read_blocked_outside_time_shows_notice(webtoon_site, page: Page):
    """GIVEN 읽음 표시 변경이 시간 밖이라 거절되는 상황"""
    page.route("**/read-state", lambda route: route.fulfill(**BLOCKED))
    page.goto(webtoon_site)
    card = page.locator(".card", has_text="열렙전사")
    expect(card).to_be_visible()
    badge_before = card.locator(".chapter-count").inner_text()

    """WHEN 웹툰을 선택하고 전체 읽음을 누르면"""
    card.locator(".select-toggle").click()
    page.locator('button[data-act="all-read"]').click()

    """THEN 허용 시간에만 바꿀 수 있다는 안내가 뜨고 진행 표시는 그대로다"""
    expect(page.locator("#toast")).to_have_text("허용 시간에만 바꿀 수 있어요")
    expect(page.locator(".card", has_text="열렙전사").locator(".chapter-count")).to_have_text(badge_before)


def test_chapter_read_toggle_blocked_outside_time_shows_notice(webtoon_site, page: Page):
    """GIVEN 읽음 표시 변경이 시간 밖이라 거절되는 상황"""
    page.route("**/read-state", lambda route: route.fulfill(**BLOCKED))
    page.goto(webtoon_site)
    page.locator(".card", has_text="열렙전사").locator(".chapter-list-toggle").click()
    row = page.locator("#chapterSidebarList .sidebar-row").first
    expect(row).to_be_visible()

    """WHEN 회차 목록에서 회차를 눌러 읽음으로 바꾸려 하면"""
    row.click()

    """THEN 안내가 뜨고 그 회차는 읽음으로 바뀌지 않는다"""
    expect(page.locator("#toast")).to_have_text("허용 시간에만 바꿀 수 있어요")
    expect(page.locator("#chapterSidebarList .sidebar-row").first.locator(".sidebar-row-status")).not_to_have_class("sidebar-row-status read")
