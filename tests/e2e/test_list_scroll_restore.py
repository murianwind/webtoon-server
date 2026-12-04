"""
리더에서 목록으로 돌아올 때 목록 스크롤 위치를 복원하는 브라우저 테스트.

약속:
  1) 카드를 눌러 리더로 갔다가 ←로 돌아오면 목록이 원래 보던 위치에 있다(맨 위로 가지 않는다).
  2) 기준은 "저장 당시 화면 맨 위에 가장 가까웠던 카드 중 지금도 목록에 있는 것"이고, 그 카드가 예전과 같은 화면
     높이에 오도록 맞춘다. 열었던 웹툰 자체는 기준에서 제외한다: 다 읽어서 필터에서 사라지거나 정렬 때문에 다른 자리로
     옮겨 가도 화면은 보던 자리에 남는다.
  3) 정주행 중/나중에 읽기 탭이 달라졌거나 기록이 6시간 넘었으면 복원하지 않고, 한 번 쓴 기록은 다시 쓰지 않는다.
"""

import httpx
import pytest
from playwright.sync_api import Page, expect

from conftest import make_chapter_zip

SERIES_COUNT = 24


@pytest.fixture
def browser_context_args(browser_context_args):
    """폭 390의 모바일 화면(2열)에서 열어 시리즈 24개가 화면 몇 개 분량이 되게 한다."""
    return {**browser_context_args, "viewport": {"width": 390, "height": 844}}


@pytest.fixture
def list_site(live_server, library):
    """제목순으로 정렬되는 시리즈 24개(웹툰01~웹툰24). (사이트 주소, 제목->시리즈 ID) 반환."""
    for number in range(1, SERIES_COUNT + 1):
        make_chapter_zip(str(library / "네이버" / f"웹툰{number:02d}" / "001.zip"), page_count=2)
    httpx.post(f"{live_server}/api/rescan", timeout=60)
    httpx.put(f"{live_server}/api/settings/sort_mode", json={"value": "title"})
    ids = {s["title"]: s["id"] for s in httpx.get(f"{live_server}/api/series").json()}
    return live_server, ids


def _open_list(page: Page, site: str):
    page.goto(site)
    expect(page.locator("#grid .card").first).to_be_visible()
    page.wait_for_function(f"() => document.querySelectorAll('#grid .card').length >= {SERIES_COUNT - 3}")


def _card_top(page: Page, title: str) -> float:
    return page.locator("#grid .card", has=page.locator(".title", has_text=title)).bounding_box()["y"]


def _go_to_reader_and_back(page: Page, title: str):
    """제목의 카드를 눌러 리더로 갔다가 ← 버튼으로 목록에 돌아온다."""
    page.locator("#grid .card", has=page.locator(".title", has_text=title)).click()
    page.wait_for_url("**/reader.html**")
    expect(page.locator("#pages img").first).to_be_visible()
    page.locator("#backLink").click()
    page.wait_for_url(lambda url: url.endswith("/") or "/?" in url)
    _wait_list(page)


def _wait_list(page: Page):
    expect(page.locator("#grid .card").first).to_be_visible()
    page.wait_for_timeout(600)  # 서버 목록이 다시 그려지고 복원이 끝날 시간


# ---- 기준 선택(순수 로직) ----

SAVED = {
    "scrollY": 240,
    "openedId": "c3",
    "cards": [
        {"id": "c1", "top": 0}, {"id": "c2", "top": 0},
        {"id": "c3", "top": 250}, {"id": "c4", "top": 250},
        {"id": "c5", "top": 500}, {"id": "c6", "top": 500},
    ],
}


@pytest.mark.parametrize(
    "present, expected",
    [
        (["c1", "c2", "c3", "c4", "c5", "c6"], {"id": "c4", "viewportOffset": 10}),   # 열었던 c3은 제외, 가장 가까운 c4
        (["c1", "c2", "c5", "c6"], {"id": "c1", "viewportOffset": -240}),              # 가까운 쪽이 없으면 남은 것 중 가장 가까운 것(c1: 240, c5: 260)
        (["c5", "c6"], {"id": "c5", "viewportOffset": 260}),                           # 한쪽만 남아도 기준이 된다
        (["c3"], None),                                                                # 열었던 웹툰만 남으면 기준이 없다
        ([], None),                                                                    # 하나도 없으면 기준이 없다
    ],
)
def test_pick_scroll_anchor(list_site, page: Page, present, expected):
    """GIVEN 저장된 카드 배치와 지금 목록에 있는 카드들 / THEN 열었던 웹툰을 뺀 가장 가까운 카드가 기준이 된다"""
    site, _ = list_site
    page.goto(site)
    result = page.evaluate("([saved, ids]) => pickScrollAnchor(saved, new Set(ids))", [SAVED, present])
    assert result == expected


# ---- 목록 복원 ----

def test_returning_from_the_reader_restores_the_list_position(list_site, page: Page):
    """GIVEN 목록을 맨 아래까지 내려서 맨 아래 웹툰을 보고 있을 때"""
    site, _ = list_site
    _open_list(page, site)
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_timeout(300)
    last = f"웹툰{SERIES_COUNT:02d}"
    before_y = page.evaluate("window.scrollY")
    before_top = _card_top(page, last)
    assert before_y > 500

    """WHEN 그 웹툰을 열었다가 목록으로 돌아오면"""
    _go_to_reader_and_back(page, last)

    """THEN 맨 위가 아니라 원래 보던 자리에 있다"""
    assert abs(_card_top(page, last) - before_top) <= 2
    assert abs(page.evaluate("window.scrollY") - before_y) <= 2


