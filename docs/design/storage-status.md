# 설계: 네트워크 드라이브 연결 상태 표시 (US-001)

## 확인한 사실
사용자 컨테이너의 `/proc/self/mountinfo`(2026-12-30): `/library/원드라이브`는 `fuse.rclone`, `/library/카카오`와
`/library/네이버`는 `9p`(Windows D: 드라이브).

## 구성 요소

| 구성 요소 | 책임 |
|---|---|
| `app/network_mounts.py` | mountinfo에서 `LIBRARY_ROOT` 바로 아래 네트워크 마운트(`fuse.rclone`, `fuse.sshfs`, `cifs`, `smb3`, `nfs`, `nfs4`) 이름을 찾는다. 이름의 `\040` 같은 표기를 푼다. 한 번 찾은 이름은 실행 중 유지한다 |
| `scan.is_slow_platform` | 기존 `SLOW_PLATFORMS` 또는 자동 인식. 스레드풀 분리, 스캔 대기 시간, 스캔 범위가 모두 이 함수 하나를 따른다 |
| `app/storage_probe.py` | 별도 프로세스로 실행. 폴더에서 zip/cbz 하나를 무작위로 골라 무작위 위치 4KB를 읽고 `ok`/`empty`/`error`를 알린다. 읽기 전용 |
| `app/storage_status.py` | 드라이브마다 독립 작업으로 확인을 시작하고, 시간 초과면 프로세스를 강제 종료한다. 상태와 바뀐 시각을 메모리에 두고, 바뀔 때만 로그를 남긴다 |
| `GET /api/storage-status` | 관리자 전용. `[{platform, status, since}]`. 원격 경로는 내보내지 않는다 |
| `static/index.html`, `style.css` | 30초마다(화면이 보일 때) 상태를 받아 칩 점, `aria-label`, 안내 띠를 그린다. 네트워크 드라이브 칩은 태그가 하나여도 그린다 |

## 상태와 시간

| 상태 | 조건 | 화면 |
|---|---|---|
| `unknown` | 첫 확인 전 | 회색 점 |
| `ok` | 읽기 성공 | 초록 점 |
| `error` | 읽기 오류 또는 60초 시간 초과 | 빨간 점, "Docker Desktop을 다시 시작해 주세요." |
| `empty` | zip/cbz가 하나도 없음 | 빨간 점, 볼륨 재생성 안내 |

확인 주기: 정상 60초, 끊김 30초. 감지는 최대 60+60초(Q1 150초 이내), 복구는 30초 주기로 새 확인을 시작해
90초 이내. 종료되지 않은 확인 프로세스는 드라이브당 3개까지.

## 결정과 버린 대안
- 프로세스로 확인: 스레드는 멈춘 읽기를 취소할 수 없다. 대신 확인마다 파이썬 프로세스를 띄우는 비용이 있다.
- 자동 인식은 마운트 종류로: 설정이 필요 없다(사용자 선택). PC 드라이브 문자로 마운트한 클라우드는 `9p`로 보여
  인식하지 못하며 `SLOW_PLATFORMS`로 더한다.

## 동작이 바뀌는 점
자동 인식된 드라이브는 `SLOW_PLATFORMS`에 적은 것처럼 로컬 뒤에 별도로 스캔하고, 외부 연동의 `fast` 범위에서 빠진다
(`slow`/`all`에는 포함).

## 한계
- rclone VFS 캐시(`vfs-cache-mode=full`)가 읽기를 대신 답하면 끊김을 늦게 알 수 있다. 무작위 파일·위치로 줄일 뿐 없애지는 못한다.
- 확인 때마다 클라우드에서 조금씩 내려받는다. 실제 사용량은 측정하지 못했다.

## 배포와 롤백
이미지 업데이트만으로 적용된다. 설정·DB 변경이 없어 이전 이미지로 되돌리면 끝난다.

## 대응표

| 인수 기준 | 구성 요소 / 테스트 방법 |
|---|---|
| F1~F4, F7, Q3 | `index.html` / e2e |
| F5, F9, F11, Q1, Q2 | `storage_status` / FIFO로 멈춘 읽기 재현 |
| F6, F10 | `network_mounts` / 가짜 mountinfo |
| F8, C1 | `storage_probe` / 임시 폴더 |
| F12 | `scan.is_slow_platform` |
| C2 | API 관리자 전용 검사 |
