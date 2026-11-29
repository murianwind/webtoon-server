"""
리더에서 모바일 더블탭으로 자동 스크롤을 켜는 브라우저 테스트.

약속:
  1) 300ms 안에, 30px 안쪽에서, 손가락이 움직이지 않은 두 번의 탭이면 자동 스크롤이 켜진다(켜기 전용).
  2) 한 번 탭은 예전처럼 상단바만 토글한다(지연 없음). 더블탭이면 첫 탭이 바꾼 상단바 상태를 되돌리고 두 번째
     클릭은 상단바를 건드리지 않는다.
  3) 자동 스크롤 중의 터치는 끄기 전용이다: 멈추려고 한 터치는 더블탭에 들어가지 않아 바로 다시 켜지지 않는다.
  4) 스크롤하려고 끈 터치, 너무 느리거나 먼 두 번째 탭, 상단바/링크/버튼 위의 탭은 더블탭이 아니다.
  5) 브라우저의 더블탭 확대가 끼어들지 않게 리더에 touch-action: manipulation을 둔다.
"""

import httpx
import pytest
from playwright.sync_api import Page, expect

from conftest import make_chapter_zip


@pytest.fixture
def browser_context_args(browser_context_args):
    """터치 가능한 모바일 화면(폭 390)으로 연다."""
    return {**browser_context_args, "has_touch": True, "is_mobile": True, "viewport": {"width": 390, "height": 844}}


@pytest.fixture
def reader_url(live_server, library):
    for name in ("001.zip", "002.zip"):
        make_chapter_zip(str(library / "네이버" / "더블탭웹툰" / name), page_count=5)
    httpx.post(f"{live_server}/api/rescan", timeout=30)
    series_id = httpx.get(f"{live_server}/api/series").json()[0]["id"]
    chapters = httpx.get(f"{live_server}/api/series/{series_id}/chapters").json()["chapters"]
    return f"{live_server}/reader.html?series={series_id}&chapter={chapters[0]['id']}&page=0"


def _open_reader(page: Page, url: str) -> None:
    page.goto(url)
    expect(page.locator("#pages img").first).to_be_visible()
    page.wait_for_function("() => document.documentElement.scrollHeight > window.innerHeight * 2")


class Finger:
    """CDP로 실제 터치 이벤트를 보내는 도우미."""

    def __init__(self, page: Page):
        self.cdp = page.context.new_cdp_session(page)

    def tap(self, x=195, y=400):
        self.cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
        self.cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    def hold(self, page: Page, x=195, y=400, ms=700):
        self.cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
        page.wait_for_timeout(ms)
        self.cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    def drag(self, x=195, y=400, dy=60):
        self.cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
        for i in range(1, 5):
            self.cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y + dy * i / 4}]})
        self.cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})


def _running(page: Page) -> bool:
    return page.locator("#autoScrollToggle").get_attribute("aria-pressed") == "true"


# ---- 판정(순수 로직) ----

@pytest.mark.parametrize(
    "previous, current, expected",
    [
        (None, {"time": 100, "x": 50, "y": 50}, False),                                   # 앞선 탭이 없음
        ({"time": 100, "x": 50, "y": 50}, {"time": 250, "x": 55, "y": 52}, True),         # 빠르고 가까움
        ({"time": 100, "x": 50, "y": 50}, {"time": 400, "x": 50, "y": 50}, True),         # 경계: 정확히 300ms
        ({"time": 100, "x": 50, "y": 50}, {"time": 401, "x": 50, "y": 50}, False),        # 너무 느림
        ({"time": 100, "x": 50, "y": 50}, {"time": 200, "x": 80, "y": 50}, True),         # 경계: 정확히 30px
        ({"time": 100, "x": 50, "y": 50}, {"time": 200, "x": 81, "y": 50}, False),        # 너무 멂
    ],
)
def test_is_double_tap(reader_url, page: Page, previous, current, expected):
    """GIVEN 앞선 탭과 지금 탭의 시각/위치 / THEN 더블탭 여부가 판정된다"""
    _open_reader(page, reader_url)
    assert page.evaluate("([p, c]) => isDoubleTap(p, c)", [previous, current]) is expected


# ---- 더블탭으로 켜기 ----

def test_double_tap_starts_auto_scroll(reader_url, page: Page):
    """GIVEN 자동 스크롤이 꺼진 리더"""
    _open_reader(page, reader_url)
    assert not _running(page)

    """WHEN 화면을 빠르게 두 번 탭하면"""
    finger = Finger(page)
    finger.tap()
    finger.tap()

    """THEN 자동 스크롤이 켜지고 화면이 내려간다"""
    expect(page.locator("#autoScrollToggle")).to_have_attribute("aria-pressed", "true")
    page.wait_for_function("() => window.scrollY > 150")


