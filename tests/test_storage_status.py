"""
네트워크 드라이브 연결 상태 표시(US-001)의 서버 동작. 인수 기준은 features/US-001-storage-status.feature.
"""

import asyncio
import os
import time

import pytest

from app import network_mounts, scan, services, storage_probe, storage_status
from conftest import make_chapter_zip

MOUNTINFO = (
    "919 909 0:70 /Webtoon/x /{lib}/카카오 rw,noatime - 9p D:\\134 rw\n"
    "921 909 0:108 / /{lib}/원드라이브 ro,relatime master:52 - fuse.rclone onedrive:a\\040b rw\n"
    "922 909 0:109 / /{lib}/구글\\040드라이브 ro,relatime - fuse.rclone gdrive: rw\n"
    "923 909 0:110 / /data rw - fuse.rclone other: rw\n"
)


@pytest.fixture
def mounts(library, tmp_path, monkeypatch):
    """GIVEN rclone 볼륨 두 개와 PC 폴더 하나가 연결된 컨테이너"""
    path = tmp_path / "mountinfo"
    path.write_text(MOUNTINFO.format(lib=str(library).lstrip("/")), encoding="utf-8")
    monkeypatch.setattr(network_mounts, "MOUNTINFO_PATH", str(path))
    monkeypatch.delenv("SLOW_PLATFORMS", raising=False)
    return library


# ── 자동 인식 (F6, F10, F12) ─────────────────────────────────────────────


def test_rclone_mounts_are_recognised_without_configuration(mounts):
    assert scan.slow_platforms() == {"원드라이브", "구글 드라이브"}
    assert not scan.is_slow_platform("카카오")
    assert services.scan_timeout_for("원드라이브") == services.SLOW_PLATFORM_SCAN_TIMEOUT_SECONDS


def test_slow_platforms_setting_adds_to_recognised_drives(mounts, monkeypatch):
    monkeypatch.setenv("SLOW_PLATFORMS", "카카오")
    assert scan.slow_platforms() == {"원드라이브", "구글 드라이브", "카카오"}


def test_recognised_drive_is_scanned_after_local_folders(mounts):
    for name in ("원드라이브", "카카오"):
        (mounts / name).mkdir()
    assert scan.list_platforms_in_scan_order() == ["카카오", "원드라이브"]
    assert services.platforms_in_scope("fast") == ["카카오"]
    assert services.platforms_in_scope("slow") == ["원드라이브"]


def test_missing_mountinfo_means_no_recognised_drive(library, monkeypatch):
    monkeypatch.setattr(network_mounts, "MOUNTINFO_PATH", str(library / "none"))
    monkeypatch.delenv("SLOW_PLATFORMS", raising=False)
    assert scan.slow_platforms() == set()


# ── 읽어서 확인 (F2, F8, C1) ─────────────────────────────────────────────


def test_probe_reads_a_chapter_deep_below_empty_folders(tmp_path):
    for i in range(5):
        (tmp_path / f"빈폴더{i}").mkdir()
    make_chapter_zip(str(tmp_path / "작가" / "시리즈" / "001.cbz"))
    assert {storage_probe.probe(str(tmp_path)) for _ in range(30)} == {"ok"}


def test_probe_reports_empty_only_when_there_is_no_chapter(tmp_path):
    (tmp_path / "시리즈").mkdir()
    (tmp_path / "시리즈" / "info.xml").write_text("x")
    assert storage_probe.probe(str(tmp_path)) == "empty"


def test_probe_reports_error_for_unreadable_folder_and_file(tmp_path, monkeypatch):
    assert storage_probe.probe(str(tmp_path / "없음")) == "error"
    make_chapter_zip(str(tmp_path / "시리즈" / "001.zip"))

    def io_error(*_args):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(storage_probe.os, "pread", io_error)
    assert storage_probe.probe(str(tmp_path)) == "error"


def test_probe_leaves_files_untouched(tmp_path):
    path = tmp_path / "시리즈" / "001.zip"
    make_chapter_zip(str(path))
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    storage_probe.probe(str(tmp_path))
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert [p.name for p in path.parent.iterdir()] == ["001.zip"]


# ── 감시 (F1, F4, F5, F9, F11, Q1, Q2) ───────────────────────────────────


async def _wait_for(condition, seconds=5.0):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "조건이 시간 안에 충족되지 않았습니다"
        await asyncio.sleep(0.02)


