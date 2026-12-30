"""
네트워크 드라이브마다 연결 상태를 주기적으로 확인해 기억한다(화면은 routers/storage.py로 가져간다).

확인은 드라이브마다, 확인마다 별도 프로세스라서 한 드라이브의 멈춘 읽기가 다른 드라이브나 서버의 다른 일을 막지 않는다.
"""

import asyncio
import logging
import os
import sys
from datetime import datetime

from . import network_mounts, scan, storage_probe

log = logging.getLogger("webtoon-server")

OK_INTERVAL_SECONDS = 60
DOWN_INTERVAL_SECONDS = 30
CHECK_TIMEOUT_SECONDS = 60
MAX_PENDING_CHECKS = 3  # 강제 종료해도 끝나지 않는 확인이 쌓이는 상한(드라이브당)

_monitors: dict[str, "DriveMonitor"] = {}


async def _spawn_probe(path: str):
    return await asyncio.create_subprocess_exec(
        sys.executable, "-I", storage_probe.__file__, path,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )


class DriveMonitor:
    """드라이브 하나의 상태: unknown(확인 전) / ok / empty(회차 파일 없음) / error(못 읽음)."""

    def __init__(self, platform: str, path: str, *, spawn=_spawn_probe, ok_interval=OK_INTERVAL_SECONDS,
                 down_interval=DOWN_INTERVAL_SECONDS, timeout=CHECK_TIMEOUT_SECONDS):
        self.platform = platform
        self.path = path
        self.status = "unknown"
        self.since: datetime | None = None
        self._spawn = spawn
        self._ok_interval = ok_interval
        self._down_interval = down_interval
        self._timeout = timeout
        self._pending: set[asyncio.Task] = set()  # 아직 끝나지 않은 확인 프로세스
        self._checks: set[asyncio.Task] = set()
        self._started = 0
        self._applied = 0
        self._changed = asyncio.Event()

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    async def run(self) -> None:
        """앞 확인이 안 끝나도 정해진 간격으로 새로 확인한다 - 그래야 드라이브가 돌아온 것을 바로 안다."""
        try:
            while True:
                if len(self._pending) < MAX_PENDING_CHECKS:
                    self._started += 1
                    check = asyncio.create_task(self._check(self._started))
                    self._checks.add(check)
                    check.add_done_callback(self._checks.discard)
                await self._wait_next()
        finally:
            for check in self._checks:
                check.cancel()
            await asyncio.gather(*self._checks, return_exceptions=True)

    async def _wait_next(self) -> None:
        """다음 확인까지 기다린다. 상태가 바뀌면 바뀐 상태의 간격으로 다시 센다."""
        while True:
            self._changed.clear()
            interval = self._ok_interval if self.status in ("unknown", "ok") else self._down_interval
            try:
                await asyncio.wait_for(self._changed.wait(), interval)
            except TimeoutError:
                return

    async def _check(self, number: int) -> None:
        try:
            process = await self._spawn(self.path)
        except OSError:
            log.exception(f"'{self.platform}' 연결 확인 프로세스를 시작하지 못했습니다")
            return
        result = asyncio.create_task(process.communicate())
        self._pending.add(result)
        result.add_done_callback(self._pending.discard)
        try:
            done, _ = await asyncio.wait({result}, timeout=self._timeout)
        except asyncio.CancelledError:
            self._kill(process)
            result.cancel()
            raise
        if done:
            output = result.result()[0].decode(errors="replace").strip()
            self._apply(number, output if output in ("ok", "empty") else "error")
        else:
            self._kill(process)
            self._apply(number, "error")

    @staticmethod
    def _kill(process) -> None:
        try:
            process.kill()
        except ProcessLookupError:
            pass  # 그 사이에 끝났다

    def _apply(self, number: int, status: str) -> None:
        if number < self._applied:
            return  # 늦게 끝난 옛 확인이 새 결과를 덮지 않게
        self._applied = number
        if status == self.status:
            return
        if status == "ok":
            if self.status != "unknown":
                log.info(f"'{self.platform}' 네트워크 드라이브가 다시 읽힙니다")
        else:
            log.warning(f"'{self.platform}' 네트워크 드라이브를 읽지 못합니다 ({status})")
        self.status = status
        self.since = datetime.now()
        self._changed.set()


def watched_platforms() -> list[str]:
    """자동 인식한 드라이브 + SLOW_PLATFORMS에 적은 이름 중 라이브러리에 실제로 있는 것."""
    try:
        existing = set(os.listdir(scan.LIBRARY_ROOT))  # 목록만 읽어 멈춘 마운트를 건드리지 않는다
    except OSError:
        existing = set()
    detected = network_mounts.platforms(scan.LIBRARY_ROOT)
    return sorted(detected | (scan.slow_platforms() & existing))


async def monitor() -> None:
    """서버가 떠 있는 동안 네트워크 드라이브(자동 인식 + SLOW_PLATFORMS)를 모두 지켜본다."""
    _monitors.clear()
    for platform in watched_platforms():
        _monitors[platform] = DriveMonitor(platform, os.path.join(scan.LIBRARY_ROOT, platform))
    if _monitors:
        log.info(f"네트워크 드라이브 연결 상태 확인: {', '.join(_monitors)}")
    await asyncio.gather(*(m.run() for m in _monitors.values()))


def snapshot() -> list[dict]:
    return [
        {
            "platform": m.platform,
            "status": m.status,
            "since": m.since.strftime("%m-%d %H:%M") if m.since else None,
        }
        for m in _monitors.values()
    ]
