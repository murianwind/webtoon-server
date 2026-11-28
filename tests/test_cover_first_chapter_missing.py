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


# ---- 대체 표지는 건너뛴 회차가 다시 생기면 원래 표지로 바로잡힌다 ----

def _restore(folder, number, red):
    make_chapter_zip(str(folder / f"{number:04d}.zip"), page_count=2, start_color=red)


def test_fallback_cover_is_replaced_once_the_missing_first_chapter_comes_back(client, library):
    """GIVEN 1화가 없어 2화로 대신 만든 표지가 서버에 캐시된 상태(재스캔 전)"""
    series_id, folder = _series(client, library)
    os.remove(str(folder / "0001.zip"))
    assert _cover_red(client.get(f"/api/series/{series_id}/cover")) > 150

    """WHEN 1화 파일이 다시 생기고(수정 시각이 같아 서버 목록의 표지 기준값은 그대로) 표지를 다시 요청하면"""
    _restore(folder, 1, 0)
    r = client.get(f"/api/series/{series_id}/cover")

    """THEN 캐시된 2화 표지를 계속 내보내지 않고 원래 1화 표지로 바로잡힌다"""
    assert r.status_code == 200
    assert _cover_red(r) < 60


def test_fallback_cover_is_replaced_when_a_closer_chapter_comes_back(client, library):
    """GIVEN 1,2화가 없어 3화로 대신 만든 표지가 캐시된 상태"""
    series_id, folder = _series(client, library)
    os.remove(str(folder / "0001.zip"))
    os.remove(str(folder / "0002.zip"))
    assert 60 < _cover_red(client.get(f"/api/series/{series_id}/cover")) < 150

    """WHEN 2화만 다시 생기면"""
    _restore(folder, 2, 200)
    r = client.get(f"/api/series/{series_id}/cover")

    """THEN 3화가 아니라 더 앞선 2화 표지로 바로잡힌다"""
    assert _cover_red(r) > 150


def test_fallback_cover_is_reused_while_nothing_has_come_back(client, library, monkeypatch):
    """GIVEN 2화로 대신 만든 표지가 캐시된 상태에서 1화는 계속 없을 때"""
    series_id, folder = _series(client, library)
    os.remove(str(folder / "0001.zip"))
    client.get(f"/api/series/{series_id}/cover")
    calls = []
    real = covers.generate_and_cache_cover_from_zip

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(covers, "generate_and_cache_cover_from_zip", counting)

    """WHEN 표지를 다시 요청하면"""
    r = client.get(f"/api/series/{series_id}/cover")

    """THEN 매번 다시 만들지 않고 캐시된 것을 쓴다"""
    assert r.status_code == 200 and calls == []


def test_normal_cached_cover_is_served_without_touching_the_files(client, library):
    """GIVEN 정상(1화) 표지가 캐시된 뒤 1화 파일이 옮겨진 상태"""
    series_id, folder = _series(client, library)
    assert _cover_red(client.get(f"/api/series/{series_id}/cover")) < 60
    os.remove(str(folder / "0001.zip"))

    """WHEN 표지를 다시 요청하면"""
    r = client.get(f"/api/series/{series_id}/cover")

    """THEN 예전처럼 파일을 확인하지 않고 캐시된 1화 표지를 그대로 쓴다(대체 표지만 재확인 대상)"""
    assert r.status_code == 200 and _cover_red(r) < 60
