"""
표지 파일이 없는 시리즈는 1화 첫 페이지를 표지로 쓴다. 그런데 1화가 읽은 회차라 아카이빙 등으로 옮겨졌고
서버 목록은 아직 재스캔 전이면(표지 캐시도 비어 있을 때) 표지 요청이 옛 1화를 열다가 500이 났다.

약속:
  1) 1화를 열 수 없으면 열 수 있는 첫 회차의 첫 페이지로 대신 표지를 만든다.
  2) 열 수 있는 회차가 하나도 없으면 500이 아니라 404다.
  3) 파일이 모두 있으면 예전처럼 1화 첫 페이지가 표지다.
"""

import io
import os

import pytest
from PIL import Image

from app import covers, scan, services
from conftest import make_chapter_zip


@pytest.fixture(autouse=True)
def no_background_cover_work(monkeypatch):
    """스캔 뒤 백그라운드 표지 사전계산이 캐시를 먼저 채워 테스트가 타이밍에 흔들리지 않게 막고, 캐시도 비운다."""
    async def nothing():
        return None

    monkeypatch.setattr(services, "precompute_covers", nothing)
    covers._cache.clear()
    yield
    covers._cache.clear()


def _series(client, library, count=3):
    """회차마다 첫 페이지 색(빨강 값)이 다른 시리즈: 1화=0, 2화=200, 3화=100. 표지 파일은 없다."""
    folder = library / "카카오" / "헌터"
    for number, red in zip(range(1, count + 1), (0, 200, 100)):
        make_chapter_zip(str(folder / f"{number:04d}.zip"), page_count=2, start_color=red)
    client.post("/api/rescan")
    return scan.make_id("카카오", "헌터"), folder


def _cover_red(response) -> int:
    return Image.open(io.BytesIO(response.content)).convert("RGB").getpixel((0, 0))[0]


def test_cover_comes_from_the_first_chapter_when_all_files_exist(client, library):
    """GIVEN 모든 파일이 있고 표지 캐시는 비어 있을 때"""
    series_id, _ = _series(client, library)

    """WHEN 표지를 요청하면"""
    r = client.get(f"/api/series/{series_id}/cover")

    """THEN 예전처럼 1화 첫 페이지(빨강 0 근처)로 만든다"""
    assert r.status_code == 200
    assert _cover_red(r) < 60


def test_cover_falls_back_to_the_first_openable_chapter(client, library):
    """GIVEN 1화 파일이 옮겨졌는데 서버 목록은 재스캔 전이고 표지 캐시도 비어 있을 때"""
    series_id, folder = _series(client, library)
    os.remove(str(folder / "0001.zip"))

    """WHEN 표지를 요청하면"""
    r = client.get(f"/api/series/{series_id}/cover")

    """THEN 500이 아니라, 열 수 있는 첫 회차인 2화 첫 페이지(빨강 200 근처)로 만든다"""
    assert r.status_code == 200
    assert _cover_red(r) > 150


def test_cover_is_not_found_when_no_chapter_file_can_be_opened(client, library):
    """GIVEN 시리즈의 모든 회차 파일이 옮겨졌는데 서버 목록은 재스캔 전일 때"""
    series_id, folder = _series(client, library)
    for number in (1, 2, 3):
        os.remove(str(folder / f"{number:04d}.zip"))

    """WHEN 표지를 요청하면"""
    r = client.get(f"/api/series/{series_id}/cover")

    """THEN 서버 오류(500)가 아니라 404(표지 없음)다"""
    assert r.status_code == 404
