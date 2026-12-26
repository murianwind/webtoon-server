"""
프로필 편집 화면의 "차단 시리즈" 목록과 대기 요청의 "차단" 버튼. 서버 동작은 tests/test_browse_and_requests.py가
확인하고, 여기서는 관리자 API 응답을 흉내 내서 화면만 본다(브라우저 테스트 서버는 공유 프로필 기능을 켜지 않으므로).
"""

import json

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.usefixtures("webtoon_site")

SERIES = [
    {"id": "ok", "title": "보통 웹툰", "platform": "네이버", "age_rating": "15세"},
    {"id": "blocked", "title": "차단한 웹툰", "platform": "네이버", "age_rating": None},
]


@pytest.fixture
def editor(webtoon_site, page: Page):
    """대기 요청 1건과 차단 시리즈 1개가 있는 프로필의 편집 화면."""
    responses = {
        "/api/admin/profiles": [{"id": "p1", "name": "딸", "token": "t"}],
        "/api/admin/profiles/p1/blocked-series": ["blocked"],
        "/api/admin/profiles/p1/allowed-series": ["ok"],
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
    expect(page.locator("#profileBlockedSeriesList label")).to_have_count(2)
    return page


def _row(page: Page, kind: str, title: str):
    return page.locator(f"#profile{kind}SeriesList label", has_text=title)


def test_blocked_series_is_not_listed_under_allowed(editor):
    """GIVEN 차단 시리즈가 있는 프로필의 편집 화면"""
    page = editor

    """THEN 차단 목록에는 체크돼 있고, 허용 목록에는 아예 없다"""
    expect(_row(page, "Blocked", "차단한 웹툰").locator("input")).to_be_checked()
    expect(_row(page, "Allowed", "차단한 웹툰")).to_have_count(0)
    expect(_row(page, "Allowed", "보통 웹툰").locator("input")).to_be_checked()


def test_checking_and_unchecking_blocked_moves_the_series_out_of_and_into_allowed(editor):
    """GIVEN 허용돼 있는 시리즈"""
    page = editor
    box = _row(page, "Blocked", "보통 웹툰").locator("input")

    """WHEN 차단 목록에서 체크하면 THEN 허용 목록에서 바로 사라진다"""
    box.check()
    expect(_row(page, "Allowed", "보통 웹툰")).to_have_count(0)

    """AND 저장 전에 다시 해제하면 허용 목록에 원래 상태로 돌아온다"""
    box.uncheck()
    expect(_row(page, "Allowed", "보통 웹툰").locator("input")).to_be_checked()


def test_saving_sends_blocked_before_allowed_and_leaves_blocked_out_of_allowed(editor):
    """GIVEN 차단을 풀고 다른 시리즈를 차단한 편집 화면"""
    page = editor
    _row(page, "Blocked", "차단한 웹툰").locator("input").uncheck()
    _row(page, "Allowed", "차단한 웹툰").locator("input").check()
    _row(page, "Blocked", "보통 웹툰").locator("input").check()
    sent = []
    page.on("request", lambda r: sent.append((r.url.rsplit("/", 1)[1], r.post_data_json)) if r.method == "PUT" else None)

    """WHEN 저장하면"""
    with page.expect_request(lambda r: r.method == "PUT" and r.url.endswith("/allowed-series")):
        page.locator("#profileSaveBtn").click()

    """THEN 차단을 먼저 보내고(해제+허용이 한 번에 되도록), 차단한 것은 허용에서 뺀다"""
    series = [(name, body["series_ids"]) for name, body in sent if name.endswith("-series")]
    assert series == [("blocked-series", ["ok"]), ("allowed-series", ["blocked"])]


def test_blocked_series_hidden_by_filter_is_still_saved(editor):
    """GIVEN 차단 시리즈가 연령 필터에 가려진 편집 화면"""
    page = editor
    page.locator("#profileBlockedAgeFilter").select_option("15세")
    expect(_row(page, "Blocked", "차단한 웹툰")).to_have_count(0)

    """WHEN 저장하면"""
    with page.expect_request(lambda r: r.method == "PUT" and r.url.endswith("/blocked-series")) as sent:
        page.locator("#profileSaveBtn").click()

    """THEN 가려진 항목도 차단 목록에 그대로 담긴다"""
    assert sent.value.post_data_json == {"series_ids": ["blocked"]}


def test_block_button_sends_the_block_request(editor):
    """GIVEN 대기 요청이 있는 편집 화면"""
    page = editor

    """WHEN 차단을 누르면"""
    with page.expect_request("**/requests/ok/block") as sent:
        page.locator('#profileRequestsList button[data-action="block"]').click()

    """THEN 그 요청의 차단 API가 POST로 호출된다"""
    assert sent.value.method == "POST"
