"""생성된 검사가 쓰는 공용 도구. 대상에 대한 정답은 들어 있지 않다 (검사 방법과 실패 기록만).

환경 변수
- TARGET_ROOT: 대상 폴더 (runner가 임시 폴더에 복사한 곳). 없으면 이 저장소의 targets/rev_review
- SPEC_EXAMPLES_DIR: 명세 예시 폴더. 없으면 이 저장소의 spec_examples
"""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

# 이 파일은 임시 폴더나 reports/<Phase>/tests/로 복사되어 쓰인다. 위쪽 폴더를 거슬러 config.yaml이 있는 곳을
# 저장소로 본다. 임시 폴더에서는 찾지 못하지만 그때는 환경 변수가 위치를 알려 준다.
_HERE = Path(__file__).resolve().parent
_REPO = next((p for p in _HERE.parents if (p / "config.yaml").exists()), _HERE)
TARGET_ROOT = Path(os.environ.get("TARGET_ROOT") or _REPO / "targets" / "rev_review")
SPEC_EXAMPLES_DIR = Path(os.environ.get("SPEC_EXAMPLES_DIR") or _REPO / "spec_examples")
VALIDATE_TIMEOUT = float(os.environ.get("VALIDATE_TIMEOUT", "60"))

# 지금 돌고 있는 검사 하나의 기록. conftest가 검사마다 비우고 결과에 붙인다.
current = {"checks": set(), "detail": None}

# 스키마마다 검사기를 한 번만 만들어 다시 쓴다. 속성 검사 하나가 수백 번 부르기 때문이다.
_validators = None


# 스키마 전부를 등록부(registry)에 넣어 스키마끼리의 참조($ref)가 풀리게 한다. 인터넷에서 내려받지 않는다.
def _load():
    global _validators
    if _validators is None:
        registry = Registry()
        schemas = {}
        for p in sorted((TARGET_ROOT / "schemas").glob("*.schema.json")):
            s = json.loads(p.read_text(encoding="utf-8"))
            schemas[p.name[: -len(".schema.json")]] = s
            registry = registry.with_resource(s["$id"], Resource.from_contents(s, default_specification=DRAFT202012))
        _validators = {n: Draft202012Validator(s, registry=registry, format_checker=FormatChecker())
                       for n, s in schemas.items()}
    return _validators


# 대상에 있는 스키마 이름 목록.
def schema_names() -> list[str]:
    return sorted(_load())


def schema_errors(name: str, instance) -> list[str]:
    """instance를 스키마 name으로 검사 → 오류 글 목록 (비면 통과)."""
    v = _load()[name]
    return [f"{'/'.join(map(str, e.absolute_path)) or '(루트)'}: {e.message}" for e in v.iter_errors(instance)]


# 기록용으로 긴 값을 자른다. 잘린 글자 수를 뒤에 적어 일부만 보인다는 것을 알 수 있게 한다.
def _short(x, n=1500):
    s = json.dumps(x, ensure_ascii=False, default=repr) if not isinstance(x, str) else x
    return s if len(s) <= n else s[:n] + f"…(+{len(s) - n}자)"


# 모든 expect_* 함수가 실패할 때 지나는 곳. 입력·기대·실제를 정해진 칸에 남긴 뒤 검사를 실패시킨다.
def _fail(detail: dict, msg: str):
    current["detail"] = detail  # Hypothesis는 마지막에 가장 작게 줄인 예로 다시 돌리므로 마지막 기록이 축소된 반례
    raise AssertionError(msg)


# 확인을 시작하기 전에 checks에 먼저 남긴다. 실패해도 "받을 값 검사가 있었다"는 사실은 남아야 한다.
def expect_valid(name: str, instance):
    """스키마 name이 instance를 받아야 한다."""
    current["checks"].add((name, "accept"))
    errs = schema_errors(name, instance)
    if errs:
        _fail({"schema": name, "input": _short(instance), "expected": "받음(valid)",
               "actual": "거부(invalid): " + " | ".join(errs[:3])},
              f"{name}가 받아야 할 값을 거부함: {errs[:3]}\n입력: {_short(instance, 600)}")


