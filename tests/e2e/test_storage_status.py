"""
목록 화면의 네트워크 드라이브 연결 표시(US-001, features/US-001-storage-status.feature) 브라우저 테스트.

약속:
  1) 네트워크 드라이브 칩에만 상태 점이 있고, 상태는 글(aria-label)로도 읽힌다.
  2) 느리면 노란 점, 끊겼거나 비어 있으면 빨간 점. 느리거나 끊겼거나 비어 있으면 안내 띠에 그 드라이브만 적힌다. 다시 연결되면 새로고침 없이 사라진다.
  3) 태그가 하나뿐이고 시리즈가 없어도 칩과 안내 띠가 보인다.
"""

import pytest
from playwright.sync_api import Page, expect

from app import storage_status

DOTTED = ".platform-filter-tab .drive-dot"
BANNER = "#storageBanner"


@pytest.fixture
def drives(monkeypatch):
    """서버가 알려 주는 드라이브 상태를 테스트가 바꾼다."""
    state: list[dict] = []
    monkeypatch.setattr(storage_status, "snapshot", lambda: list(state))
    return state


def _drive(platform: str, status: str) -> dict:
    return {"platform": platform, "status": status, "since": None if status == "unknown" else "12-30 08:31"}


def _open_with_fast_clock(page: Page, site: str) -> None:
    page.clock.install()
    page.goto(site)


@pytest.mark.parametrize("status,dot,label", [("ok", "ok", "연결됨"), ("unknown", "unknown", "확인 중")])
def test_connected_or_unchecked_drive_has_a_dot_and_no_banner(webtoon_site, page: Page, drives, status, dot, label):
    drives.append(_drive("네이버", status))
    page.goto(webtoon_site)

    expect(page.locator(DOTTED)).to_have_count(1)
    expect(page.get_by_role("button", name=f"네이버, {label}")).to_be_visible()
    expect(page.locator(DOTTED)).to_have_class(f"drive-dot {dot}")
    expect(page.locator(BANNER)).to_be_hidden()


def test_disconnected_drive_shows_banner_and_recovers_without_reload(webtoon_site, page: Page, drives):
    drives.extend([_drive("네이버", "error"), _drive("카카오", "ok")])
    _open_with_fast_clock(page, webtoon_site)

    expect(page.get_by_role("button", name="네이버, 연결 끊김")).to_be_visible()
    expect(page.locator(BANNER)).to_contain_text("네이버 연결 끊김")
    expect(page.locator(BANNER)).to_contain_text("12-30 08:31부터")
    expect(page.locator(BANNER)).to_contain_text("Docker Desktop을 다시 시작해 주세요.")
    expect(page.locator(BANNER)).not_to_contain_text("카카오")

    drives[0] = _drive("네이버", "ok")
    page.clock.run_for(16_000)
    expect(page.locator(BANNER)).to_be_hidden()
    expect(page.get_by_role("button", name="네이버, 연결됨")).to_be_visible()


def test_empty_only_drive_is_shown_even_without_series(live_server, page: Page, drives):
    drives.append(_drive("원드라이브", "empty"))
    page.goto(live_server)

    expect(page.get_by_role("button", name="원드라이브, 연결 끊김")).to_be_visible()
    expect(page.locator(BANNER)).to_contain_text("폴더가 비어 있습니다. 볼륨을 다시 만들어 주세요")


def test_slow_drive_shows_yellow_dot_and_banner(webtoon_site, page: Page, drives):
    drives.append(_drive("네이버", "slow"))
    page.goto(webtoon_site)

    expect(page.get_by_role("button", name="네이버, 느림")).to_be_visible()
    expect(page.locator(DOTTED)).to_have_class("drive-dot slow")
    expect(page.locator(DOTTED)).to_have_css("background-color", "rgb(240, 180, 41)")
    expect(page.locator(BANNER)).to_contain_text("네이버 읽기 느림")
    expect(page.locator(BANNER)).to_contain_text("12-30 08:31부터")
    expect(page.locator(BANNER)).not_to_contain_text("연결 끊김")


def test_banner_stays_red_when_one_drive_is_slow_and_another_disconnected(webtoon_site, page: Page, drives):
    drives.extend([_drive("네이버", "slow"), _drive("카카오", "error")])
    page.goto(webtoon_site)

    expect(page.locator(BANNER + " p")).to_have_count(2)
    expect(page.locator(BANNER)).not_to_have_class("storage-banner slow")
