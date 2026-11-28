"""
모바일 좌우 스와이프로 탭 이동하는 브라우저 테스트.

약속:
  1) 왼쪽으로 밀면 다음 탭, 오른쪽으로 밀면 이전 탭으로 간다. 양 끝에서는 아무 일도 없다.
     (관리자 화면: 정주행 중 <-> 나중에 읽기 / 공유 프로필 화면: 내 웹툰 <-> 둘러보기)
  2) 세로 스크롤/당겨서 새로고침, 필터 칩 줄의 가로 스크롤, 화면 가장자리(시스템 뒤로가기)
     제스처는 탭 이동으로 오인하지 않는다.
  3) 다중 선택 중이거나 메뉴/패널이 열려 있으면 이동하지 않는다.
"""

import pathlib

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.usefixtures("webtoon_site")

STATIC_INDEX = pathlib.Path(__file__).resolve().parents[2] / "static" / "index.html"


@pytest.fixture
def browser_context_args(browser_context_args):
    """터치 가능한 모바일 화면(폭 390)으로 연다."""
    return {**browser_context_args, "has_touch": True, "is_mobile": True, "viewport": {"width": 390, "height": 844}}


def _touch(page: Page, points):
    """CDP로 실제 터치 이벤트를 보낸다: points = [(x, y), ...] 순서대로 시작 -> 이동 -> 끝."""
    cdp = page.context.new_cdp_session(page)
    x, y = points[0]
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    for x, y in points[1:]:
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y}]})
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    cdp.detach()


def _swipe(page: Page, x1, y1, x2, y2, steps=8):
    _touch(page, [(x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps) for i in range(steps + 1)])


def _open_admin(page: Page, site: str):
    page.goto(site)
    expect(page.locator(".list-tab.active")).to_have_attribute("data-list", "reading")
    expect(page.locator(".card")).to_have_count(2)


def _active_list(page: Page) -> str:
    return page.locator(".list-tab.active").get_attribute("data-list")


# ---- 판정 함수(순수 로직) ----

@pytest.mark.parametrize(
    "dx, dy, start_x, expected",
    [
        (-120, 5, 200, 1),     # 왼쪽으로 쭉 -> 다음 탭
        (120, -5, 200, -1),    # 오른쪽으로 쭉 -> 이전 탭
        (-59, 0, 200, 0),      # 너무 짧음(경계 직전)
        (-60, 0, 200, 1),      # 경계: 정확히 최소 거리
        (-100, 41, 200, 0),    # 세로로 많이 움직임(스크롤/당겨서 새로고침 의도)
        (-100, 40, 200, 1),    # 경계: 세로 허용 한도
        (-70, 60, 200, 0),     # 대각선 - 세로가 더 큼
        (-120, 5, 10, 0),      # 왼쪽 가장자리에서 시작(시스템 뒤로가기)
        (120, 5, 385, 0),      # 오른쪽 가장자리에서 시작
    ],
)
def test_classify_swipe(webtoon_site, page: Page, dx, dy, start_x, expected):
    """GIVEN 손가락 이동량과 시작 위치 / THEN 탭 이동 방향(+1/-1) 또는 0(스와이프 아님)이 판정된다"""
    page.goto(webtoon_site)
    assert page.evaluate("([dx, dy, x]) => classifySwipe(dx, dy, x, 390)", [dx, dy, start_x]) == expected


# ---- 관리자 화면: 정주행 중 <-> 나중에 읽기 ----

def test_swipe_left_moves_to_later_and_right_moves_back(webtoon_site, page: Page):
    """GIVEN 정주행 중 탭을 보고 있을 때"""
    _open_admin(page, webtoon_site)

    """WHEN 왼쪽으로 밀면"""
    _swipe(page, 300, 500, 100, 505)

    """THEN 나중에 읽기 탭으로 바뀌고, 그 탭의 웹툰만 보인다"""
    expect(page.locator(".list-tab.active")).to_have_attribute("data-list", "later")
    expect(page.locator(".card")).to_have_count(1)
    expect(page.locator(".card", has_text="묵향 다크레이디")).to_be_visible()

    """WHEN 오른쪽으로 밀면"""
    _swipe(page, 100, 500, 300, 495)

    """THEN 정주행 중 탭으로 돌아온다"""
    expect(page.locator(".list-tab.active")).to_have_attribute("data-list", "reading")
    expect(page.locator(".card")).to_have_count(2)


def test_swiping_past_the_first_tab_does_nothing(webtoon_site, page: Page):
    """GIVEN 첫 번째 탭(정주행 중)을 보고 있을 때"""
    _open_admin(page, webtoon_site)

    """WHEN 이전 탭 방향(오른쪽)으로 밀면"""
    _swipe(page, 100, 500, 300, 500)

    """THEN 그대로 정주행 중이다"""
    assert _active_list(page) == "reading"


