"""docker-entrypoint.sh 동작 검증 (이슈 #17: 기본 비특권 실행, RUN_AS_ROOT로 root 선택).

시나리오(BDD):
  - 아무 설정이 없으면 기본 1000:1000 비특권으로 실행하고, 예전처럼 root로 쓰는 방법을 로그로 알린다.
  - RUN_AS_ROOT=true를 주면 root로 실행한다(경고 로그).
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

# 가짜 id는 STUB_UID를, 가짜 find는 STUB_MISMATCH(소유권이 다른 항목, 비어 있으면 전부 일치)를
# 그대로 출력한다. chown은 인자만 기록한다. setpriv는 인자를 기록한 뒤 옵션을 떼고 남은 명령을 실행한다.
_STUBS = {
    "id": 'echo "$STUB_UID"\n',
    "find": 'echo "find $*" >> "$STUB_LOG"\necho "$STUB_MISMATCH"\n',
    "chown": 'echo "chown $*" >> "$STUB_LOG"\n[ -z "${STUB_CHOWN_FAIL:-}" ] || { echo "chown: Operation not permitted" >&2; exit 1; }\n',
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


def _run(sandbox, env_extra=None, uid="0", mismatch="mismatch"):
    tmp_path, stub_dir, data_dir = sandbox
    log = tmp_path / "calls.log"
    log.write_text("")
    env = {
        "PATH": f"{stub_dir}:{os.environ['PATH']}",
        "DATA_DIR": str(data_dir),
        "STUB_UID": uid,
        "STUB_MISMATCH": mismatch,
        "STUB_LOG": str(log),
    }
    env.update(env_extra or {})
    result = subprocess.run(
        ["sh", str(ENTRYPOINT), "sh", "-c", 'echo "started:$*"', "--", "arg"],
        env=env, capture_output=True, text=True,
    )
    return result, log.read_text().splitlines()


def test_root_without_settings_drops_to_default_user_and_explains_how_to_stay_root(sandbox):
    _, _, data_dir = sandbox
    result, calls = _run(sandbox)

    assert result.returncode == 0
    assert "started:arg" in result.stdout
    assert f"chown -R 1000:1000 {data_dir}" in calls
    assert any("--reuid=1000" in c and "--regid=1000" in c for c in calls if c.startswith("setpriv"))
    assert "RUN_AS_ROOT" in result.stderr  # 업데이트 후 읽기 오류가 나는 기존 사용자가 되돌리는 방법을 알 수 있다
    assert "WARNING" not in result.stderr


@pytest.mark.parametrize("value", ["true", "1"])
def test_run_as_root_keeps_root_and_warns(sandbox, value):
    result, calls = _run(sandbox, {"RUN_AS_ROOT": value})

    assert result.returncode == 0
    assert "started:arg" in result.stdout
    assert "WARNING" in result.stderr and "root" in result.stderr
    assert calls == []


def test_run_as_root_wins_over_puid(sandbox):
    result, calls = _run(sandbox, {"RUN_AS_ROOT": "true", "PUID": "1000", "PGID": "1000"})

    assert result.returncode == 0
    assert "WARNING" in result.stderr
    assert calls == []


@pytest.mark.parametrize("value", ["TRUE", "True", "yes", "YES"])
def test_run_as_root_accepts_common_spellings(sandbox, value):
    result, calls = _run(sandbox, {"RUN_AS_ROOT": value})

    assert result.returncode == 0
    assert "WARNING" in result.stderr
    assert calls == []


def test_unrecognized_run_as_root_value_warns_and_stays_non_root(sandbox):
    result, calls = _run(sandbox, {"RUN_AS_ROOT": "banana"})

    assert result.returncode == 0
    assert "RUN_AS_ROOT" in result.stderr and "banana" in result.stderr  # 값을 잘못 쓴 사용자가 알 수 있다
    assert any(c.startswith("setpriv") for c in calls)


def test_failed_chown_stops_the_server_and_explains_the_escape_hatch(sandbox):
    # 읽기 전용 볼륨, NFS root_squash 등에서 chown이 실패하면 원인과 RUN_AS_ROOT 안내를 남기고 멈춘다.
    _, _, data_dir = sandbox
    result, calls = _run(sandbox, {"STUB_CHOWN_FAIL": "1"})

    assert result.returncode != 0
    assert "started" not in result.stdout
    assert "바꾸지 못했습니다" in result.stderr  # 실패 원인 안내(이전 로그 줄과 구분되는 문구)
    assert "Operation not permitted" in result.stderr  # chown이 낸 실제 이유도 함께 남는다
    assert result.stderr.strip().splitlines()[-1].count("RUN_AS_ROOT") == 1
    assert str(data_dir) in result.stderr
    assert not any(c.startswith("setpriv") for c in calls)


def test_failed_mkdir_also_explains_the_escape_hatch(sandbox):
    # 읽기 전용 파일시스템 등에서 데이터 폴더를 만들지 못하는 경우도 chown 실패와 같은 안내를 남긴다.
    tmp_path, _, _ = sandbox
    blocker = tmp_path / "file"
    blocker.write_text("폴더가 아니라 파일")
    result, calls = _run(sandbox, {"DATA_DIR": str(blocker / "data")})

    assert result.returncode != 0
    assert "started" not in result.stdout
    assert "만들지 못했습니다" in result.stderr
    assert not any(c.startswith(("chown", "setpriv")) for c in calls)


@pytest.mark.parametrize("env", [{"PUID": "0"}, {"PGID": "0"}])
def test_zero_alone_still_means_root_with_warning(sandbox, env):
    # 기본 uid(1000)가 생긴 뒤에도 한쪽만 0으로 지정한 경우를 root 실행으로 다룬다.
    result, calls = _run(sandbox, env)

    assert result.returncode == 0
    assert "started:arg" in result.stdout
    assert "WARNING" in result.stderr
    assert calls == []


@pytest.mark.parametrize("value", ["false", "0", "no", "FALSE", ""])
def test_other_run_as_root_values_do_not_enable_root(sandbox, value):
    result, calls = _run(sandbox, {"RUN_AS_ROOT": value})

    assert result.returncode == 0
    assert any(c.startswith("setpriv") for c in calls)


def test_puid_and_pgid_fix_data_ownership_and_drop_privileges(sandbox):
    _, _, data_dir = sandbox
    result, calls = _run(sandbox, {"PUID": "1000", "PGID": "1001"})

    assert result.returncode == 0
    assert "started:arg" in result.stdout
    assert f"chown -R 1000:1001 {data_dir}" in calls
    assert any(
        c.startswith("setpriv") and "--reuid=1000" in c and "--regid=1001" in c
        and "--clear-groups" in c
        for c in calls
    )
    assert "WARNING" not in result.stderr


def test_chown_is_skipped_when_everything_is_already_owned(sandbox):
    result, calls = _run(sandbox, {"PUID": "1000", "PGID": "1000"}, mismatch="")

    assert result.returncode == 0
    assert not any(c.startswith("chown") for c in calls)
    assert any(c.startswith("setpriv") for c in calls)


def test_chown_runs_when_only_a_nested_file_has_the_wrong_owner(sandbox):
    # 최상위 폴더는 이미 PUID:PGID여도, 안쪽 progress.db 등이 root 소유로 남아 있으면 고쳐야 한다.
    _, _, data_dir = sandbox
    result, calls = _run(
        sandbox, {"PUID": "1000", "PGID": "1000"}, mismatch=f"{data_dir}/progress.db"
    )

    assert result.returncode == 0
    assert f"chown -R 1000:1000 {data_dir}" in calls
    # 소유권 검사는 폴더 전체(재귀)를 대상으로 한다
    assert any(c.startswith("find ") and str(data_dir) in c for c in calls)


def test_data_dir_defaults_to_the_directory_of_db_path(sandbox):
    tmp_path, _, _ = sandbox
    db_dir = tmp_path / "custom"
    result, calls = _run(
        sandbox,
        {"PUID": "1000", "PGID": "1000", "DB_PATH": str(db_dir / "p.db"), "DATA_DIR": ""},
    )

    assert result.returncode == 0
    assert db_dir.is_dir()  # 앱이 만들기 전에 소유권을 맞출 수 있도록 먼저 만든다
    assert f"chown -R 1000:1000 {db_dir}" in calls


def test_refuses_to_chown_the_filesystem_root(sandbox):
    # DB_PATH=/x.db 처럼 폴더가 "/"로 풀리면 chown -R / 가 되어 치명적이므로 거부한다.
    result, calls = _run(
        sandbox, {"PUID": "1000", "PGID": "1000", "DB_PATH": "/x.db", "DATA_DIR": ""}
    )

    assert result.returncode != 0
    assert "started" not in result.stdout
    assert not any(c.startswith(("chown", "setpriv")) for c in calls)


@pytest.mark.parametrize("db_path", ["progress.db", "data/progress.db"])
def test_refuses_relative_db_path(sandbox, db_path):
    # 상대 경로면 폴더가 작업 디렉터리(/app, 앱 코드)로 풀려 엉뚱한 곳을 chown하게 된다.
    result, calls = _run(
        sandbox, {"PUID": "1000", "PGID": "1000", "DB_PATH": db_path, "DATA_DIR": ""}
    )

    assert result.returncode != 0
    assert "DB_PATH" in result.stderr
    assert "started" not in result.stdout
    assert not any(c.startswith(("chown", "setpriv")) for c in calls)


def test_pgid_alone_keeps_the_default_user_id(sandbox):
    result, calls = _run(sandbox, {"PGID": "2000"})

    assert result.returncode == 0
    assert any("--reuid=1000" in c and "--regid=2000" in c for c in calls if c.startswith("setpriv"))


def test_explicit_zero_warns_about_the_zero_not_about_missing_values(sandbox):
    result, calls = _run(sandbox, {"PUID": "1000", "PGID": "0"})

    assert result.returncode == 0
    assert "started:arg" in result.stdout
    assert "0" in result.stderr and "지정하면" not in result.stderr
    assert calls == []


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
    {"PUID": "1000", "PGID": "1 2"},
    {"PGID": "x"},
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