def test_double_tap_does_not_leave_the_topbar_toggled(reader_url, page: Page):
    """GIVEN 상단바가 보이는 상태에서(시작 동작 자체는 막아 상단바 처리만 따로 본다)"""
    _open_reader(page, reader_url)
    page.evaluate("startAutoScroll = () => {}")
    assert "hidden" not in page.locator("#topbar").get_attribute("class")

    """WHEN 더블탭하면"""
    finger = Finger(page)
    finger.tap()
    finger.tap()
    page.wait_for_timeout(500)

    """THEN 첫 탭이 숨긴 상단바가 되돌려지고 두 번째 클릭도 토글하지 않아 원래대로 보인다"""
    assert "hidden" not in page.locator("#topbar").get_attribute("class")


def test_a_single_tap_still_toggles_the_topbar_immediately_without_starting(reader_url, page: Page):
    """GIVEN 상단바가 보이는 리더"""
    _open_reader(page, reader_url)

    """WHEN 한 번만 탭하면"""
    Finger(page).tap()

    """THEN 지연 없이 상단바가 숨고 자동 스크롤은 켜지지 않는다"""
    expect(page.locator("#topbar")).to_have_class("reader-topbar hidden", timeout=300)
    page.wait_for_timeout(500)
    assert not _running(page)


# ---- 더블탭이 아닌 경우 ----

def test_two_slow_taps_do_not_start_auto_scroll(reader_url, page: Page):
    """GIVEN 자동 스크롤이 꺼진 리더"""
    _open_reader(page, reader_url)
    finger = Finger(page)

    """WHEN 두 번째 탭이 한참 뒤에 오면"""
    finger.tap()
    page.wait_for_timeout(600)
    finger.tap()
    page.wait_for_timeout(300)

    """THEN 켜지지 않는다"""
    assert not _running(page)


def test_two_taps_far_apart_do_not_start_auto_scroll(reader_url, page: Page):
    """GIVEN 자동 스크롤이 꺼진 리더"""
    _open_reader(page, reader_url)
    finger = Finger(page)

    """WHEN 빠르게 탭하지만 두 번째 탭이 멀리 떨어져 있으면"""
    finger.tap(x=60, y=300)
    finger.tap(x=330, y=600)
    page.wait_for_timeout(300)

    """THEN 켜지지 않는다"""
    assert not _running(page)


def test_a_scrolling_drag_followed_by_a_tap_is_not_a_double_tap(reader_url, page: Page):
    """GIVEN 자동 스크롤이 꺼진 리더"""
    _open_reader(page, reader_url)
    finger = Finger(page)

    """WHEN 스크롤하려고 끈 터치 직후에 탭하면"""
    finger.drag()
    finger.tap()
    page.wait_for_timeout(300)

    """THEN 끈 터치는 탭이 아니므로 켜지지 않는다"""
    assert not _running(page)


def test_a_long_press_followed_by_a_quick_tap_is_not_a_double_tap(reader_url, page: Page):
    """GIVEN 자동 스크롤이 꺼진 리더"""
    _open_reader(page, reader_url)
    finger = Finger(page)

    """WHEN 길게 누른 터치(손가락은 움직이지 않음) 직후에 빠르게 탭하면"""
    finger.hold(page)
    finger.tap()
    page.wait_for_timeout(300)

    """THEN 길게 누른 터치는 탭이 아니므로 켜지지 않는다"""
    assert not _running(page)


def test_double_tap_on_the_topbar_is_ignored(reader_url, page: Page):
    """GIVEN 상단바가 보이는 리더"""
    _open_reader(page, reader_url)
    box = page.locator("#chapterTitle").bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2

    """WHEN 상단바(회차 제목) 위를 더블탭하면"""
    finger = Finger(page)
    finger.tap(x, y)
    finger.tap(x, y)
    page.wait_for_timeout(300)

    """THEN 켜지지 않는다(상단바의 컨트롤은 그쪽 동작에 맡긴다)"""
    assert not _running(page)


# ---- 켜져 있는 동안의 터치는 끄기 전용 ----

def test_a_double_tap_while_running_stops_it_and_does_not_restart(reader_url, page: Page):
    """GIVEN 자동 스크롤이 돌고 있을 때"""
    _open_reader(page, reader_url)
    page.locator("#autoScrollToggle").click()
    page.wait_for_function("() => window.scrollY > 150")

    """WHEN 화면을 더블탭하면"""
    finger = Finger(page)
    finger.tap()
    finger.tap()
    page.wait_for_timeout(600)

    """THEN 멈춘 채로 남는다(멈추려고 한 터치가 더블탭에 들어가 바로 다시 켜지지 않는다)"""
    assert not _running(page)


# ---- 브라우저 더블탭 확대 ----

def test_reader_disables_the_browsers_double_tap_zoom(reader_url, page: Page):
    """GIVEN 리더 화면 / THEN 브라우저의 더블탭 확대가 끼어들지 않도록 touch-action이 manipulation이다"""
    _open_reader(page, reader_url)
    assert page.evaluate("getComputedStyle(document.body).touchAction") == "manipulation"
