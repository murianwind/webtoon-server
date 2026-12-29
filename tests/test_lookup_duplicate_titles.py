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
    """hidden 폴더(제외 설정)와 visible 폴더(선택)에 1·2화를 만들고, 보이는 쪽을 1·2화 모두 읽음 처리한다."""
    from app import db, scan

    for folder in filter(None, (hidden, visible)):
        for n in (1, 2):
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