def _fast_monitor(path, **kwargs):
    return storage_status.DriveMonitor("원드라이브", str(path), ok_interval=0.1, down_interval=0.1, timeout=1.0, **kwargs)


def test_hung_read_turns_red_and_recovers_without_restart(tmp_path):
    """읽기가 멈추면(FIFO는 열기에서 멈춘다) 끊김, 다시 읽히면 초록. 멈춘 확인은 3개를 넘지 않는다."""
    series = tmp_path / "시리즈"
    series.mkdir()
    os.mkfifo(series / "001.zip")

    async def scenario():
        monitor = _fast_monitor(tmp_path)
        assert monitor.status == "unknown"
        task = asyncio.create_task(monitor.run())
        try:
            await _wait_for(lambda: monitor.status == "error")
            assert monitor.since is not None
            assert monitor.pending_count <= storage_status.MAX_PENDING_CHECKS
            (series / "001.zip").unlink()
            make_chapter_zip(str(series / "001.zip"))
            await _wait_for(lambda: monitor.status == "ok")
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


class _UnkillableProcess:
    """SIGKILL을 보내도 읽기가 돌아올 때까지 끝나지 않는 확인 프로세스."""

    def __init__(self):
        self.returned = asyncio.Event()

    def kill(self):
        pass

    async def communicate(self):
        await self.returned.wait()
        return b"ok\n", b""


def test_unkillable_checks_stop_at_the_limit_until_one_returns(tmp_path):
    async def scenario():
        started = []

        async def spawn(_path):
            started.append(_UnkillableProcess())
            return started[-1]

        monitor = storage_status.DriveMonitor(
            "원드라이브", str(tmp_path), spawn=spawn, ok_interval=0.02, down_interval=0.02, timeout=0.05
        )
        task = asyncio.create_task(monitor.run())
        try:
            await _wait_for(lambda: len(started) == storage_status.MAX_PENDING_CHECKS and monitor.status == "error")
            await asyncio.sleep(0.2)
            assert len(started) == storage_status.MAX_PENDING_CHECKS
            started[0].returned.set()
            await _wait_for(lambda: len(started) > storage_status.MAX_PENDING_CHECKS)
        finally:
            for process in started:
                process.returned.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_one_hung_drive_does_not_delay_another(tmp_path):
    hung = tmp_path / "hung" / "시리즈"
    hung.mkdir(parents=True)
    os.mkfifo(hung / "001.zip")
    make_chapter_zip(str(tmp_path / "fine" / "시리즈" / "001.zip"))

    async def scenario():
        monitors = [_fast_monitor(tmp_path / "hung"), _fast_monitor(tmp_path / "fine")]
        tasks = [asyncio.create_task(m.run()) for m in monitors]
        try:
            await _wait_for(lambda: monitors[1].status == "ok", seconds=0.9)
            await _wait_for(lambda: monitors[0].status == "error")
            assert monitors[1].status == "ok"
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(scenario())


# ── API (F7, C2) ─────────────────────────────────────────────────────────


def test_api_lists_each_recognised_drive_even_when_unreadable(mounts, client):
    """원드라이브 폴더 자체가 없어도(시작부터 못 읽음) 목록에 있고 끊김이 된다. 원격 경로는 내보내지 않는다."""
    deadline = time.monotonic() + 10
    while True:
        drives = client.get("/api/storage-status").json()["drives"]
        if all(d["status"] == "error" for d in drives):
            break
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert sorted(d["platform"] for d in drives) == ["구글 드라이브", "원드라이브"]
    assert all(set(d) == {"platform", "status", "since"} for d in drives)


def test_api_is_hidden_from_shared_profiles(library):
    from types import SimpleNamespace

    from fastapi import HTTPException

    from app.routers import storage

    request = SimpleNamespace(state=SimpleNamespace(profile={"id": 1}))
    with pytest.raises(HTTPException) as error:
        for dependency in storage.router.dependencies:
            dependency.dependency(request)
    assert error.value.status_code == 404


def test_misspelled_slow_platform_is_not_watched_as_a_disconnected_drive(mounts, monkeypatch):
    """SLOW_PLATFORMS의 오타·뺀 태그는 감시하지 않는다(재시작해도 안 사라지는 빨간 점이 되지 않게). 자동 인식은 그대로."""
    (mounts / "카카오").mkdir()
    monkeypatch.setenv("SLOW_PLATFORMS", "카카오,원드라이브오타")
    assert storage_status.watched_platforms() == ["구글 드라이브", "원드라이브", "카카오"]
