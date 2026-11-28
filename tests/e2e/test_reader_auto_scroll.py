"""
리더 자동 스크롤(모바일 터치 조작) 브라우저 테스트.

약속:
  1) 상단바의 ▶/⏸ 버튼으로 자동 스크롤을 켜고 끈다(스페이스바는 기존 그대로).
  2) 자동 스크롤 중 화면을 터치하면 멈추고 상단바가 나타난다. 그 터치가 상단바를 다시
     숨기는 "화면 탭" 동작으로 이어지지 않는다.
  3) 마지막 회차 끝에 닿으면 스스로 멈추고 버튼이 ▶로 돌아간다.
  4) 켜져 있는 동안 화면이 꺼지지 않게 Wake Lock을 쓰되, 지원하지 않는 환경(HTTP 등)에서는
     아무 안내 없이 조용히 건너뛴다. 멈추면 Wake Lock을 놓는다.
  5) 배속 버튼은 "0.75x"/"1.75x"가 들어갈 만큼 넓고, 배속이 바뀌어도 폭이 같다.
"""

import httpx
import pytest
from playwright.sync_api import Page, expect

from conftest import make_chapter_zip

SPEEDS = ["0.5x", "0.75x", "1x", "1.5x", "1.75x", "2x", "3x"]


@pytest.fixture
def browser_context_args(browser_context_args):
    """터치 가능한 모바일 화면(폭 390)으로 연다."""
    return {**browser_context_args, "has_touch": True, "is_mobile": True, "viewport": {"width": 390, "height": 844}}


@pytest.fixture
def reader_site(live_server, library):
    """회차 2개짜리 시리즈 하나를 스캔해 두고, 리더 주소를 만드는 함수를 돌려준다."""
    for name in ("001.zip", "002.zip"):
        make_chapter_zip(str(library / "네이버" / "자동스크롤웹툰" / name), page_count=5)
    httpx.post(f"{live_server}/api/rescan", timeout=30)
    series_id = httpx.get(f"{live_server}/api/series").json()[0]["id"]
    chapters = httpx.get(f"{live_server}/api/series/{series_id}/chapters").json()["chapters"]

    def url(chapter_index: int) -> str:
        return f"{live_server}/reader.html?series={series_id}&chapter={chapters[chapter_index]['id']}&page=0"

    return url


def _open_reader(page: Page, url: str) -> None:
    page.goto(url)
    expect(page.locator("#pages img").first).to_be_visible()
    page.wait_for_function("() => document.documentElement.scrollHeight > window.innerHeight * 2")


def _tap(page: Page, x=195, y=400) -> None:
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    cdp.detach()


def _scroll_y(page: Page) -> float:
    return page.evaluate("window.scrollY")


def _is_running(page: Page) -> bool:
    return page.locator("#autoScrollToggle").get_attribute("aria-pressed") == "true"


# ---- 순수 계산: 느린 속도에서도 소수 픽셀이 사라지지 않는다 ----

def test_step_accumulates_fractional_pixels_instead_of_losing_them(reader_site, page: Page):
    """GIVEN 120Hz 화면에서 0.5배속(프레임당 1.875px)으로 1초간 자동 스크롤하는 상황"""
    _open_reader(page, reader_site(0))

    """WHEN 프레임마다 정수 픽셀만 적용하고 나머지는 다음 프레임으로 넘기며 120번 계산하면"""
    total = page.evaluate(
        """() => {
          let remainder = 0, moved = 0;
          for (let i = 0; i < 120; i++) {
            const step = autoScrollStep(remainder, 0.5, 1 / 120);
            moved += step.pixels;
            remainder = step.remainder;
            if (!Number.isInteger(step.pixels)) throw new Error('정수가 아님');
          }
          return moved;
        }"""
    )

    """THEN 1초에 이동해야 할 225px(450 x 0.5)에서 1px 이상 모자라지 않는다"""
    assert 224 <= total <= 225


# ---- 켜기/끄기 ----

def test_play_button_starts_and_pauses_auto_scroll(reader_site, page: Page):
    """GIVEN 맨 위에서 열린 리더"""
    _open_reader(page, reader_site(0))
    button = page.locator("#autoScrollToggle")
    expect(button).to_have_attribute("aria-pressed", "false")
    assert _scroll_y(page) == 0

    """WHEN ▶ 버튼을 누르면"""
    button.click()

    """THEN 버튼이 ⏸ 상태가 되고 화면이 아래로 내려간다"""
    expect(button).to_have_attribute("aria-pressed", "true")
    page.wait_for_function("() => window.scrollY > 150")

    """WHEN 다시 누르면(스크롤이 시작되면 상단바는 숨으므로, 화면에 보이는 상태의 버튼 클릭을 이벤트로 재현)"""
    button.dispatch_event("click")

    """THEN 멈춘다"""
    expect(button).to_have_attribute("aria-pressed", "false")
    stopped_at = _scroll_y(page)
    page.wait_for_timeout(400)
    assert _scroll_y(page) == stopped_at