# 알려진 한계: "거부됨"만 보고 거부된 이유는 보지 않는다. 기대와 무관한 칸이 틀려서 거부되어도 통과한다.
# 실행 검사와 코드 비교의 결론이 갈린 31건을 다시 확인했을 때 이런 가짜 통과가 15건 있었다. 막으려면 기대가 말하는 칸만 올바른 값으로 바꾼
# 짝 입력이 받아들여지는지 함께 확인해야 한다 (아직 구현하지 않음).
def expect_invalid(name: str, instance):
    """스키마 name이 instance를 거부해야 한다."""
    current["checks"].add((name, "reject"))
    errs = schema_errors(name, instance)
    if not errs:
        _fail({"schema": name, "input": _short(instance), "expected": "거부(invalid)", "actual": "받음(valid)"},
              f"{name}가 거부해야 할 값을 받음\n입력: {_short(instance, 600)}")


# 깊은 복사를 돌려주므로 검사가 값을 바꿔도 다음 검사에 영향을 주지 않는다.
def load_example(filename: str):
    """spec_examples/의 예시 하나 (깊은 복사). 예: load_example("diff_note__human4.json")"""
    return copy.deepcopy(json.loads((SPEC_EXAMPLES_DIR / filename).read_text(encoding="utf-8")))


# 출발 예시 파일 이름 목록. 스키마 이름을 주면 그 스키마의 것만.
def example_names(schema: str | None = None) -> list[str]:
    return sorted(p.name for p in SPEC_EXAMPLES_DIR.glob("*.json")
                  if schema is None or p.name.startswith(schema + "__"))


def run_validate(samples: dict) -> tuple[int, str]:
    """대상을 새 임시 폴더에 복사하고 samples/를 samples 내용으로 채운 뒤 `python validate.py`를 돌린다.

    samples: {파일 이름: 내용}. 내용이 str이면 그 글 그대로 쓰고(깨진 JSON 시험용), 아니면 JSON으로 쓴다.
    돌려주는 것: (종료 코드, 표준 출력 + 표준 오류). 시간 초과면 (-9, "TIMEOUT").
    """
    with tempfile.TemporaryDirectory(prefix="validate_") as tmp:
        root = Path(tmp) / "target"
        # 대상의 samples/는 복사하지 않고 비운다. 검사가 넣은 샘플만으로 종료 코드가 정해져야 하기 때문이다.
        shutil.copytree(TARGET_ROOT, root, ignore=shutil.ignore_patterns("samples", "__pycache__"))
        os.chmod(root, 0o755)
        (root / "samples").mkdir()
        for fname, content in samples.items():
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            (root / "samples" / fname).write_text(text, encoding="utf-8")
        try:
            # 종료 코드와 출력을 함께 봐야 하므로 함수를 불러오지 않고 사용자가 실행하는 방식 그대로 돌린다.
            p = subprocess.run([sys.executable, "validate.py"], cwd=root, capture_output=True, text=True,
                               timeout=VALIDATE_TIMEOUT, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
            return p.returncode, p.stdout + p.stderr
        except subprocess.TimeoutExpired:
            return -9, "TIMEOUT"


def expect_exit(samples: dict, code: int) -> str:
    """run_validate의 종료 코드가 code여야 한다. 통과하면 출력 글을 돌려준다."""
    current["checks"].add(("validate.py", f"exit{code}"))
    got, out = run_validate(samples)
    if got != code:
        _fail({"schema": "validate.py", "input": _short({k: (v if isinstance(v, str) else "<json>") for k, v in samples.items()}),
               "expected": f"종료 코드 {code}", "actual": f"종료 코드 {got}; 출력: {out[-800:]}"},
              f"validate.py 종료 코드 {got} (기대 {code})\n출력: {out[-800:]}")
    return out
