"""
LIBRARY_ROOT 바로 아래에 연결된 네트워크 드라이브를 마운트 종류로 알아낸다.

Docker 볼륨은 컨테이너가 시작할 때 붙으므로 한 번 읽은 결과를 그대로 쓴다. Windows의 PC 폴더(9p)는 넣지 않는다 -
드라이브 문자나 동기화 폴더로 연결한 클라우드는 PC 폴더와 구분되지 않아 SLOW_PLATFORMS로 직접 적는다.
"""

import functools
import os
import re

MOUNTINFO_PATH = "/proc/self/mountinfo"
NETWORK_FSTYPES = frozenset({"fuse.rclone", "fuse.sshfs", "cifs", "smb3", "nfs", "nfs4"})


def _unescape(field: str) -> str:
    """mountinfo는 공백 등을 \\040 같은 8진수로 적는다."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def platforms(library_root: str) -> frozenset[str]:
    return _read_platforms(MOUNTINFO_PATH, library_root)


@functools.lru_cache(maxsize=4)
def _read_platforms(mountinfo_path: str, library_root: str) -> frozenset[str]:
    try:
        with open(mountinfo_path, encoding="utf-8", errors="surrogateescape") as f:
            lines = f.read().splitlines()
    except OSError:
        return frozenset()  # 리눅스가 아니면 알 수 없다
    root = os.path.normpath(library_root)
    found = set()
    for line in lines:
        # "ID 부모ID major:minor 루트 마운트위치 옵션 [선택필드] - 종류 원본 옵션"
        before, separator, after = line.partition(" - ")
        fields = before.split()
        if not separator or len(fields) < 5 or after.split(" ", 1)[0] not in NETWORK_FSTYPES:
            continue
        parent, name = os.path.split(_unescape(fields[4]))
        if parent == root:
            found.add(name)
    return frozenset(found)
