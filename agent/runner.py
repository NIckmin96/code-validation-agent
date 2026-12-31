"""실행기: 생성된 검사를 하위 프로세스 pytest로 돌린다 (시간 제한, 임시 폴더).

대상은 매번 새 임시 폴더에 복사해서 쓰므로 원본 복사본(targets/)은 바뀌지 않는다.
"""
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .config import ROOT, path_of, phase_dir

# 생성된 검사와 함께 임시 폴더에 놓이는 실행 틀의 원본 위치.
HARNESS = Path(__file__).resolve().parent / "harness"


# 실행 한 번 = 한 줄. LLM 호출 기록(llm_calls.jsonl)과 시각을 맞춰 보면 어떤 검사가 언제 돌았는지 알 수 있다.
def _log_run(cfg, entry):
    log = path_of(cfg, "logs_dir") / "runs.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def install_harness(test_dir: Path):
    """검사 폴더에 실행 틀(conftest.py, agent_harness.py)을 넣는다."""
    test_dir.mkdir(parents=True, exist_ok=True)
    for name in ("conftest.py", "agent_harness.py"):
        shutil.copy(HARNESS / name, test_dir / name)


# 준비(대상, 출발 예시, 틀, 검사를 임시 폴더에 놓기) → 하위 프로세스로 pytest → results.json 읽기 → 기록.
# 하위 프로세스로 돌리는 이유: 생성된 검사가 끝나지 않거나 죽어도 에이전트는 계속 돌아야 한다.
def run_tests(cfg: dict, files: dict[str, str], label: str = "") -> dict:
    """{파일 이름: 검사 코드} → 결과.

    돌려주는 것: {"exit": 종료 코드, "timeout": bool, "tests": [...], "collection_errors": [...], "output": 끝부분}
    tests 하나: {nodeid, items, kind(example/property), outcome(passed/failed/skipped/error), detail, falsifying, ...}
    """
    with tempfile.TemporaryDirectory(prefix=f"agent_{cfg['phase']}_") as tmp:
        tmp = Path(tmp)
        target = tmp / "target"
        shutil.copytree(path_of(cfg, "target_dir"), target, ignore=shutil.ignore_patterns("__pycache__"))
        # 원본 복사본은 읽기 전용일 수 있다. 권한까지 복사되면 임시 폴더를 지우지 못하므로 쓰기 권한을 준다.
        for p in [target, *target.rglob("*")]:
            os.chmod(p, 0o755 if p.is_dir() else 0o644)
        examples = tmp / "spec_examples"
        examples.mkdir()
        gen = phase_dir(cfg) / "generated_examples"  # 에이전트가 만들어 대상이 받는 것까지 확인한 출발 예시 〔변경 C6, C26〕
        for f in (gen.glob("*.json") if gen.exists() else []):
            shutil.copy(f, examples / f.name)
        tests = tmp / "tests"
        install_harness(tests)
        for name, code in files.items():
            (tests / name).write_text(code, encoding="utf-8")
        results_path = tmp / "results.json"
        # 검사 코드에는 경로가 적혀 있지 않다. 틀(agent_harness.py)이 이 환경 변수로 대상과 예시의 위치를 안다.
        # 그래서 저장된 검사를 나중에 다른 위치의 대상에 대고 다시 돌릴 수 있다.
        env = {**os.environ, "TARGET_ROOT": str(target), "SPEC_EXAMPLES_DIR": str(examples),
               "RESULTS_PATH": str(results_path), "PYTHONDONTWRITEBYTECODE": "1",
               "HYPOTHESIS_MAX_EXAMPLES": str(cfg["run"]["hypothesis_max_examples"]),
               "VALIDATE_TIMEOUT": str(cfg["run"].get("validate_timeout_sec", 60))}
        python = str(ROOT / cfg["python"]) if not Path(cfg["python"]).is_absolute() else cfg["python"]
        # 대상 프로젝트의 pytest 설정이 섞이지 않게 rootdir을 검사 폴더로 고정하고 캐시를 끈다.
        cmd = [python, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(tests), str(tests)]
        t0 = time.time()
        timeout = False
        try:
            p = subprocess.run(cmd, cwd=tmp, env=env, capture_output=True, text=True, timeout=cfg["run"]["timeout_sec"])
            code, out = p.returncode, p.stdout + p.stderr
        except subprocess.TimeoutExpired as e:
            # 시간이 넘으면 결과 파일이 없을 수 있다. 그때까지 나온 출력만 챙기고, 고치는 일은 loop가 한다.
            timeout, code = True, -9
            out = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        # pytest의 화면 출력을 해석하지 않고 conftest가 쓴 JSON을 읽는다. 입력·기대·실제가 정해진 칸으로 온다.
        data = json.loads(results_path.read_text(encoding="utf-8")) if results_path.exists() else {"tests": [], "collection_errors": []}
    counts = {}
    for t in data["tests"]:
        counts[t["outcome"]] = counts.get(t["outcome"], 0) + 1
    _log_run(cfg, {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "label": label, "files": sorted(files),
                   "exit": code, "timeout": timeout, "seconds": round(time.time() - t0, 1), "counts": counts,
                   "collection_errors": len(data["collection_errors"])})
    # 화면 출력은 수집조차 안 된 경우의 원인 확인에만 쓰므로 끝부분만 돌려준다.
    return {"exit": code, "timeout": timeout, "output": out[-3000:], **data}
