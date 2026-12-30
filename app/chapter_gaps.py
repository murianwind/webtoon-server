"""
회차 번호가 건너뛴 곳(예: 185 다음이 303)을 찾아, 스크롤로 이어 읽을 수 있는 구간을 나눈다.

회차 번호는 zip 파일명 맨 앞 숫자(sort_key)다. 바로 앞 회차보다 1보다 크게 뛰면 그 사이에서 끊긴다.
같은 번호(분할 회차)는 이어진 것으로 보고, 파일명이 숫자로 시작하지 않는 회차(번외편 등)는 번호를 알 수
없으니 끊김을 만들지 않는다. 빈 회차가 채워지면 재스캔 결과로 다시 계산되므로 따로 저장하지 않는다.

리더의 무한 스크롤, 이어보기(continue), 구간 끝 완독 처리, 사이드바의 연한 색 표시, 회차 겹침 계산 대상이 모두
이 판단을 쓴다.
"""


def _number(chapter: dict) -> int | None:
    """회차 번호. 파일명이 숫자로 시작하지 않으면(sort_key가 0으로 채워진 경우) 알 수 없음(None)."""
    return chapter["sort_key"] if chapter["filename"][:1].isdigit() else None


def _has_gap_between(previous: dict, following: dict) -> bool:
    before, after = _number(previous), _number(following)
    return before is not None and after is not None and after - before > 1


def continues_after(chapters: list, index: int) -> bool:
    """index번 회차 다음 회차를 스크롤로 이어 읽을 수 있는지. 마지막 회차이거나 다음에서 끊기면 False."""
    return index + 1 < len(chapters) and not _has_gap_between(chapters[index], chapters[index + 1])


def segment_numbers(chapters: list) -> list[int]:
    """회차마다 이어진 구간 번호(0부터)를 돌려준다. 끊길 때마다 1씩 늘어난다."""
    segments = []
    current = 0
    for index in range(len(chapters)):
        if index > 0 and not continues_after(chapters, index - 1):
            current += 1
        segments.append(current)
    return segments
