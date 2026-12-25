"""
프로필 편집 화면의 차단 시리즈 표시와 대기 요청의 "차단" 버튼. 서버 동작은 tests/test_browse_and_requests.py가
확인하고, 여기서는 관리자 API 응답을 흉내 내서 화면만 본다(브라우저 테스트 서버는 공유 프로필 기능을 켜지 않으므로).
"""

import json

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.usefixtures("webtoon_site")

SERIES = [
    {"id": "ok", "title": "보통 웹툰", "platform": "네이버", "age_rating": None},
    {"id": "blocked", "title": "차단한 웹툰", "platform": "네이버", "age_rating": None},
]


@pytest.fixture
def editor(webtoon_site, page: Page):
    """대기 요청 1건과 차단 시리즈 1개가 있는 프로필의 편집 화면."""
    responses = {
        "/api/admin/profiles": [{"id": "p1", "name": "딸", "token": "t"}],
        "/api/admin/profiles/p1/blocked-series": ["blocked"],
        "/api/admin/profiles/p1/requests": [{"series_id": "ok", "title": "보통 웹툰", "status": "pending"}],
        "/api/admin/series-catalog": SERIES,
    }

    def fulfill(route):
        path = route.request.url.split(webtoon_site)[1]
        route.fulfill(content_type="application/json", body=json.dumps(responses.get(path, [])))

    page.route("**/api/admin/**", fulfill)
    page.goto(webtoon_site)
    expect(page.locator(".card").first).to_be_visible()
    page.evaluate("openProfileEditor('p1')")
    expect(page.locator("#profileAllowedSeriesList label")).to_have_count(2)
    return page


def test_blocked_series_is_marked_and_cannot_be_checked(editor):
    """GIVEN 차단 시리즈가 있는 프로필의 편집 화면"""
    page = editor
    blocked = page.locator("#profileAllowedSeriesList label", has_text="차단한 웹툰")
    normal = page.locator("#profileAllowedSeriesList label", has_text="보통 웹툰")

    """THEN 차단됨으로 표시되고 체크할 수 없다. 다른 시리즈는 평소대로다"""
    expect(blocked).to_contain_text("차단됨")
    expect(blocked.locator("input")).to_be_disabled()
    expect(normal.locator("input")).to_be_enabled()


def test_block_button_sends_the_block_request(editor):
    """GIVEN 대기 요청이 있는 편집 화면"""
    page = editor

    """WHEN 차단을 누르면"""
    with page.expect_request("**/requests/ok/block") as sent:
        page.locator('#profileRequestsList button[data-action="block"]').click()

    """THEN 그 요청의 차단 API가 POST로 호출된다"""
    assert sent.value.method == "POST"
