"""
점검 이슈 #78(다음 화 서버 오류), #80(목록 401·403), #84(재발급·삭제 실패), #81(편집 화면의 요일당 여러 구간)의 브라우저 테스트.
"""

import json

import httpx
import pytest
from playwright.sync_api import Page, expect

from conftest import make_chapter_zip


# ── #78 ──────────────────────────────────────────────────────────


@pytest.fixture
def reader_url(live_server, library):
    folder = library / "카카오" / "헌터"
    for name in ("0001.zip", "0002.zip"):
        make_chapter_zip(str(folder / name), page_count=3)
    httpx.post(f"{live_server}/api/rescan", timeout=30)
    series_id = httpx.get(f"{live_server}/api/series").json()[0]["id"]
    chapters = httpx.get(f"{live_server}/api/series/{series_id}/chapters").json()["chapters"]
    return chapters, f"{live_server}/reader.html?series={series_id}&chapter={chapters[0]['id']}&page=0"


@pytest.mark.parametrize("failure", ["http500", "network"])
def test_next_chapter_failure_keeps_the_reading_screen(reader_url, page: Page, failure):
    """GIVEN 다음 화의 /pages가 실패하는 상태"""
    chapters, url = reader_url
    pattern = f"**/api/chapters/{chapters[1]['id']}/pages"
    if failure == "http500":
        page.route(pattern, lambda route: route.fulfill(status=500, body="Internal Server Error"))
    else:
        page.route(pattern, lambda route: route.abort())

    """WHEN 1화를 읽다가 다음 화를 이어 불러오면"""
    page.goto(url)
    expect(page.locator(f'#pages img[data-chapter="{chapters[0]["id"]}"]')).to_have_count(3)
    # 이미지가 그려지기 전에 스크롤하면 문서가 화면보다 짧아 움직이지 않고, 다음 화 자동 로드가 시작되지 않을 수 있다
    page.wait_for_function("() => [...document.querySelectorAll('#pages img')].every((i) => i.complete && i.naturalHeight > 0)")
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")  # 직접 부르면 화면의 자동 로드와 겹쳐 두 번 불릴 수 있다

    """THEN 읽던 페이지는 남고, 끝에 안내가 붙는다"""
    expect(page.locator("#pages .next-card")).to_contain_text("다음 화를 불러오지 못했습니다")
    expect(page.locator(f'#pages img[data-chapter="{chapters[0]["id"]}"]')).to_have_count(3)


def test_first_chapter_failure_shows_the_full_screen_error(reader_url, page: Page):
    """GIVEN 첫 회차의 /pages가 500"""
    chapters, url = reader_url
    page.route(f"**/api/chapters/{chapters[0]['id']}/pages", lambda route: route.fulfill(status=500, body="x"))

    """WHEN 열면 THEN 화면에 오류를 보여 준다"""
    page.goto(url)
    expect(page.locator("#pages .empty-state")).to_have_text("회차를 불러올 수 없습니다.")


# ── #80 ──────────────────────────────────────────────────────────


def _cards(page: Page, webtoon_site):
    page.goto(webtoon_site)
    expect(page.locator(".card").first).to_be_visible()
    return page.locator(".card").count()


def test_unauthorized_list_reload_goes_to_the_login_page(webtoon_site, page: Page):
    """GIVEN 목록을 보던 중 관리자 기기가 삭제된 상태"""
    _cards(page, webtoon_site)
    page.route("**/api/series", lambda r: r.fulfill(status=401, content_type="application/json", body='{"detail":"unauthorized"}'))

    """WHEN 목록을 다시 불러오면 THEN 로그인 화면으로 간다"""
    page.evaluate("fetchSeries()")
    page.wait_for_url("**/login.html")


def test_unapproved_device_list_reload_reloads_the_page(webtoon_site, page: Page):
    """GIVEN 목록을 보던 중 프로필 기기가 교체된 상태"""
    _cards(page, webtoon_site)
    page.route(
        "**/api/series",
        lambda r: r.fulfill(status=403, content_type="application/json", body='{"detail":"device_not_approved"}'),
        times=1,
    )
    page.evaluate("window.__before = true")

    """WHEN 목록을 다시 불러오면 THEN 페이지를 새로고침한다(서버가 승인 안내 화면을 내려 준다)"""
    page.evaluate("fetchSeries()")
    page.wait_for_function("() => window.__before === undefined")


