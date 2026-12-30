"""
네트워크 드라이브의 파일 내용이 실제로 읽히는지 한 번 확인한다. 별도 프로세스로 실행해 결과(ok/empty/error)를 출력한다 -
읽기가 멈춰도 서버의 스레드를 붙잡지 않고, 프로세스를 강제 종료할 수 있게 하기 위해서다. 읽기만 한다.

목록만 보면 "보이는데 읽기만 멈추는" 끊김을 놓치므로 파일 내용을 읽는다. 큰 압축파일은 처음 읽을 때 수십 초가 걸리기도 해서,
회차 폴더의 작은 파일(cover.jpg, info.xml 등)의 앞부분을 읽고, 작은 파일이 있는 회차 폴더를 찾지 못할 때만 압축파일의 앞부분을
읽는다.
"""

import os
import random
import sys

ARCHIVE_EXTS = (".zip", ".cbz")  # scan.py와 같다. 이 파일은 앱을 import하지 않고 단독으로 실행된다.
SMALL_FILE_BYTES = 512 * 1024  # 이보다 작은 파일만 "작은 파일"로 읽는다
READ_BYTES = 64 * 1024
MAX_SERIES_WITHOUT_SMALL_FILE = 10  # 작은 파일을 찾아 더 둘러보는 회차 폴더 수의 상한


def _read_head(path: str) -> str:
    """앞부분을 읽는다. 내용이 있는 파일이 아무것도 주지 않으면 error."""
    fd = os.open(path, os.O_RDONLY)
    try:
        size = os.fstat(fd).st_size
        return "ok" if os.read(fd, READ_BYTES) or size == 0 else "error"
    finally:
        os.close(fd)


def _shuffled_entries(path: str) -> tuple[list[str], list[str], list[os.DirEntry]]:
    """(하위 폴더, 회차 압축파일, 그 밖의 파일)을 무작위 순서로."""
    folders, archives, others = [], [], []
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_dir():
                folders.append(entry.path)
            elif entry.name.lower().endswith(ARCHIVE_EXTS):
                archives.append(entry.path)
            else:
                others.append(entry)
    random.shuffle(folders)
    random.shuffle(archives)
    random.shuffle(others)
    return folders, archives, others


def _small_file(entries: list[os.DirEntry]) -> str | None:
    for entry in entries:
        if entry.is_file() and 0 < entry.stat().st_size < SMALL_FILE_BYTES:
            return entry.path
    return None


def probe(root: str) -> str:
    """전체를 나열하지 않고 아래로 내려가다 막히면 되돌아가며, 회차 폴더의 파일 하나를 읽는다."""
    stack = [root]
    archives_without_small_file: list[str] = []
    skipped_unreadable = False
    while stack and len(archives_without_small_file) < MAX_SERIES_WITHOUT_SMALL_FILE:
        path = stack.pop()
        try:
            folders, archives, others = _shuffled_entries(path)
            if archives:
                small = _small_file(others)
                if small:
                    return _read_head(small)
                archives_without_small_file.append(archives[0])
        except PermissionError:
            if path == root:
                return "error"
            skipped_unreadable = True  # lost+found처럼 늘 못 읽는 폴더 하나로 끊김이 되지 않게
            continue
        except OSError:
            return "error"
        stack.extend(folders)
    if archives_without_small_file:
        try:
            return _read_head(archives_without_small_file[0])
        except OSError:
            return "error"
    return "error" if skipped_unreadable else "empty"


if __name__ == "__main__":
    print(probe(sys.argv[1]))
