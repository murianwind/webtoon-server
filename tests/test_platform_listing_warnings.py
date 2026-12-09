"""플랫폼 폴더를 읽을 수 없을 때 조용히 건너뛰지 않고 로그로 알린다 (이슈 #17 후속).

실제 사례: 비특권(PUID/PGID)으로 바꾼 뒤 rclone 볼륨이 root에게만 열려 있어 원드라이브 폴더의
stat이 "Permission denied"였는데, 서버는 그 폴더를 '폴더가 아님'으로 보고 로그 없이 빼버려서
원인을 찾기 어려웠다. 이제는 이유와 확인할 것을 경고로 남긴다.
"""

import logging
import os

import pytest

from app import scan


@pytest.fixture(autouse=True)
def _fresh_warning_memory(monkeypatch):
    # 같은 경고를 한 번만 내기 위한 모듈 상태가 테스트끼리 섞이지 않게 한다.
    monkeypatch.setattr(scan, "_reported_platform_problems", set())


@pytest.fixture
def warnings_log(caplog):
    caplog.set_level(logging.WARNING, logger="webtoon-server")
    return caplog


def _warning_messages(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def _deny_stat_for(monkeypatch, denied_path):
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        if str(path) == str(denied_path):
            raise PermissionError(13, "Permission denied")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(scan.os, "stat", stat)


def test_unreadable_platform_folder_is_skipped_with_a_warning(library, warnings_log, monkeypatch):
    (library / "네이버").mkdir()
    (library / "원드라이브").mkdir()
    _deny_stat_for(monkeypatch, library / "원드라이브")

    platforms = scan.list_platforms_in_scan_order()

    assert platforms == ["네이버"]  # 읽을 수 있는 폴더는 영향받지 않는다
    messages = _warning_messages(warnings_log)
    assert len(messages) == 1
    assert "원드라이브" in messages[0]
    assert "Permission denied" in messages[0]
    assert "PUID" in messages[0]  # 무엇을 확인해야 하는지 알려 준다


def test_slow_platform_that_does_not_exist_is_reported(library, warnings_log, monkeypatch):
    (library / "네이버").mkdir()
    monkeypatch.setenv("SLOW_PLATFORMS", "원드라이브")

    platforms = scan.list_platforms_in_scan_order()

    assert platforms == ["네이버"]
    messages = _warning_messages(warnings_log)
    assert len(messages) == 1
    assert "SLOW_PLATFORMS" in messages[0] and "원드라이브" in messages[0]


def test_unreadable_slow_platform_is_reported_only_once(library, warnings_log, monkeypatch):
    (library / "원드라이브").mkdir()
    monkeypatch.setenv("SLOW_PLATFORMS", "원드라이브")
    _deny_stat_for(monkeypatch, library / "원드라이브")

    scan.list_platforms_in_scan_order()

    assert len(_warning_messages(warnings_log)) == 1  # "읽을 수 없음"과 "찾지 못함"이 겹쳐 두 번 뜨지 않는다


def test_healthy_library_logs_no_warning(library, warnings_log, monkeypatch):
    (library / "네이버").mkdir()
    (library / "원드라이브").mkdir()
    monkeypatch.setenv("SLOW_PLATFORMS", "원드라이브")

    assert scan.list_platforms_in_scan_order() == ["네이버", "원드라이브"]
    assert _warning_messages(warnings_log) == []


def test_plain_files_in_the_library_root_are_ignored_silently(library, warnings_log):
    (library / "네이버").mkdir()
    (library / "readme.txt").write_text("not a platform")

    assert scan.list_platforms_in_scan_order() == ["네이버"]
    assert _warning_messages(warnings_log) == []


def test_same_problem_is_logged_once_across_repeated_calls(library, warnings_log, monkeypatch):
    # scan-status 폴링처럼 같은 목록을 계속 읽어도 로그가 넘치지 않아야 한다.
    (library / "원드라이브").mkdir()
    _deny_stat_for(monkeypatch, library / "원드라이브")
    monkeypatch.setenv("SLOW_PLATFORMS", "오타폴더")

    for _ in range(5):
        scan.list_platforms_in_scan_order()

    assert len(_warning_messages(warnings_log)) == 2  # 읽을 수 없는 폴더 1건 + 없는 SLOW 폴더 1건


def test_problem_is_logged_again_after_it_was_fixed_and_came_back(library, warnings_log, monkeypatch):
    (library / "원드라이브").mkdir()
    real_stat = os.stat
    denied = {"on": True}

    def stat(path, *args, **kwargs):
        if denied["on"] and str(path) == str(library / "원드라이브"):
            raise PermissionError(13, "Permission denied")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(scan.os, "stat", stat)

    scan.list_platforms_in_scan_order()   # 경고 1
    denied["on"] = False
    scan.list_platforms_in_scan_order()   # 해결됨(경고 없음)
    denied["on"] = True
    scan.list_platforms_in_scan_order()   # 다시 문제 -> 경고 2

    assert len(_warning_messages(warnings_log)) == 2


def test_broken_symlink_is_not_blamed_on_permissions(library, warnings_log):
    (library / "네이버").mkdir()
    os.symlink(library / "없는곳", library / "깨진링크")

    assert scan.list_platforms_in_scan_order() == ["네이버"]
    messages = _warning_messages(warnings_log)
    assert len(messages) == 1
    assert "깨진링크" in messages[0]
    assert "PUID" not in messages[0]  # 권한 문제가 아니므로 권한 안내를 붙이지 않는다


def test_unreadable_library_root_returns_empty_with_a_warning(library, warnings_log, monkeypatch):
    def listdir(path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(scan.os, "listdir", listdir)

    assert scan.list_platforms_in_scan_order() == []
    messages = _warning_messages(warnings_log)
    assert len(messages) == 1 and "Permission denied" in messages[0]


def test_slow_name_matching_a_plain_file_is_reported_as_not_found(library, warnings_log, monkeypatch):
    (library / "원드라이브").write_text("폴더가 아니라 파일")
    monkeypatch.setenv("SLOW_PLATFORMS", "원드라이브")

    assert scan.list_platforms_in_scan_order() == []
    messages = _warning_messages(warnings_log)
    assert len(messages) == 1 and "SLOW_PLATFORMS" in messages[0]


def test_unreadable_library_root_stat_returns_empty_with_a_warning(library, warnings_log, monkeypatch):
    # isdir()는 stat 권한 오류를 '폴더 없음'으로 삼킨다. 루트 자체의 권한 문제도 알려야 한다.
    _deny_stat_for(monkeypatch, library)

    assert scan.list_platforms_in_scan_order() == []
    messages = _warning_messages(warnings_log)
    assert len(messages) == 1 and "Permission denied" in messages[0]


def test_missing_library_root_stays_silent(library, warnings_log, monkeypatch):
    monkeypatch.setattr(scan, "LIBRARY_ROOT", str(library / "없는곳"))

    assert scan.list_platforms_in_scan_order() == []
    assert _warning_messages(warnings_log) == []


def test_concurrent_calls_report_the_same_problem_once(library, warnings_log, monkeypatch):
    import threading

    (library / "원드라이브").mkdir()
    _deny_stat_for(monkeypatch, library / "원드라이브")
    barrier = threading.Barrier(8)

    def call():
        barrier.wait()
        for _ in range(20):
            scan.list_platforms_in_scan_order()

    threads = [threading.Thread(target=call) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(_warning_messages(warnings_log)) == 1