def test_server_error_on_list_reload_keeps_the_current_list(webtoon_site, page: Page):
    """GIVEN 목록을 보던 중"""
    count = _cards(page, webtoon_site)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/api/series", lambda r: r.fulfill(status=500, content_type="application/json", body='{"detail":"x"}'))

    """WHEN 다시 불러오기가 500이면 THEN 목록은 그대로이고 스크립트 오류가 없다"""
    page.evaluate("async () => { await fetchSeries(); renderFilterTabs(); render(); }")
    assert page.locator(".card").count() == count
    assert errors == []


# ── #84, #81 (프로필 편집 창) ─────────────────────────────────────


def _editor(page: Page, webtoon_site, windows=(), failing=None, sent=None):
    responses = {
        "/api/admin/profiles": [{"id": "p1", "name": "딸", "token": "token-1"}],
        "/api/admin/profiles/p1/time-windows": list(windows),
    }

    def fulfill(route):
        path = route.request.url.split(webtoon_site)[1]
        method = route.request.method
        if failing and (method, path) == failing:
            return route.fulfill(status=500, content_type="application/json", body='{"detail":"x"}')
        if sent is not None and method == "PUT":
            sent[path] = route.request.post_data_json
        route.fulfill(content_type="application/json", body=json.dumps(responses.get(path, [])))

    page.route("**/api/admin/**", fulfill)
    page.goto(webtoon_site)
    expect(page.locator(".card").first).to_be_visible()
    page.evaluate("openProfileEditor('p1')")
    expect(page.locator("#profileTimeWindowsList .profile-time-window-row").first).to_be_attached()


@pytest.mark.parametrize(
    "button, request_line",
    [
        ("#profileReissueBtn", ("POST", "/api/admin/profiles/p1/reissue-token")),
        ("#profileDeleteBtn", ("DELETE", "/api/admin/profiles/p1")),
    ],
)
def test_failed_reissue_or_delete_is_reported_and_the_editor_stays(webtoon_site, page: Page, button, request_line):
    """GIVEN 재발급·삭제 요청이 실패하는 편집 창"""
    _editor(page, webtoon_site, failing=request_line)
    messages = []

    def on_dialog(dialog):
        messages.append(dialog.message)
        dialog.accept()

    page.on("dialog", on_dialog)

    """WHEN 누르고 확인하면"""
    page.locator(button).click()
    page.wait_for_timeout(500)

    """THEN 실패를 알리고, 창과 기존 주소는 그대로다"""
    assert any("못했습니다" in m for m in messages)
    expect(page.locator("#profileEditPanel.open")).to_have_count(1)
    expect(page.locator("#profileUrlDisplay")).to_contain_text("/p/token-1")


def test_multiple_windows_per_day_are_shown_and_survive_saving(webtoon_site, page: Page):
    """GIVEN 월요일에 구간 두 개(00:00~02:00, 18:00~21:00)와 일요일 22:00~24:00이 저장된 프로필"""
    windows = [
        {"day_of_week": 0, "start_minute": 0, "end_minute": 120},
        {"day_of_week": 0, "start_minute": 1080, "end_minute": 1260},
        {"day_of_week": 6, "start_minute": 1320, "end_minute": 1440},
    ]
    sent = {}
    _editor(page, webtoon_site, windows=windows, sent=sent)

    """THEN 요일당 여러 줄이 보이고(7요일 + 월요일 추가 1줄)"""
    expect(page.locator("#profileTimeWindowsList .profile-time-window-row")).to_have_count(8)

    """WHEN 그대로 저장하면 THEN 모든 구간이 유지된다"""
    with page.expect_request(lambda r: r.method == "PUT" and r.url.endswith("/allowed-series")):
        page.locator("#profileSaveBtn").click()
    assert sent["/api/admin/profiles/p1/time-windows"] == {"windows": windows}


def test_overnight_input_is_sent_to_the_server(webtoon_site, page: Page):
    """GIVEN 월요일을 22:00~02:00으로 입력"""
    sent = {}
    _editor(page, webtoon_site, sent=sent)
    row = page.locator("#profileTimeWindowsList .profile-time-window-row").first
    row.locator("input[type=checkbox]").check()
    row.locator(".time-window-start").fill("22:00")
    row.locator(".time-window-end").fill("02:00")

    """WHEN 저장하면 THEN 그대로 보낸다(나누는 것은 서버)"""
    with page.expect_request(lambda r: r.method == "PUT" and r.url.endswith("/allowed-series")):
        page.locator("#profileSaveBtn").click()
    assert sent["/api/admin/profiles/p1/time-windows"] == {
        "windows": [{"day_of_week": 0, "start_minute": 1320, "end_minute": 120}]
    }
