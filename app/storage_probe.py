"""
네트워크 드라이브의 파일 내용이 실제로 읽히는지 한 번 확인한다. 별도 프로세스로 실행해 결과(ok/empty/error)를 출력한다 -
읽기가 멈춰도 서버의 스레드를 붙잡지 않고, 프로세스를 강제 종료할 수 있게 하기 위해서다. 읽기만 한다.

목록만 보면 "보이는데 읽기만 멈추는" 끊김을 놓치므로 파일 내용을 읽는다. VFS 캐시가 대신 답하는 일을 줄이려고 매번 무작위
파일의 무작위 위치를 읽는다.
"""

import os
import random
import sys

ARCHIVE_EXTS = (".zip", ".cbz")  # scan.py와 같다. 이 파일은 앱을 import하지 않고 단독으로 실행된다.
READ_BYTES = 4096


def _read_somewhere(path: str) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        size = os.fstat(fd).st_size
        os.pread(fd, READ_BYTES, random.randrange(max(size - READ_BYTES, 0) + 1))
    finally:
        os.close(fd)


def _shuffled_entries(path: str) -> tuple[list[str], list[str]]:
    """(하위 폴더, 회차 압축파일)을 무작위 순서로."""
    folders, archives = [], []
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_dir():
                folders.append(entry.path)
            elif entry.name.lower().endswith(ARCHIVE_EXTS):
                archives.append(entry.path)
    random.shuffle(folders)
    random.shuffle(archives)
    return folders, archives


def probe(root: str) -> str:
    """전체를 나열하지 않고 아래로 내려가다 막히면 되돌아가며, 처음 만난 압축파일을 읽는다."""
    stack = [root]
    skipped_unreadable = False
    while stack:
        path = stack.pop()
        try:
            folders, archives = _shuffled_entries(path)
            if archives:
                _read_somewhere(archives[0])
                return "ok"
        except PermissionError:
            if path == root:
                return "error"
            skipped_unreadable = True  # lost+found처럼 늘 못 읽는 폴더 하나로 끊김이 되지 않게
            continue
        except OSError:
            return "error"
        stack.extend(folders)
    return "error" if skipped_unreadable else "empty"


if __name__ == "__main__":
    print(probe(sys.argv[1]))
