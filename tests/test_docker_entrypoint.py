"""docker-entrypoint.sh 동작 검증 (이슈 #17 1단계: 선택형 비특권 실행).

시나리오(BDD):
  - PUID/PGID를 주지 않으면 기존처럼 root로 돌되, 경고 로그를 남긴다.
  - PUID/PGID를 주면 /data 소유권을 맞추고 그 사용자로 권한을 낮춰 실행한다.
  - 이미 맞는 소유권이면 chown을 다시 하지 않는다(재시작마다 큰 디렉터리를 훑지 않도록).
  - 잘못된 값은 서버를 띄우지 않고 실패한다.

실제 root 권한 없이도 돌도록 id/stat/chown/setpriv를 가짜 실행 파일로 바꿔서 호출 내역만 기록한다.
"""

import os
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
ENTRYPOINT = ROOT / "docker-entrypoint.sh"

# 가짜 id는 STUB_UID를, 가짜 stat은 STUB_OWNER("uid:gid")를 그대로 출력한다.
# chown은 인자만 기록한다. setpriv는 인자를 기록한 뒤 옵션을 떼고 남은 명령을 실행한다.
_STUBS = {
    "id": 'echo "$STUB_UID"\n',
    "stat": 'echo "$STUB_OWNER"\n',
    "chown": 'echo "chown $*" >> "$STUB_LOG"\n',
    "setpriv": (
        'echo "setpriv $*" >> "$STUB_LOG"\n'
        'while [ "${1#--}" != "$1" ]; do shift; done\n'
        'exec "$@"\n'
    ),
}


@pytest.fixture
def sandbox(tmp_path):
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    for name, body in _STUBS.items():
        path = stub_dir / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    return tmp_path, stub_dir, data_dir


def _run(sandbox, env_extra=None, uid="0", owner="0:0"):
    tmp_path, stub_dir, data_dir = sandbox
    log = tmp_path / "calls.log"
    log.write_text("")
    env = {
        "PATH": f"{stub_dir}:{os.environ['PATH']}",
        "DATA_DIR": str(data_dir),
        "STUB_UID": uid,
        "STUB_OWNER": owner,
        "STUB_LOG": str(log),
    }
    env.update(env_extra or {})
    result = subprocess.run(
        ["sh", str(ENTRYPOINT), "sh", "-c", 'echo "started:$*"', "--", "arg"],
        env=env, capture_output=True, text=True,
    )
    return result, log.read_text().splitlines()


def test_root_without_puid_runs_as_root_and_warns(sandbox):
    result, calls = _run(sandbox)

    assert result.returncode == 0
    assert "started:arg" in result.stdout
    assert "root" in result.stderr and "PUID" in result.stderr
    assert calls == []


def test_puid_and_pgid_fix_data_ownership_and_drop_privileges(sandbox):
    _, _, data_dir = sandbox
    result, calls = _run(sandbox, {"PUID": "1000", "PGID": "1001"}, owner="0:0")

    assert result.returncode == 0
    assert "started:arg" in result.stdout
    assert f"chown -R 1000:1001 {data_dir}" in calls
    assert any(
        c.startswith("setpriv") and "--reuid=1000" in c and "--regid=1001" in c
        and "--clear-groups" in c
        for c in calls
    )
    assert "WARNING" not in result.stderr


def test_chown_is_skipped_when_data_dir_already_owned(sandbox):
    result, calls = _run(sandbox, {"PUID": "1000", "PGID": "1000"}, owner="1000:1000")

    assert result.returncode == 0
    assert not any(c.startswith("chown") for c in calls)
    assert any(c.startswith("setpriv") for c in calls)


def test_pgid_defaults_to_puid(sandbox):
    result, calls = _run(sandbox, {"PUID": "1234"})

    assert result.returncode == 0
    assert any("--reuid=1234" in c and "--regid=1234" in c for c in calls)


def test_puid_zero_is_treated_as_root_with_warning(sandbox):
    result, calls = _run(sandbox, {"PUID": "0", "PGID": "0"})

    assert result.returncode == 0
    assert "started:arg" in result.stdout
    assert "root" in result.stderr
    assert calls == []


@pytest.mark.parametrize("env", [
    {"PUID": "abc"},
    {"PUID": "1000", "PGID": "x1"},
    {"PUID": "-5"},
    {"PGID": "1 2"},
])
def test_invalid_ids_abort_without_starting_server(sandbox, env):
    result, calls = _run(sandbox, env)

    assert result.returncode != 0
    assert "PUID" in result.stderr or "PGID" in result.stderr
    assert "started" not in result.stdout
    assert calls == []


def test_already_non_root_runs_command_directly_without_warning(sandbox):
    # docker run --user 1000:1000 처럼 처음부터 비특권이면 아무것도 건드리지 않는다.
    result, calls = _run(sandbox, {"PUID": "1000", "PGID": "1000"}, uid="1000")

    assert result.returncode == 0
    assert "started:arg" in result.stdout
    assert result.stderr == ""
    assert calls == []


def test_dockerfile_wires_the_entrypoint():
    dockerfile = (ROOT / "Dockerfile").read_text()

    assert "docker-entrypoint.sh" in dockerfile
    assert "ENTRYPOINT" in dockerfile
    assert "CMD" in dockerfile  # 기본 실행 명령(uvicorn)은 CMD로 유지해 compose에서 덮어쓸 수 있게 한다