def test_position_is_kept_when_the_opened_series_disappears_from_the_list(list_site, page: Page):
    """GIVEN 목록 중간을 보던 중 화면 위쪽(스크롤로 지나간 자리)의 웹툰을 열었고, 그 사이 그 웹툰이 이 탭 목록에서 사라지는 상황
    (나중에 읽기로 이동. 위쪽 카드가 빠지면 그 뒤의 카드가 전부 한 칸씩 당겨진다)"""
    site, ids = list_site
    _open_list(page, site)
    page.evaluate("window.scrollTo(0, 900)")
    page.wait_for_timeout(300)
    opened = "웹툰03"
    # 저장 당시 화면 맨 위에 가장 가까운 카드(열 웹툰 제외)와 그 위치를 미리 기록한다
    cards = page.evaluate(
        "() => [...document.querySelectorAll('#grid .card')].map((c) => ({ title: c.querySelector('.title').textContent, top: c.getBoundingClientRect().top }))"
    )
    anchor = min((c for c in cards if c["title"] != opened), key=lambda c: abs(c["top"]))
    # 스크롤을 건드리지 않고 연다(화면 밖 카드를 Playwright가 클릭하려고 스크롤하면 "저장 당시 위치"가 바뀐다)
    page.evaluate(
        "(title) => [...document.querySelectorAll('#grid .card')].find((c) => c.querySelector('.title').textContent === title).click()",
        opened,
    )
    page.wait_for_url("**/reader.html**")
    expect(page.locator("#pages img").first).to_be_visible()
    httpx.put(f"{site}/api/series-lists", json={"series_ids": [ids[opened]], "list": "later"})

    """WHEN 목록으로 돌아오면"""
    page.locator("#backLink").click()
    _wait_list(page)

    """THEN 열었던 웹툰은 사라졌지만 기준 카드가 보던 높이에 그대로 있다"""
    assert page.locator("#grid .card", has=page.locator(".title", has_text=opened)).count() == 0
    assert abs(_card_top(page, anchor["title"]) - anchor["top"]) <= 2


def test_position_is_not_restored_for_a_different_list_tab(list_site, page: Page):
    """GIVEN 정주행 중 목록에서 열었다가, 돌아오기 전에 보는 탭이 나중에 읽기로 바뀐 상황"""
    site, _ = list_site
    _open_list(page, site)
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_timeout(300)
    page.locator("#grid .card", has=page.locator(".title", has_text=f"웹툰{SERIES_COUNT:02d}")).click()
    page.wait_for_url("**/reader.html**")
    page.evaluate("sessionStorage.setItem('webtoon:index:activeList', 'later')")

    """WHEN 목록으로 돌아오면"""
    page.locator("#backLink").click()
    page.wait_for_url(lambda url: url.endswith("/") or "/?" in url)
    page.wait_for_timeout(800)

    """THEN 다른 탭의 위치를 끌어다 쓰지 않는다"""
    assert page.evaluate("window.scrollY") == 0


def test_a_record_older_than_six_hours_is_ignored(list_site, page: Page):
    """GIVEN 6시간 넘게 지난 위치 기록"""
    site, _ = list_site
    _open_list(page, site)
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_timeout(300)
    page.locator("#grid .card", has=page.locator(".title", has_text=f"웹툰{SERIES_COUNT:02d}")).click()
    page.wait_for_url("**/reader.html**")
    page.evaluate(
        "() => { const key = Object.keys(sessionStorage).find((k) => k.startsWith('webtoon:index:scroll:'));"
        " const record = JSON.parse(sessionStorage.getItem(key)); record.savedAt -= 7 * 60 * 60 * 1000;"
        " sessionStorage.setItem(key, JSON.stringify(record)); }"
    )

    """WHEN 목록으로 돌아오면"""
    page.locator("#backLink").click()
    page.wait_for_url(lambda url: url.endswith("/") or "/?" in url)
    page.wait_for_timeout(800)

    """THEN 복원하지 않고 맨 위에서 시작한다"""
    assert page.evaluate("window.scrollY") == 0


def test_a_used_record_is_not_applied_again_on_reload(list_site, page: Page):
    """GIVEN 한 번 복원을 마친 목록"""
    site, _ = list_site
    _open_list(page, site)
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_timeout(300)
    _go_to_reader_and_back(page, f"웹툰{SERIES_COUNT:02d}")
    assert page.evaluate("window.scrollY") > 500

    """WHEN 목록을 새로고침하면"""
    page.evaluate("window.scrollTo(0, 0)")
    page.reload()
    _wait_list(page)

    """THEN 같은 기록을 또 쓰지 않아 맨 위에서 시작한다"""
    assert page.evaluate("window.scrollY") == 0


def test_restores_the_position_when_the_browser_brings_the_list_back_from_its_page_cache(list_site, page: Page):
    """GIVEN 리더로 가기 전에 위치를 저장해 둔 목록(브라우저 뒤로가기는 페이지를 새로 열지 않고 메모리에서 되살린다)"""
    site, _ = list_site
    _open_list(page, site)
    page.evaluate("window.scrollTo(0, 900)")
    page.wait_for_timeout(300)
    page.evaluate("saveListScroll(null)")
    before_y = page.evaluate("window.scrollY")
    page.evaluate("window.scrollTo(0, 0)")

    """WHEN 페이지 캐시 복원(pageshow persisted)이 일어나면"""
    page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))")
    page.wait_for_timeout(800)

    """THEN 저장해 둔 위치로 다시 맞춰진다"""
    assert abs(page.evaluate("window.scrollY") - before_y) <= 2