def test_touching_the_screen_stops_auto_scroll_and_keeps_the_topbar_visible(reader_site, page: Page):
    """GIVEN 자동 스크롤이 돌고 있어 상단바가 숨은 상태"""
    _open_reader(page, reader_site(0))
    page.locator("#autoScrollToggle").click()
    page.wait_for_function("() => window.scrollY > 150")
    page.wait_for_function("() => document.getElementById('topbar').classList.contains('hidden')")

    """WHEN 화면을 터치하면"""
    _tap(page)

    """THEN 자동 스크롤이 멈추고, 상단바가 나타난 채로 남는다(터치 뒤의 click이 다시 숨기지 않는다)"""
    expect(page.locator("#autoScrollToggle")).to_have_attribute("aria-pressed", "false")
    stopped_at = _scroll_y(page)
    page.wait_for_timeout(700)
    assert _scroll_y(page) == stopped_at
    assert "hidden" not in page.locator("#topbar").get_attribute("class")


def test_a_plain_tap_without_auto_scroll_still_toggles_the_topbar(reader_site, page: Page):
    """GIVEN 자동 스크롤이 꺼져 있고 상단바가 보이는 상태(기존 동작)"""
    _open_reader(page, reader_site(0))
    assert "hidden" not in page.locator("#topbar").get_attribute("class")

    """WHEN 화면을 탭하면"""
    _tap(page)

    """THEN 예전처럼 상단바가 숨는다"""
    expect(page.locator("#topbar")).to_have_class("reader-topbar hidden")


def test_auto_scroll_stops_by_itself_at_the_end_of_the_last_chapter(reader_site, page: Page):
    """GIVEN 마지막 회차가 열린 리더에서 3배속으로 자동 스크롤을 켰을 때"""
    _open_reader(page, reader_site(1))
    page.evaluate("scrollSpeed = 3")
    page.locator("#autoScrollToggle").click()

    """WHEN 문서 끝까지 내려가면"""
    page.wait_for_function(
        "() => window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 2", timeout=15000
    )

    """THEN 스스로 멈추고 버튼이 ▶로 돌아간다"""
    expect(page.locator("#autoScrollToggle")).to_have_attribute("aria-pressed", "false")


def test_auto_scroll_waits_for_the_last_chapter_images_before_stopping(reader_site, page: Page):
    """GIVEN 마지막 회차의 마지막 이미지가 아직 로드되지 않아(끝 카드는 이미 붙음) 문서 끝이 임시인 상태"""
    url = reader_site(1)
    chapter_id = url.split("chapter=")[1].split("&")[0]
    held = []

    def hold_last_page(route):
        if route.request.url.endswith(f"/api/chapters/{chapter_id}/pages/4"):
            held.append(route)
        else:
            route.continue_()

    page.route("**/api/chapters/*/pages/*", hold_last_page)
    page.goto(url)
    page.wait_for_function("() => document.querySelectorAll('#pages img').length === 5 && !!document.querySelector('.next-chapter')")
    page.wait_for_function("() => document.documentElement.scrollHeight > window.innerHeight * 1.5")
    page.evaluate("scrollSpeed = 3")
    height_before = page.evaluate("document.documentElement.scrollHeight")

    try:
        """WHEN 자동 스크롤이 임시 문서 끝에 닿아도"""
        page.locator("#autoScrollToggle").click()
        page.wait_for_function(
            "() => window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 2", timeout=15000
        )
        page.wait_for_timeout(600)

        """THEN 멈추지 않고 이미지가 로드되길 기다린다"""
        expect(page.locator("#autoScrollToggle")).to_have_attribute("aria-pressed", "true")
    finally:
        for route in held:
            route.continue_()

    """WHEN 이미지가 로드되어 문서가 늘어나면"""
    page.wait_for_function("() => [...document.querySelectorAll('#pages img')].every((i) => i.complete)")
    assert page.evaluate("document.documentElement.scrollHeight") > height_before

    """THEN 남은 페이지까지 내려간 진짜 끝에서 멈춘다"""
    expect(page.locator("#autoScrollToggle")).to_have_attribute("aria-pressed", "false", timeout=15000)
    assert page.evaluate("window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 2")


# ---- 화면 꺼짐 방지(Wake Lock) ----

WAKE_LOCK_STUB = """
window.__wl = { requested: 0, released: 0 };
Object.defineProperty(navigator, 'wakeLock', { configurable: true, value: {
  request: async () => {
    window.__wl.requested++;
    return { release: async () => { window.__wl.released++; }, addEventListener() {} };
  }
}});
"""


