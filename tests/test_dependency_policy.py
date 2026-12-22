"""
의존성 관리 정책 테스트: 신뢰할 수 없는 이미지를 처리하는 라이브러리(Pillow, opencv 등)의 보안 패치를 놓치지 않도록
(1) 모든 요구 패키지는 버전을 고정(재현 가능한 빌드)하고, (2) Dependabot이 pip/docker/github-actions를 주기적으로 확인한다.
"""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def _requirement_lines(name: str) -> list[str]:
    lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
    cleaned = [re.sub(r"\s+#.*$", "", line).strip() for line in lines]
    return [line for line in cleaned if line and not line.startswith(("#", "-r"))]


def test_every_requirement_is_pinned_to_an_exact_version():
    """GIVEN 실행/개발 요구 패키지 목록"""
    lines = _requirement_lines("requirements.txt") + _requirement_lines("requirements-dev.txt")

    """THEN 모두 `이름==버전` 형태로 고정되어 있다(범위 지정이나 버전 생략이 없다)"""
    assert lines
    assert all(re.fullmatch(r"[A-Za-z0-9_.\-]+(\[[A-Za-z0-9_,\-]+\])?==[0-9][A-Za-z0-9.\-]*", line) for line in lines), lines


def test_dependabot_watches_python_docker_and_actions():
    """GIVEN 저장소의 Dependabot 설정"""
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))

    """THEN 버전 2이고, pip(요구 패키지), docker(베이스 이미지), github-actions를 모두 주기적으로 확인한다"""
    assert config["version"] == 2
    updates = {u["package-ecosystem"]: u for u in config["updates"]}
    assert {"pip", "docker", "github-actions"} <= set(updates)
    assert all(u["directory"] == "/" and u["schedule"]["interval"] for u in updates.values())


def test_ci_tests_with_the_same_python_as_the_deployed_image():
    """GIVEN 배포 이미지의 베이스(Dockerfile FROM python:X.Y)와 CI 테스트 워크플로"""
    image_match = re.search(r"^FROM python:(\d+\.\d+)", (ROOT / "Dockerfile").read_text(encoding="utf-8"), re.MULTILINE)
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8"))
    setup_steps = [step for step in workflow["jobs"]["test"]["steps"] if str(step.get("uses", "")).startswith("actions/setup-python")]

    """THEN CI는 이미지와 같은 파이썬 버전으로 테스트한다(다르면 이미지에서만 깨지는 의존성을 놓친다)"""
    assert image_match, "Dockerfile에서 python 베이스 이미지 버전을 찾지 못했습니다"
    assert [str(step["with"]["python-version"]) for step in setup_steps] == [image_match.group(1)], (
        "test.yml의 python-version을 Dockerfile의 베이스 이미지 버전과 맞추세요"
    )
