"""예시 만들기·확인 (role: example) 〔변경 C6〕.

검수 단위(스키마 하나)마다 검사의 출발점이 될 "받아야 할 값" 예시를 LLM이 의도만 보고 만든다 〔변경 C26: 모든 단위.
대상의 샘플 데이터(spec_examples/)는 쓰지 않는다〕.
만든 예시는 AI 코드(대상 복사본)에 넣어 보고, 받으면 출발점으로 확정한다. 거부되면 원인 값을 좁힌다.

    거부 원인 값의 근거가 "추측"(의도에 없음) → 그 값만 피해서 다시 만든다 (질문 없음, 상한 max_regen)
    거부 원인 값이 의도에 근거함                → 사람에게 묻는 질문으로 올린다
                                                (다른 모델로 독립 생성해 비교하는 단계는 second_model이 정해지면 켠다. 지금은 null)

예시 작성기에는 대상 본문도, AI 코드가 낸 오류 글도 보내지 않는다. 오류 글을 보내면 AI 코드에 맞춘 예시가 나오기 때문이다.
다시 만들 때 보내는 것은 "이 위치의 값 때문에 거부됨(의도에 근거 없는 값이니 다른 값으로)"뿐이다.

예: swatch 예시가 {"color": {...}, "count": 3, "memo": ""} 이고 memo가 "추측"인데 거부됨 → memo를 피해서 다시 만듦
    count가 docs/spec.md:3("count는 1 이상인 정수")에 근거하는데 거부됨 → 질문
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .config import ROOT, path_of
from .llm import call_llm
from .interface import code_names
from .spec import schema_descriptions

# 예시 작성기가 값의 근거를 대지 못할 때 쓰는 표시. 거부의 원인이 이 값이면 사람에게 묻지 않고 다시 만든다.
GUESS = "추측"
HARNESS_DIR = ROOT / "agent" / "harness"

# 하위 프로세스에서 대상 복사본의 스키마로 값 하나를 검사 → 오류 글 목록(JSON)
_CHECK = ("import json, sys; sys.path.insert(0, sys.argv[1]); import agent_harness as h; "
          "print(json.dumps(h.schema_errors(sys.argv[2], json.loads(sys.stdin.read())), ensure_ascii=False))")


def units_without_example(cfg: dict, examples: dict) -> list[str]:
    """출발 예시가 없는 스키마 이름 목록. 〔변경 C26〕 대상의 샘플은 쓰지 않으므로 보통 모든 스키마."""
    return [s for s in cfg["schemas"] if not any(k.startswith(s + "__") for k in examples)]


def unit_documents(cfg: dict, target: Path, unit: str, rel: str) -> dict:
    """〔변경 C20, C26〕 그 스키마 파일이 연결된 소분류들의 의도. 예: trace → {"I5": "I5: 실행 기록은 …"}"""
    from .design import load_design
    from .spec import design_units
    docs = {}
    if not (load_design(cfg) or {}).get("confirmed"):
        return docs
    for g in design_units(cfg, target):
        for s in g["subs"]:
            if rel in s["files"]:
                for k in s["secs"]:
                    docs[k] = g["docs"][k]["text"]
    return docs


# 예시 작성기를 한 번 부른다. 출력의 basis는 "이 위치의 값은 어느 의도에서 왔는가"의 목록이다.
# 거부되었을 때 누구에게 책임이 있는지(추측한 값인지, 의도에 따른 값인지)를 가리는 데 쓴다.
def make_example(cfg: dict, unit: str, items: list[dict], avoid: list[dict] | None = None,
                 answer: dict | None = None) -> dict:
    """의도 → {"value": 예시 값, "basis": [{"path": "/count", "source": "I3" 또는 "추측"}]}.

    avoid: 앞에서 거부된 추측 값의 위치 [{"path": "/memo", "value": ""}] (오류 글은 넣지 않음)
    answer: 사람이 준 답 {"path": "/count", "value": 3} → 그 값을 그대로 쓰게 함
    """
    target = path_of(cfg, "target_dir")
    rel = f"schemas/{unit}.schema.json"
    payload = {
        "unit": unit,
        "items": [{k: i[k] for k in ("id", "text", "source", "kind")} for i in items],
        "intents": unit_documents(cfg, target, unit, rel),
        "descriptions": schema_descriptions(target / rel, rel),
        "code_names": code_names(target, [rel]),
        # 대상이 낸 오류 글은 보내지 않는다. 오류 글을 따라 고치면 대상의 현재 동작에 맞춘 예시가 된다.
        "avoid": avoid or [],
        "human_answers": [answer] if answer else [],
    }
    out = call_llm("example", payload)
    if not isinstance(out, dict) or "value" not in out:
        raise ValueError(f"예시 작성기 응답에 value가 없음: {str(out)[:200]}")
    basis = [b for b in out.get("basis") or [] if isinstance(b, dict) and "path" in b]
    for b in basis:
        b["source"] = b.get("source") or GUESS
    return {"value": out["value"], "basis": basis}


# 스키마 검사는 하위 프로세스에서 한다. 틀(agent_harness)이 대상의 위치를 불러올 때 한 번 정하기 때문에
# 같은 프로세스에서는 임시 폴더를 바꿔 가며 쓸 수 없다.
def try_example(cfg: dict, unit: str, value) -> list[str]:
    """예시를 대상 복사본(임시 폴더)의 스키마로 검사 → 오류 글 목록 (비면 받음). 원본 대상은 건드리지 않는다."""
    with tempfile.TemporaryDirectory(prefix="example_") as tmp:
        root = Path(tmp) / "target"
        shutil.copytree(path_of(cfg, "target_dir"), root, ignore=shutil.ignore_patterns("__pycache__"))
        python = cfg["python"] if Path(cfg["python"]).is_absolute() else str(ROOT / cfg["python"])
        p = subprocess.run([python, "-c", _CHECK, str(HARNESS_DIR), unit], input=json.dumps(value, ensure_ascii=False),
                           capture_output=True, text=True, timeout=cfg["run"].get("validate_timeout_sec", 60),
                           env={**os.environ, "TARGET_ROOT": str(root), "PYTHONDONTWRITEBYTECODE": "1"})
        if p.returncode != 0:
            raise RuntimeError(f"예시 검사 실행 실패: {p.stderr[-800:]}")
        return json.loads(p.stdout.strip().splitlines()[-1])


def error_paths(errors: list[str]) -> list[str]:
    """오류 글 → 원인 위치(JSON 포인터). 루트 오류는 글에서 필드 이름을 찾는다.

    예: "count: 0 is less than the minimum of 1"          → "/count"
        "(루트): Additional properties are not allowed ('memo' was unexpected)" → "/memo"
        "(루트): 'count' is a required property"            → "/count"
    """
    out = []
    # jsonschema의 오류 글은 "위치: 설명" 꼴이다. 맨 위 객체의 오류는 위치가 비어 있어 설명에서 칸 이름을 뽑는다.
    for e in errors:
        where, _, msg = e.partition(": ")
        if where != "(루트)":
            out.append("/" + where)
            continue
        names = re.findall(r"'([^']+)' was unexpected", msg) or re.findall(r"'([^']+)' is a required property", msg)
        out += ["/" + n for n in names] or ["/"]
    return out


def blame(errors: list[str], basis: list[dict]) -> dict:
    """거부 원인 위치마다 그 값의 근거를 찾는다. 근거 목록에서 위치가 가장 길게 겹치는 것을 쓴다.

    돌려주는 것: {"path": 원인 위치, "source": 근거 또는 "추측"}
    원인이 의도에 근거한 값이 하나라도 있으면 그것을 돌려준다 (사람에게 물어야 할 쪽이 우선).
    근거 목록에 없는 위치(LLM이 빼먹은 필드 등)는 추측으로 본다.
    """
    found = []
    for path in error_paths(errors):
        # 예: 원인이 "/ai_lines/0/line"이고 근거 목록에 "/ai_lines"만 있으면 그 근거를 쓴다.
        cands = [b for b in basis if path == b["path"] or path.startswith(b["path"].rstrip("/") + "/")]
        b = max(cands, key=lambda b: len(b["path"]), default=None)
        found.append({"path": path, "source": b["source"] if b else GUESS})
    # 원인이 여럿이면 의도에 근거한 값을 먼저 본다. 대상이 의도를 어겼을 가능성이 있어 사람이 봐야 하는 쪽이기 때문이다.
    sourced = [f for f in found if f["source"] != GUESS]
    return (sourced or found or [{"path": "/", "source": GUESS}])[0]


# JSON 위치로 값을 찾는다. 예: ({"a": [{"b": 3}]}, "/a/0/b") → 3. 없는 위치면 None.
def _value_at(value, path: str):
    cur = value
    for part in [p for p in path.split("/") if p]:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def settle_example(cfg: dict, unit: str, items: list[dict], answer: dict | None = None) -> dict:
    """예시를 만들고 확인해서 셋 중 하나로 끝낸다.

    돌려주는 것: {"unit", "status": "확정" | "질문" | "확인 못 함", "value", "basis", "attempts", "question"}
    - 확정: AI 코드가 받음 → 출발점으로 쓴다
    - 질문: 의도에 근거한 값을 AI 코드가 거부함 → 사람에게 묻는다 (그 단위의 검사는 답을 받을 때까지 돌리지 않음)
    - 확인 못 함: 추측 값을 피해 다시 만들기를 상한까지 했는데도 거부됨
    answer: 이 단위의 예시 질문에 사람이 준 답. "spec_right"면 의도대로가 맞다고 확인된 것 → 코드 문제 후보로 끝냄
    """
    ex_cfg = cfg.get("examples", {})
    max_regen = ex_cfg.get("max_regen", 3)
    rec = {"unit": unit, "status": None, "value": None, "basis": [], "attempts": [], "question": None}
    if answer and answer.get("kind") == "spec_right":
        rec.update(status="코드 문제 후보", question=None,
                   value=answer.get("example"), basis=answer.get("basis", []),
                   note=f"사람이 확인: 의도대로 만든 예시({answer.get('path')})가 맞다. AI 코드가 이 예시를 거부함")
        return rec
    # avoid에는 거부의 원인이 된 추측 값이 쌓인다. 시도마다 늘어나며 다음 요청에 함께 보낸다.
    avoid = []
    # 처음 한 번 + 다시 만들기 max_regen번.
    for attempt in range(max_regen + 1):
        ex = make_example(cfg, unit, items, avoid, answer if answer and answer.get("kind") == "value" else None)
        errors = try_example(cfg, unit, ex["value"])
        step = {"value": ex["value"], "basis": ex["basis"], "errors": errors}
        rec["attempts"].append(step)
        rec.update(value=ex["value"], basis=ex["basis"])
        if not errors:
            rec["status"] = "확정"
            return rec
        b = blame(errors, ex["basis"])
        step["blamed"] = b
        # 의도에 근거한 값이 거부됨: 대상이 의도를 어겼거나 의도를 잘못 읽은 것이다. 어느 쪽인지 LLM이 정하지 않고 묻는다.
        if b["source"] != GUESS:
            if ex_cfg.get("second_model"):
                pass  # 다른 모델로 독립 생성해 비교하는 단계 자리. 모델이 정해지면 구현한다 (지금은 바로 질문)
            shown = json.dumps(_value_at(ex["value"], b["path"]), ensure_ascii=False)
            rec["status"] = "질문"
            rec["question"] = {
                "source": b["source"], "path": b["path"],
                "question": (f"{unit}의 출발 예시에서 {b['path']} = {shown} 는 의도({b['source']})에 따라 만든 값인데 "
                             f"AI 코드가 거부했습니다. 의도가 뜻하는 값이 이게 맞나요?"),
                "options": ["맞다 (의도대로이고, AI 코드가 틀렸다)", "아니다 (의도가 뜻하는 값을 알려 주겠다)"],
                "ask_reason": [1], "ai_errors": errors[:3]}
            return rec
        avoid.append({"path": b["path"], "value": _value_at(ex["value"], b["path"]),
                      "why": "AI 코드가 이 위치의 값 때문에 거부함. 의도에 근거가 없는 값이니 다른 값을 고르거나 빼라"})
    rec["status"] = "확인 못 함"
    return rec


def settle_all(cfg: dict, items: list[dict], examples: dict, answers: dict | None = None) -> dict:
    """출발 예시가 없는 단위마다 settle_example → {단위: 기록}. answers는 questions.py의 저장된 답 (단위별 예시 답)."""
    from .questions import answer_is_current
    out = {}
    target = path_of(cfg, "target_dir")
    for unit in units_without_example(cfg, examples):
        mine = [i for i in items if i["target"] == "schema" and unit in i["schemas"] and not i["ask"]]
        ans = (answers or {}).get(f"example:{unit}")
        if ans and not answer_is_current(ans, target, ans.get("source", "")):
            ans = None  # 답할 때와 의도이 달라졌으면 다시 묻는다
        out[unit] = settle_example(cfg, unit, mine, ans)
    return out


def save_generated(records: dict, out_dir: Path) -> dict:
    """확정된 예시를 <단위>__generated.json으로 저장 → {파일 이름: 값} (검사 작성기에 출발 예시로 넘김)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    # 이전 실행의 예시가 남으면 지금은 확정되지 않은 스키마의 검사에 쓰일 수 있으므로 먼저 지운다.
    for old in out_dir.glob("*__generated.json"):
        old.unlink()
    saved = {}
    for unit, rec in records.items():
        if rec["status"] == "확정":
            name = f"{unit}__generated.json"
            (out_dir / name).write_text(json.dumps(rec["value"], ensure_ascii=False, indent=1), encoding="utf-8")
            saved[name] = rec["value"]
    return saved
