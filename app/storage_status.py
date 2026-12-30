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

CHECK_INTERVAL_SECONDS = 300
CHECK_TIMEOUT_SECONDS = 30
SLOW_AFTER_TIMEOUTS = 3  # 연속 이 횟수만큼 시간 초과면 느림

_monitors: dict[str, "DriveMonitor"] = {}


async def _spawn_probe(path: str):
    return await asyncio.create_subprocess_exec(
        sys.executable, "-I", storage_probe.__file__, path,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )


class DriveMonitor:
    """드라이브 하나의 상태: unknown(확인 전) / ok / slow(계속 시간 초과) / empty(회차 파일 없음) / error(못 읽음).

    앞 확인의 프로세스가 끝나기 전에는 새로 확인하지 않는다 - 멈춘 드라이브에 읽기를 쌓지 않기 위해서다.
    """

    def __init__(self, platform: str, path: str, *, spawn=_spawn_probe, interval=CHECK_INTERVAL_SECONDS,
                 timeout=CHECK_TIMEOUT_SECONDS):
        self.platform = platform
        self.path = path
        self.status = "unknown"
        self.since: datetime | None = None
        self._spawn = spawn
        self._interval = interval
        self._timeout = timeout
        self._timeouts = 0  # 연속 시간 초과 횟수
        self._process = None
        self._reading: asyncio.Task | None = None

    async def run(self) -> None:
        try:
            while True:
                await self._check()
                await asyncio.sleep(self._interval)
        finally:
            if self._reading and not self._reading.done():
                self._kill()
                self._reading.cancel()
                await asyncio.gather(self._reading, return_exceptions=True)

    async def _check(self) -> None:
        if self._reading and not self._reading.done():
            self._record("timeout")  # 강제 종료가 통하지 않은 읽기가 아직 남아 있다
            return
        result = await self._read_once()
        if result in ("empty", "error") and self._reading.done():
            # 한 번의 실패로는 끊김으로 보지 않는다. 다시 읽어 확인하지 못하면(시간 초과 등) 앞의 실패를 확정한다
            again = await self._read_once()
            result = again if again in ("ok", "empty", "error") else result
        if result:
            self._record(result)

    async def _read_once(self) -> str | None:
        """ok / empty / error / timeout. 확인 프로세스를 시작하지 못하면 None."""
        try:
            self._process = await self._spawn(self.path)
        except OSError:
            log.exception(f"'{self.platform}' 연결 확인 프로세스를 시작하지 못했습니다")
            return None
        self._reading = asyncio.create_task(self._process.communicate())
        done, _ = await asyncio.wait({self._reading}, timeout=self._timeout)
        if not done:
            self._kill()
            await asyncio.wait({self._reading}, timeout=self._timeout)  # 정상이라면 바로 끝난다
            return "timeout"
        output = self._reading.result()[0].decode(errors="replace").strip()
        return output if output in ("ok", "empty") else "error"

    def _kill(self) -> None:
        try:
            self._process.kill()
        except ProcessLookupError:
            pass  # 그 사이에 끝났다

    def _record(self, result: str) -> None:
        if result != "timeout":
            self._timeouts = 0
            self._apply(result)
            return
        self._timeouts += 1
        if self._timeouts >= SLOW_AFTER_TIMEOUTS and self.status not in ("error", "empty"):
            self._apply("slow")

    def _apply(self, status: str) -> None:
        if status == self.status:
            return
        if status == "ok":
            if self.status != "unknown":
                log.info(f"'{self.platform}' 네트워크 드라이브가 다시 읽힙니다")
        elif status == "slow":
            log.warning(f"'{self.platform}' 네트워크 드라이브 읽기가 {SLOW_AFTER_TIMEOUTS}회 연속 {self._timeout}초를 넘었습니다")
        else:
            log.warning(f"'{self.platform}' 네트워크 드라이브를 읽지 못합니다 ({status})")
        self.status = status
        self.since = datetime.now()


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