def test_wake_lock_is_held_only_while_auto_scrolling(reader_site, page: Page):
    """GIVEN Wake Lock을 지원하는 브라우저"""
    page.add_init_script(WAKE_LOCK_STUB)
    _open_reader(page, reader_site(0))
    assert page.evaluate("window.__wl.requested") == 0

    """WHEN 자동 스크롤을 켜면"""
    page.locator("#autoScrollToggle").click()

    """THEN 화면 꺼짐 방지를 요청한다"""
    page.wait_for_function("() => window.__wl.requested === 1")

    """WHEN 멈추면"""
    page.locator("#autoScrollToggle").dispatch_event("click")

    """THEN 놓아준다"""
    page.wait_for_function("() => window.__wl.released === 1")


DEFERRED_WAKE_LOCK_STUB = """
window.__wl = { requested: 0, released: 0, resolvers: [] };
Object.defineProperty(navigator, 'wakeLock', { configurable: true, value: {
  request: () => new Promise((resolve) => {
    window.__wl.requested++;
    window.__wl.resolvers.push(() => resolve({ release: async () => { window.__wl.released++; }, addEventListener() {} }));
  })
}});
"""


@pytest.mark.parametrize("resolve_order", [[0, 1], [1, 0]], ids=["old-request-first", "new-request-first"])
def test_wake_locks_from_a_quick_stop_and_restart_are_all_released(reader_site, page: Page, resolve_order):
    """GIVEN Wake Lock 요청이 아직 끝나지 않은 채로 자동 스크롤을 멈췄다가 바로 다시 켠 상황(요청 2개가 대기 중)"""
    page.add_init_script(DEFERRED_WAKE_LOCK_STUB)
    _open_reader(page, reader_site(0))
    button = page.locator("#autoScrollToggle")
    button.click()
    button.dispatch_event("click")
    button.dispatch_event("click")
    page.wait_for_function("() => window.__wl.requested === 2")

    """WHEN 두 요청이 어떤 순서로 늦게 도착하든"""
    for index in resolve_order:
        page.evaluate("(i) => window.__wl.resolvers[i]()", index)
        page.wait_for_timeout(50)

    """AND 자동 스크롤을 멈추면"""
    button.dispatch_event("click")
    page.wait_for_timeout(100)

    """THEN 받은 잠금이 하나도 남지 않고 전부 놓인다(새 잠금을 옛 잠금이 덮어써서 새는 일이 없다)"""
    assert page.evaluate("window.__wl.released") == 2


def test_unsupported_wake_lock_is_skipped_silently(reader_site, page: Page):
    """GIVEN Wake Lock을 지원하지 않는 환경(HTTP 접속 등)"""
    page.add_init_script("Object.defineProperty(navigator, 'wakeLock', { configurable: true, value: undefined });")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: (errors.append(f"dialog: {d.message}"), d.dismiss()))
    _open_reader(page, reader_site(0))

    """WHEN 자동 스크롤을 켜면"""
    page.locator("#autoScrollToggle").click()

    """THEN 안내창/오류 없이 평소처럼 스크롤된다"""
    page.wait_for_function("() => window.scrollY > 150")
    assert errors == []
    assert page.locator(".toast.show, [role=alert]:visible").count() == 0  # 토스트 요소는 늘 있고 투명할 뿐이라 표시 중인 것(.show)만 센다


def test_auto_scroll_pauses_when_the_page_goes_to_the_background(reader_site, page: Page):
    """GIVEN 자동 스크롤이 돌고 있을 때"""
    _open_reader(page, reader_site(0))
    page.locator("#autoScrollToggle").click()
    page.wait_for_function("() => window.scrollY > 100")

    """WHEN 앱을 벗어나 페이지가 가려지면"""
    page.evaluate(
        """() => {
          Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
          document.dispatchEvent(new Event('visibilitychange'));
        }"""
    )

    """THEN 자동 스크롤이 멈춘다(돌아왔을 때 알아서 흘러가 있지 않게)"""
    expect(page.locator("#autoScrollToggle")).to_have_attribute("aria-pressed", "false")


# ---- 배속 버튼 폭 ----

def test_speed_button_fits_every_speed_label_with_the_same_width(reader_site, page: Page):
    """GIVEN 배속 버튼"""
    _open_reader(page, reader_site(0))
    speed = page.locator("#scrollSpeedToggle")
    widths = set()

    """WHEN 모든 배속(0.5x ~ 3x)으로 바꿔 가며 보면"""
    seen = []
    for _ in SPEEDS:
        seen.append(speed.inner_text())
        overflow = speed.evaluate("el => el.scrollWidth - el.clientWidth")
        """THEN 글자가 버튼 밖으로 넘치지 않고"""
        assert overflow <= 0, f"{seen[-1]}: 글자가 {overflow}px 넘침"
        widths.add(round(speed.bounding_box()["width"], 1))
        speed.click()

    """AND 배속이 바뀌어도 폭이 같아 상단바 배치가 흔들리지 않는다"""
    assert sorted(seen, key=SPEEDS.index) == SPEEDS
    assert len(widths) == 1
