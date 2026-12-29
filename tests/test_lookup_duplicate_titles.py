"""
제목(폴더명)이 같은 시리즈가 여럿일 때의 lookup API 회귀 테스트.

증상: 관리자 목록에서 제외(숨김)한 시리즈가 카탈로그에 먼저 등록되어 있으면 /api/lookup/read-state와
/api/lookup/latest가 그 숨긴 시리즈를 돌려줘서, webtoon-manager가 다 읽은 회차를 "안 읽음"으로 판단했다.
"""

import pytest

from conftest import make_chapter_zip

TITLE = "읽음테스트"


def _put_first_in_catalog(series_id):
    """카탈로그 순서는 플랫폼 스캔이 끝난 순서에 달려 있어서, 결함이 나는 순서(숨긴 쪽이 먼저)를 직접 고정한다."""
    from app import catalog

    series_map = catalog._state["series"]
    catalog._state["series"] = {series_id: series_map[series_id], **series_map}


def _setup(client, library, hidden, visible):
    """hidden 폴더(제외 설정)에 1~3화, visible 폴더(선택)에 1·2화를 만들고, 보이는 쪽을 모두 읽음 처리한다.

    숨긴 쪽의 화수를 더 많게 두는 이유: 최신화 기준으로는 숨긴 쪽이 이기므로, 제외 필터가 빠지면 테스트가 실패한다.
    """
    from app import db, scan

    for folder, numbers in ((hidden, (1, 2, 3)), (visible, (1, 2))):
        for n in numbers if folder else ():
            make_chapter_zip(str(library.joinpath(*folder) / f"{n:03d}.zip"))
    client.post("/api/rescan")

    ids = []
    for folder in (hidden, visible):
        ids.append(scan.make_id(folder[0], "/".join(folder[1:])) if folder else None)
    hidden_id, visible_id = ids
    client.post("/api/series-folders/exclude", json={"platform": hidden[0], "series": "/".join(hidden[1:])})
    _put_first_in_catalog(hidden_id)
    if visible_id:
        chapters = client.get(f"/api/series/{visible_id}/chapters").json()["chapters"]
        db.mark_chapters_read(visible_id, [c["id"] for c in chapters])
    return hidden_id, visible_id


@pytest.mark.parametrize(
    ("hidden", "visible", "platform"),
    [
        pytest.param(("archive", TITLE), ("naver", TITLE), None, id="다른-플랫폼"),
        pytest.param(("naver", "지난것", TITLE), ("naver", TITLE), "naver", id="같은-플랫폼-하위폴더"),
    ],
)
def test_lookup_prefers_series_that_is_not_excluded(client, library, hidden, visible, platform):
    """GIVEN 같은 제목의 제외한 시리즈가 카탈로그에 먼저 있고, 제외하지 않은 쪽은 다 읽었을 때"""
    _, visible_id = _setup(client, library, hidden, visible)
    params = {"series": TITLE, **({"platform": platform} if platform else {})}

    """WHEN read-state와 latest를 호출하면"""
    read_state = client.get("/api/lookup/read-state", params=params).json()
    latest = client.get("/api/lookup/latest", params=params).json()

    """THEN 둘 다 제외하지 않은 시리즈를 돌려준다"""
    assert read_state == {"series_id": visible_id, "read_numbers": [1, 2]}
    assert latest["series_id"] == visible_id


def test_lookup_still_finds_series_when_only_excluded_one_exists(client, library):
    """GIVEN 그 제목의 시리즈가 제외한 것뿐일 때"""
    hidden_id, _ = _setup(client, library, ("archive", TITLE), None)

    """WHEN read-state를 호출하면 THEN 기존처럼 그 시리즈를 돌려준다(404가 아니다)"""
    r = client.get("/api/lookup/read-state", params={"series": TITLE})
    assert r.json() == {"series_id": hidden_id, "read_numbers": []}


def _series_with(library, platform, numbers):
    for n in numbers:
        make_chapter_zip(str(library / platform / TITLE / f"{n:03d}.zip"))


@pytest.mark.parametrize("latest_platform", ["archive", "naver"])
def test_lookup_picks_series_with_latest_episode_among_visible_ones(client, library, latest_platform):
    """GIVEN 제외하지 않은 동명 시리즈가 둘이고, 최신화가 있는 쪽이 카탈로그에 나중에 있을 때"""
    from app import scan

    other = "naver" if latest_platform == "archive" else "archive"
    _series_with(library, other, (1, 2))
    _series_with(library, latest_platform, (1, 2, 3))
    client.post("/api/rescan")
    _put_first_in_catalog(scan.make_id(other, TITLE))

    """WHEN read-state와 latest를 호출하면"""
    read_state = client.get("/api/lookup/read-state", params={"series": TITLE}).json()
    latest = client.get("/api/lookup/latest", params={"series": TITLE}).json()

    """THEN 화수가 가장 뒤까지 있는 시리즈를 돌려준다"""
    expected = scan.make_id(latest_platform, TITLE)
    assert read_state["series_id"] == expected
    assert latest["series_id"] == expected


def test_lookup_breaks_same_latest_number_by_newer_file(client, library):
    """GIVEN 두 시리즈의 마지막 화수가 같고 한쪽 파일이 더 나중에 들어왔을 때"""
    import os

    from app import scan

    _series_with(library, "archive", (1, 2))
    _series_with(library, "naver", (1, 2))
    for platform, mtime in (("archive", 1_000_000), ("naver", 2_000_000)):
        for n in (1, 2):
            os.utime(library / platform / TITLE / f"{n:03d}.zip", (mtime, mtime))
    client.post("/api/rescan")
    _put_first_in_catalog(scan.make_id("archive", TITLE))

    """WHEN latest를 호출하면 THEN 더 나중에 들어온 파일이 있는 쪽을 돌려준다"""
    r = client.get("/api/lookup/latest", params={"series": TITLE})
    assert r.json()["series_id"] == scan.make_id("naver", TITLE)
