"""
info.xml 파싱 방어 테스트.

라이브러리 폴더의 info.xml은 외부(다운로더, 공유받은 폴더 등)에서 온 파일일 수 있다. 표준 XML 파서는 DOCTYPE/ENTITY로
메모리를 부풀리는 입력("billion laughs")에 취약할 수 있어서, (1) 크기 상한을 넘으면 읽지 않고, (2) DOCTYPE/ENTITY 선언이
있으면 거부한다. 거부된 파일은 "info.xml 없음"과 똑같이 취급하고(None) 경고만 남기며, 스캔은 계속된다.
"""

import logging

import pytest

from app import scan

VALID = """<?xml version="1.0" encoding="utf-8"?>
<ComicInfo>
  <Summary>줄거리</Summary>
  <Writer>작가</Writer>
  <Genre>액션, 판타지</Genre>
  <AgeRating>전체 이용가</AgeRating>
</ComicInfo>
"""

BILLION_LAUGHS = """<?xml version="1.0"?>
<!DOCTYPE lolz [
  <!ENTITY lol "lol">
  <!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
  <!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">
]>
<ComicInfo><Summary>&lol3;</Summary></ComicInfo>
"""


@pytest.fixture
def series_dir(tmp_path):
    folder = tmp_path / "series"
    folder.mkdir()
    return folder


def _write(folder, content, encoding="utf-8"):
    (folder / "info.xml").write_bytes(content.encode(encoding))


def test_a_normal_info_xml_is_still_parsed(series_dir):
    """GIVEN 평범한 info.xml"""
    _write(series_dir, VALID)

    """WHEN 읽으면 THEN 필드가 그대로 뽑힌다"""
    info = scan._parse_series_info(str(series_dir))
    assert info["summary"] == "줄거리"
    assert info["genres"] == ["액션", "판타지"]


def test_entity_expansion_bombs_are_rejected(series_dir, caplog):
    """GIVEN 엔티티를 겹쳐 확장하는 info.xml"""
    _write(series_dir, BILLION_LAUGHS)

    """WHEN 읽으면"""
    with caplog.at_level(logging.WARNING, logger="webtoon-server"):
        info = scan._parse_series_info(str(series_dir))

    """THEN 확장하지 않고 None이며, 경고가 남는다"""
    assert info is None
    assert any("info.xml" in r.getMessage() for r in caplog.records)


def test_any_doctype_declaration_is_rejected_even_without_entities(series_dir):
    """GIVEN 엔티티 없이 DOCTYPE만 있는 info.xml"""
    _write(series_dir, '<?xml version="1.0"?>\n<!DOCTYPE ComicInfo>\n<ComicInfo><Summary>x</Summary></ComicInfo>')

    """THEN 거부된다(ComicInfo 표준 파일에는 DOCTYPE이 필요 없다)"""
    assert scan._parse_series_info(str(series_dir)) is None


def test_the_check_is_not_fooled_by_the_file_encoding(series_dir):
    """GIVEN UTF-16으로 저장된 엔티티 폭탄(바이트 검색으로는 'DOCTYPE'이 안 보이는 경우)"""
    _write(series_dir, BILLION_LAUGHS.replace('encoding="utf-8"', ""), encoding="utf-16")

    """THEN 그래도 거부된다"""
    assert scan._parse_series_info(str(series_dir)) is None


def test_text_that_merely_mentions_doctype_is_not_rejected(series_dir):
    """GIVEN 줄거리 본문에 '<!DOCTYPE' 글자가 (이스케이프된 채) 들어 있는 정상 파일"""
    _write(series_dir, VALID.replace("줄거리", "&lt;!DOCTYPE 이 나오는 이야기"))

    """THEN 오탐 없이 정상 파싱된다"""
    assert scan._parse_series_info(str(series_dir))["summary"] == "<!DOCTYPE 이 나오는 이야기"


def test_a_file_over_the_size_limit_is_not_parsed(series_dir, monkeypatch, caplog):
    """GIVEN 크기 상한을 정상 파일보다 조금 작게 낮춘 상태"""
    _write(series_dir, VALID)
    size = (series_dir / "info.xml").stat().st_size
    monkeypatch.setattr(scan, "INFO_MAX_BYTES", size - 1)

    """WHEN 읽으면 THEN 파싱하지 않고 None이며 경고가 남는다"""
    with caplog.at_level(logging.WARNING, logger="webtoon-server"):
        assert scan._parse_series_info(str(series_dir)) is None
    assert any("info.xml" in r.getMessage() for r in caplog.records)

    """AND 상한이 파일 크기와 같으면(경계) 정상 파싱된다"""
    monkeypatch.setattr(scan, "INFO_MAX_BYTES", size)
    assert scan._parse_series_info(str(series_dir))["writer"] == "작가"


def test_the_size_limit_is_enforced_while_reading_not_only_from_the_file_size(series_dir, monkeypatch):
    """GIVEN 파일 크기 조회(stat)가 작게 나오는 상황(읽는 도중 커지는 파일 등)에서도"""
    _write(series_dir, VALID)
    size = (series_dir / "info.xml").stat().st_size
    monkeypatch.setattr(scan, "INFO_MAX_BYTES", size - 1)
    monkeypatch.setattr(scan.os.path, "getsize", lambda _path: 1)

    """THEN 실제로 읽은 바이트가 상한을 넘으면 거부한다"""
    assert scan._parse_series_info(str(series_dir)) is None


def test_a_utf16_file_exactly_at_the_size_limit_is_parsed(series_dir, monkeypatch):
    """GIVEN UTF-16으로 저장된 정상 파일과, 상한을 정확히 그 파일 크기로 맞춘 상태(바이트 기준 경계)"""
    _write(series_dir, VALID.replace('encoding="utf-8"', ""), encoding="utf-16")
    size = (series_dir / "info.xml").stat().st_size
    monkeypatch.setattr(scan, "INFO_MAX_BYTES", size)

    """THEN 상한과 같은 크기는 정상 파싱되고"""
    assert scan._parse_series_info(str(series_dir))["summary"] == "줄거리"

    """AND 상한이 1바이트 작아지면 같은 파일이 거부된다"""
    monkeypatch.setattr(scan, "INFO_MAX_BYTES", size - 1)
    assert scan._parse_series_info(str(series_dir)) is None


@pytest.mark.parametrize("content", ["<ComicInfo><Summary>닫히지 않은 태그", ""], ids=["malformed", "empty"])
def test_malformed_or_empty_files_are_ignored_with_a_warning(series_dir, caplog, content):
    """GIVEN 깨진 XML(닫히지 않은 태그)이나 빈 info.xml"""
    _write(series_dir, content)

    """WHEN 읽으면"""
    with caplog.at_level(logging.WARNING, logger="webtoon-server"):
        info = scan._parse_series_info(str(series_dir))

    """THEN 예외 없이 None이고, 경고가 남는다(스캔은 계속된다)"""
    assert info is None
    assert any("info.xml" in r.getMessage() for r in caplog.records)