@pytest.mark.parametrize(
    "start, end",
    [
        ((300, 300), (230, 480)),   # 대각선에 가까운 세로 스크롤
        ((300, 300), (250, 300)),   # 가로 이동이 너무 짧음(50px < 60px)
    ],
)
def test_vertical_or_short_drags_do_not_switch_tabs(webtoon_site, page: Page, start, end):
    """GIVEN 정주행 중 탭을 보고 있을 때"""
    _open_admin(page, webtoon_site)

    """WHEN 세로 스크롤에 가깝거나 짧게 끌면"""
    _swipe(page, *start, *end)

    """THEN 탭은 바뀌지 않는다"""
    assert _active_list(page) == "reading"


def test_swipe_from_the_screen_edge_is_left_to_the_system(webtoon_site, page: Page):
    """GIVEN 정주행 중 탭을 보고 있을 때"""
    _open_admin(page, webtoon_site)

    """WHEN 화면 오른쪽 가장자리에서 시작해 왼쪽으로 밀면(시스템 뒤로가기 제스처 자리)"""
    _swipe(page, 384, 500, 150, 500)

    """THEN 탭은 바뀌지 않는다"""
    assert _active_list(page) == "reading"


def test_swipe_starting_on_the_filter_chips_scrolls_them_instead(webtoon_site, page: Page):
    """GIVEN 가로로 스크롤되는 필터 칩 줄이 있을 때"""
    _open_admin(page, webtoon_site)
    box = page.locator("#filterTabs").bounding_box()
    y = box["y"] + box["height"] / 2

    """WHEN 그 줄 위에서 왼쪽으로 밀면"""
    _swipe(page, 300, y, 100, y)

    """THEN 칩 줄을 스크롤하는 동작이므로 탭은 바뀌지 않는다"""
    assert _active_list(page) == "reading"


def test_no_tab_switch_while_selecting_multiple_series(webtoon_site, page: Page):
    """GIVEN 웹툰을 다중 선택 중일 때(탭을 옮기면 선택이 사라져 버리므로)"""
    _open_admin(page, webtoon_site)
    page.evaluate("selectedIds.add('anything')")

    """WHEN 왼쪽으로 밀면"""
    _swipe(page, 300, 500, 100, 500)

    """THEN 탭은 바뀌지 않는다"""
    assert _active_list(page) == "reading"


def test_no_tab_switch_when_the_card_menu_opens_during_the_drag(webtoon_site, page: Page):
    """GIVEN 카드를 가만히 길게 눌러서(500ms) 메뉴가 이미 열린 상태에서(터치는 아직 떼지 않음)"""
    _open_admin(page, webtoon_site)
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": 300, "y": 500}]})
    page.wait_for_timeout(700)
    expect(page.locator("#cardMenu")).to_be_visible()

    """WHEN 손가락을 뗴지 않고 가로로 길게 끌었다 떼면"""
    for i in range(1, 9):
        cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": 300 - 25 * i, "y": 500}]})
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    cdp.detach()

    """THEN 메뉴가 열려 있는 동안에는 뒤의 목록 탭이 바뀌지 않는다"""
    assert _active_list(page) == "reading"


def test_no_tab_switch_while_a_panel_is_open(webtoon_site, page: Page):
    """GIVEN 설정 패널이 열려 있을 때"""
    _open_admin(page, webtoon_site)
    page.locator("#settingsBtn").click()
    expect(page.locator("#settingsPanel.open")).to_be_visible()

    """WHEN 왼쪽으로 밀면"""
    _swipe(page, 300, 500, 100, 500)

    """THEN 뒤에 있는 목록 탭은 바뀌지 않는다"""
    assert _active_list(page) == "reading"


# ---- 공유 프로필 화면: 내 웹툰 <-> 둘러보기 ----

@pytest.fixture
def profile_page(webtoon_site, page: Page):
    """공유 프로필 화면(/p/<토큰>/)처럼 보이게 한다. 이 테스트 서버는 프로필 기능이 꺼져 있어서
    그 경로를 서버가 못 찾으므로, 페이지는 index.html 그대로 내려주고 /p/<토큰>/api/*는
    같은 /api/*로 돌려보낸다(화면 쪽 로직만 검증하는 용도)."""
    token = "swipetoken"
    html = STATIC_INDEX.read_bytes()
    page.route(f"**/p/{token}/", lambda route: route.fulfill(status=200, content_type="text/html", body=html))
    page.route(
        f"**/p/{token}/api/**",
        lambda route: route.continue_(url=route.request.url.replace(f"/p/{token}/api/", "/api/")),
    )
    page.goto(f"{webtoon_site}/p/{token}/")
    expect(page.locator("#profileViewTabs")).to_be_visible()
    return page


def test_profile_view_swipes_between_mine_and_browse(profile_page: Page):
    """GIVEN 공유 프로필 화면에서 내 웹툰 탭을 보고 있을 때"""
    page = profile_page
    expect(page.locator("#profileTabMine")).to_have_class("filter-tab active")

    """WHEN 왼쪽으로 밀면"""
    _swipe(page, 300, 500, 100, 500)

    """THEN 둘러보기 탭으로 바뀐다"""
    expect(page.locator("#profileTabBrowse")).to_have_class("filter-tab active")

    """WHEN 오른쪽으로 밀면"""
    _swipe(page, 100, 500, 300, 500)

    """THEN 내 웹툰 탭으로 돌아온다"""
    expect(page.locator("#profileTabMine")).to_have_class("filter-tab active")
