"""루프: 검사 작성 → 실행 → 실패 분류 → (검사 문제면 재작성 / 통과면 충분성 확인 → 보강) → 멈춤.

묶음(group) = 검사 파일 하나 = 스키마 하나 또는 "validate"(validate.py).
멈춤: 처리할 실패가 없고 충분성이 채워졌을 때, 또는 재작성·보강 상한, 또는 LLM 예산 소진.
"""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

from . import llm
from .plan import decided_cases
from .runner import run_tests
from .test_writer import write_tests
from .triage import classify, failure_view

# failed: 검사의 확인이 틀림. error: 준비 단계에서 멈춤. 둘 다 원인을 분류할 실패로 다룬다.
FAILED = ("failed", "error")


def schema_of(group: str) -> str:
    """묶음 이름 → 스키마 이름. 예: "review_event__p2" → "review_event", "validate" → "validate" """
    return group.split("__p", 1)[0]


# 검사로 옮기지 않는 확인 항목: 사람의 답을 기다리는 질문, 의도와 어긋나 뺀 기대.
def testable(it: dict) -> bool:
    """검사할 확인 항목: 질문이 아니고(ask), 명세 검토에서 사람 결정을 기다리는 중(검토 전)이 아님 〔변경 C8〕."""
    return not it["ask"] and it.get("review") != "검토 전" and not it.get("conflict")   # 〔변경 C20〕 명세와 어긋난 기대는 검사하지 않음


def group_items(group: str, items: list[dict], size: int | None = None) -> list[dict]:
    """묶음에 들어갈 항목. 질문으로 올린(ask) 항목과 검토 전 항목은 검사하지 않는다.
    항목이 많은 스키마는 size개씩 나눠 "<스키마>__p<번호>" 묶음이 된다."""
    name = schema_of(group)
    if name == "validate":
        mine = [i for i in items if i["target"] == "validate.py" and testable(i)]
    else:
        # 확인 항목 하나가 스키마 여러 개에 걸릴 수 있다. 그때는 걸린 묶음마다 들어가 각각 검사된다.
        mine = [i for i in items if i["target"] == "schema" and name in i["schemas"] and testable(i)]
    if "__p" in group and size:
        # "review_event__p2"는 두 번째 조각이다. 순서가 고정되어 있어 다시 돌려도 같은 묶음에 같은 항목이 들어간다.
        k = int(group.split("__p", 1)[1])
        return mine[(k - 1) * size: k * size]
    return mine


def make_groups(cfg: dict, items: list[dict]) -> list[str]:
    """스키마마다 항목 수를 보고 묶음 이름 목록을 만든다."""
    size = cfg["budget"].get("items_per_file", 20)
    out = []
    for name in list(cfg["schemas"]) + ["validate"]:
        n = len(group_items(name, items))
        # -(-n // size)는 올림 나눗셈이다. 예: 항목 41개, 상한 20개 → 3조각.
        parts = max(1, -(-n // size))
        out += [name] if parts == 1 else [f"{name}__p{k}" for k in range(1, parts + 1)]
    return out


# 검사가 모두 통과해도 확인하지 않은 부분이 있으면 근거가 되지 못한다. 무엇이 빠졌는지 글로 돌려주고,
# 그 글이 그대로 검사 작성기의 보강 요청(missing)이 된다.
# 알려진 한계: 검사가 "있는지"만 보고, 거부가 그 기대 때문인지는 보지 않는다 (README의 "알려진 한계").
def sufficiency(group: str, items: list[dict], tests: list[dict]) -> list[str]:
    """부족한 곳 목록. 조건(모두 만족해야 충분):
    1. 항목마다 예시 검사(등급 2)가 하나 이상
    2. 항목마다 Hypothesis 속성 검사(등급 3)가 하나 이상
    3. 스키마 묶음은 받아야 할 값 검사와 거부해야 할 값 검사가 둘 다 (validate 묶음은 종료 코드 0과 1이 둘 다)
    4. 검증 계획이 있는 항목은 기대가 정해진 경우(accept·reject)마다 그 경우를 표시한 검사가 하나 이상 〔변경 C8〕
       (검사의 @pytest.mark.case("<항목>#<경우>"))
    """
    missing = []
    for it in items:
        mine = [t for t in tests if it["id"] in t["items"]]
        if not any(t["kind"] == "example" for t in mine):
            missing.append(f"항목 {it['id']}: 예시 검사 없음")
        if not any(t["kind"] == "property" for t in mine):
            missing.append(f"항목 {it['id']}: Hypothesis 속성 검사 없음")
        covered = {c for t in tests for c in t.get("cases") or []}
        for c in decided_cases(it):
            if f"{it['id']}#{c['id']}" not in covered:
                missing.append(f"항목 {it['id']}: 검증 계획의 경우 {it['id']}#{c['id']} ({c['desc']}, 기대 {c['expect']}) 검사 없음")
    # checks는 expect_valid·expect_invalid·expect_exit가 불릴 때 틀이 남긴 (대상, 받음/거부) 기록이다.
    # 검사 코드의 글이 아니라 실제로 불린 기록이라서, 써 놓고 실행되지 않은 확인은 세지 않는다.
    checks = {tuple(c) for t in tests for c in t["checks"]}
    name = schema_of(group)
    need = [("validate.py", "exit0"), ("validate.py", "exit1")] if name == "validate" else [(name, "accept"), (name, "reject")]
    for c in need:
        if c not in checks:
            missing.append(f"묶음 {group}: {c[1]} 검사 없음 (expect_valid/expect_invalid 또는 expect_exit 호출이 없음)")
    return missing


def recheck_code(first: dict, failure: dict, its: list[dict], code: str, target) -> dict:
    """코드 문제 판정은 사람이 읽는 최종 결과라, 같은 실패를 한 번 더 따로 분류한다 〔변경 C8〕.
    두 판정이 같으면 그대로, 다르면 "unsure"(판정 엇갈림 → 확인 못 함). 코드 문제가 아닌 판정은 다시 분류하지 않는다.
    예: 1차 code "count 0을 받음" / 2차 test "다른 필드까지 바꿈" → unsure"""
    if first["kind"] != "code":
        return first
    # 첫 판정을 알려 주지 않고 같은 자료로 다시 묻는다. 앞의 답을 보여 주면 그대로 따라가기 쉽다.
    second = classify(failure, its, code, target)
    if second["kind"] == "code":
        return {**first, "recheck": second["reason"]}
    return {"kind": "unsure", "item": first["item"], "question": None, "options": [], "ask_reason": [],
            "reason": f"코드 문제 판정이 엇갈림: 1차 code ({first['reason']}) / 2차 {second['kind']} ({second['reason']})",
            "first": first, "second": second}


# 실패의 지문. 검사 이름, 입력·기대·실제, 줄인 반례가 모두 같으면 같은 실패다.
# 검사를 고쳐 다시 돌렸을 때 그대로 남은 실패를 다시 분류하지 않아 호출을 줄인다.
def _key(t: dict) -> str:
    d = json.dumps([t["name"], t.get("detail"), t.get("falsifying")], ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(d.encode()).hexdigest()[:16]


# 묶음 하나를 끝까지 처리한다. 한 바퀴(라운드) = 실행 한 번 + 그 결과에 대한 조치 하나.
#   실행 → 파일이 돌지 않음?  → 고쳐 쓰고 다시
#        → 실패의 원인 분류   → 검사 문제가 있으면 고쳐 쓰고 다시
#        → 빠진 검사가 있음?  → 보강하고 다시
#        → 아니면 멈춤
# 고쳐 쓰기와 보강의 횟수에 상한이 있으므로 반드시 끝난다. 끝난 이유는 stopped에 남아 보고서에 나온다.
def run_group(cfg: dict, group: str, items: list[dict], interface: dict, examples: dict, target) -> dict:
    st = {"group": group, "file": f"test_{group}.py", "code": None, "rewrites": 0, "supplements": 0,
          "rounds": [], "triage": {}, "results": None, "missing": [], "stopped": None, "item_ids": []}
    mine = group_items(group, items, cfg["budget"].get("items_per_file", 20))
    st["item_ids"] = [i["id"] for i in mine]
    if not mine:
        st["stopped"] = "항목 없음"
        return st
    name = schema_of(group)
    # 스키마 묶음에는 그 스키마의 출발 예시만 준다. validate.py는 여러 스키마의 샘플을 한꺼번에 검사하므로 모두 준다.
    ex = examples if name == "validate" else {k: v for k, v in examples.items() if k.startswith(name + "__")}
    b = cfg["budget"]
    try:
        st["code"] = write_tests(group, mine, interface, ex)
        while True:
            res = run_tests(cfg, {st["file"]: st["code"]}, label=group)
            st["results"] = res
            counts = {}
            for t in res["tests"]:
                counts[t["outcome"]] = counts.get(t["outcome"], 0) + 1
            # rounds에는 라운드마다 결과와 조치를 남긴다. 검사가 몇 번 만에 자리를 잡았는지 나중에 볼 수 있다.
            rnd = {"counts": counts, "collection_errors": len(res["collection_errors"]), "timeout": res["timeout"]}
            st["rounds"].append(rnd)

            # 1) 파일이 돌지 않음 (수집 오류·시간 초과·검사 0개) → 검사 문제
            if res["collection_errors"] or res["timeout"] or not res["tests"]:
                problem = (res["collection_errors"][0]["longrepr"] if res["collection_errors"]
                           else "시간 초과" if res["timeout"] else "검사가 하나도 수집되지 않음: " + res["output"][-1500:])
                if st["rewrites"] >= b["max_rewrites"]:
                    st["stopped"] = "파일이 돌지 않음 (재작성 상한)"
                    break
                st["rewrites"] += 1
                rnd["action"] = "rewrite (파일 오류)"
                st["code"] = write_tests(group, mine, interface, ex, previous=st["code"],
                                         problems=[{"test": "(파일 전체)", "error": problem[-3000:]}])
                continue

            # 2) 실패 분류 (같은 실패는 다시 분류하지 않음)
            failed = [t for t in res["tests"] if t["outcome"] in FAILED]
            # 한 라운드에서 분류하는 실패 수에 상한을 둔다. 검사 하나가 잘못되면 비슷한 실패가 수십 개 나오기 때문이다.
            # 상한을 넘어 분류하지 못한 실패는 item_results에서 "확인 못 함"이 된다.
            for t in failed[: b["max_triage_per_round"]]:
                k = _key(t)
                if k not in st["triage"]:
                    # 이름표가 없는 검사는 어느 항목의 것인지 모르므로 묶음의 첫 항목을 대신 보낸다.
                    its = [i for i in mine if i["id"] in t["items"]] or mine[:1]
                    st["triage"][k] = recheck_code(classify(t, its, st["code"], target), t, its, st["code"], target)
            # 검사 문제만 고친다. 코드 문제와 의도 모호는 검사를 바꿔서 없애면 안 되는 결과이므로 그대로 둔다.
            test_problems = [(t, st["triage"][_key(t)]) for t in failed
                             if _key(t) in st["triage"] and st["triage"][_key(t)]["kind"] == "test"]
            rnd["triage"] = {kind: sum(1 for t in failed if st["triage"].get(_key(t), {}).get("kind") == kind)
                             for kind in ("code", "test", "spec", "unsure")}

            # 3) 검사 문제 → 오류를 붙여 재작성
            if test_problems:
                if st["rewrites"] >= b["max_rewrites"]:
                    st["stopped"] = "검사 문제가 남음 (재작성 상한)"
                    break
                st["rewrites"] += 1
                rnd["action"] = f"rewrite (검사 문제 {len(test_problems)}개)"
                problems = [{**failure_view(t), "triage_reason": d["reason"]} for t, d in test_problems]
                st["code"] = write_tests(group, mine, interface, ex, previous=st["code"], problems=problems)
                continue

            # 4) 충분성 → 부족하면 보강
            st["missing"] = sufficiency(group, mine, res["tests"])
            if st["missing"] and st["supplements"] < b["max_supplements"]:
                st["supplements"] += 1
                rnd["action"] = f"supplement ({len(st['missing'])}곳)"
                st["code"] = write_tests(group, mine, interface, ex, previous=st["code"], missing=st["missing"])
                continue
            # 여기까지 왔으면 고칠 검사가 없다. 보강을 한 번 했는데도 빠진 것이 남았으면 그 사실을 이유로 남긴다.
            st["stopped"] = "완료" if not st["missing"] else "충분성 부족 (보강 상한)"
            break
    except llm.BudgetExceeded as e:
        st["stopped"] = f"LLM 예산 소진: {e}"
    except llm.LeakError as e:
        st["stopped"] = f"누출 차단: {e}"
    except llm.LLMOutputError as e:
        st["stopped"] = f"LLM 응답 형식 오류: {e}"
    except Exception as e:  # 한 묶음의 예상 못 한 오류가 다른 묶음을 멈추지 않게
        st["stopped"] = f"오류: {type(e).__name__}: {str(e)[:300]}"
    return st


# 이 이유로 멈춘 묶음은 결과가 아니라 사고(오류, 예산 부족)로 끝난 것이므로 저장본을 쓰지 않는다.
RERUN_IF = ("오류", "LLM 예산", "LLM 응답 형식", "누출 차단")  # 저장된 상태가 이렇게 멈췄으면 다시 돌린다


def items_sig(items: list[dict]) -> str:
    """묶음 항목의 id와 글(과 검증 계획)로 만든 서명. 사람 답이 붙어 글이 바뀌거나 계획의 기대값이 바뀌면
    서명도 바뀌어 그 묶음만 다시 돈다 〔변경 C6, C8〕."""
    d = json.dumps([[i["id"], i["text"]] + ([[c["id"], c["expect"], c.get("value")] for c in i["plan"]] if i.get("plan") else [])
                    for i in items], ensure_ascii=False, default=str)
    return hashlib.sha1(d.encode()).hexdigest()[:16]


def run_all(cfg: dict, items: list[dict], interface: dict, examples: dict, target,
            checkpoint_dir=None, fresh: bool = False, skip: dict | None = None) -> dict:
    """묶음마다 run_group. checkpoint_dir가 있으면 끝난 묶음을 <묶음>.json으로 저장하고,
    다음 실행에서 같은 항목으로 정상 종료한 묶음은 다시 돌리지 않는다 (fresh=True면 모두 다시).
    skip: {스키마: 이유} — 출발 예시가 확정되지 않은 스키마의 묶음은 돌리지 않고 이유만 남긴다 〔변경 C6〕."""
    groups = make_groups(cfg, items)
    size = cfg["budget"].get("items_per_file", 20)
    skip = skip or {}

    # 묶음 하나: 건너뛸 스키마인지 → 쓸 수 있는 저장본이 있는지 → 없으면 실제로 돌리고 저장.
    def one(g):
        mine = group_items(g, items, size)
        if schema_of(g) in skip:
            return {"group": g, "file": f"test_{g}.py", "code": None, "rewrites": 0, "supplements": 0, "rounds": [],
                    "triage": {}, "results": None, "missing": [], "stopped": skip[schema_of(g)],
                    "item_ids": [i["id"] for i in mine], "items_sig": items_sig(mine)}
        path = checkpoint_dir / f"{g}.json" if checkpoint_dir else None
        if path and path.exists() and not fresh:
            st = json.loads(path.read_text(encoding="utf-8"))
            same = st.get("item_ids") == [i["id"] for i in mine]
            if same and st.get("items_sig") not in (None, items_sig(mine)):
                same = False  # 확인 항목 글이 바뀜 (사람 답 반영 등). 예전 저장본(서명 없음)은 id만 본다
            if same and st.get("items_sig") is None and any(i.get("plan") for i in mine):
                same = False  # 서명 없는 예전 저장본은 검증 계획을 모르고 만든 검사다 〔변경 C8〕
            if same and not (st.get("stopped") or "").startswith(RERUN_IF):
                st["resumed"] = True
                return st
        st = run_group(cfg, g, items, interface, examples, target)
        st["items_sig"] = items_sig(mine)
        if path:
            path.write_text(json.dumps(st, ensure_ascii=False, default=str), encoding="utf-8")
        return st

    if checkpoint_dir:
        checkpoint_dir.mkdir(parents=True, exist_ok=True)
    # 묶음끼리는 서로의 결과를 쓰지 않으므로 동시에 돌린다. 시간의 대부분은 LLM 응답을 기다리는 데 든다.
    with ThreadPoolExecutor(max_workers=cfg.get("workers", 5)) as ex:
        states = list(ex.map(one, groups))
    return {s["group"]: s for s in states}


# 검사 단위의 결과(통과·실패)를 확인 항목 단위의 결과로 바꾼다. LLM을 부르지 않는 순수한 규칙이라
# 규칙이 바뀌면 저장된 실행 결과만으로 다시 계산할 수 있다 (run_phase_a.write_reports).
def item_results(items: list[dict], groups: dict) -> list[dict]:
    """항목별 결과: 확인됨 / 코드 문제 / 명세 모호 / 확인 못 함 + 등급·근거·반례.

    판정 순서 (앞에서 걸리면 그 결과):
    0. 명세 검토에서 사람 결정을 기다리는 항목 → 검토 전 (검사하지 않음) 〔변경 C8〕
    1. 질문으로 올린 항목 → 명세 모호
    2. 이 항목의 실패 중 코드 문제로 분류된 것이 있음 → 코드 문제 (반례 기록)
    3. 명세 모호로 분류된 실패가 있음 → 명세 모호
    4. 분류가 안 됐거나, 검사 문제로 남았거나, 코드 문제 판정이 엇갈린(unsure) 실패가 있음 → 확인 못 함
    5. 검사가 없음 → 확인 못 함
    6. 통과한 검사가 하나도 없음 (실패가 모두 다른 항목 탓으로 분류됨) → 확인 못 함
    7. 남은 실패 없이 통과 → 확인됨. 속성 검사가 통과했으면 등급 3, 예시 검사만이면 등급 2
    """
    out = []
    for it in items:
        r = {"id": it["id"], "text": it["text"], "source": it["source"], "status": None, "grade": None,
             "evidence": "", "counterexamples": [], "questions": [], "unverified": [], "groups": [],
             "review": it.get("review")}
        if it.get("review") == "검토 전":
            r.update(status="검토 전", evidence="명세 검토에서 사람 결정을 기다림 (" + ", ".join(it.get("needs") or []) + "). 검사하지 않음")
            out.append(r)
            continue
        if it.get("conflict"):                     # 〔변경 C20〕
            r.update(status="확인 못 함", evidence=("의도에 없는 값 목록을 코드에서 가져온 기대라 검사하지 않음: " if it.get("conflict_kind") == "from_code"
                                                    else "기대 동작이 의도와 어긋나 검사하지 않음: ") + it["conflict"])
            out.append(r)
            continue
        if it["ask"]:
            r.update(status="명세 모호", evidence="명세 분석 단계에서 질문으로 올림 (검사하지 않음)")
            r["questions"].append({"question": it.get("question"), "options": it.get("options"),
                                   "ask_reason": it.get("ask_reason"), "from": "spec"})
            out.append(r)
            continue
        # tests: 이 항목을 확인하는 검사 전부. decisions: 그중 실패한 것과 그 원인 분류.
        tests, decisions = [], []
        for g, st in groups.items():
            res = st.get("results") or {}
            mine = [t for t in res.get("tests", []) if it["id"] in t["items"]]
            if mine:
                r["groups"].append(g)
            for t in mine:
                tests.append(t)
                if t["outcome"] in FAILED:
                    d = st["triage"].get(_key(t))
                    if d and d.get("item") not in (None, it["id"]) and d["item"] in t["items"]:
                        continue  # 이 실패는 같은 검사가 확인하는 다른 항목 때문이라고 분류됨
                    decisions.append((t, d, st))
        # 실패를 원인별로 나눈다. 아래의 if 순서가 위 설명의 판정 순서다. 나쁜 소식(코드 문제)이 통과보다 앞선다.
        passed = [t for t in tests if t["outcome"] == "passed"]
        code = [(t, d) for t, d, _ in decisions if d and d["kind"] == "code"]
        spec = [(t, d) for t, d, _ in decisions if d and d["kind"] == "spec"]
        rest = [(t, d, st) for t, d, st in decisions if not d or d["kind"] in ("test", "unsure")]
        n_ex = sum(1 for t in passed if t["kind"] == "example")
        n_pr = sum(1 for t in passed if t["kind"] == "property")
        base = f"통과: 예시 {n_ex}개, 속성 {n_pr}개 / 실패 {len(decisions)}개"
        # 통과한 검사가 아무리 많아도 코드 문제로 분류된 실패가 하나 있으면 코드 문제다.
        if code:
            r.update(status="코드 문제", evidence=base + ". " + code[0][1]["reason"])
            for t, d in code:
                det = t.get("detail") or {}
                r["counterexamples"].append({"test": t["name"], "input": t.get("falsifying") or det.get("input"),
                                             "expected": det.get("expected"), "actual": det.get("actual"),
                                             "reason": d["reason"]})
        elif spec:
            r.update(status="명세 모호", evidence=base + ". " + spec[0][1]["reason"])
            for t, d in spec:
                r["questions"].append({"question": d.get("question") or d["reason"], "options": d.get("options"),
                                       "ask_reason": d.get("ask_reason"), "from": f"triage:{t['name']}",
                                       "reason": d["reason"]})
        elif rest:
            why = []
            for t, d, st in rest:
                why.append(f"{t['name']}: " + (d["reason"] if d and d["kind"] == "unsure" else
                                               f"검사 문제로 분류됐으나 고치지 못함 ({st['stopped']}) — {d['reason']}" if d
                                               else f"분류하지 못함 ({st['stopped']})"))
            r.update(status="확인 못 함", evidence=base, unverified=why)
        elif not tests:
            stopped = {g: st["stopped"] for g, st in groups.items() if it["id"] in st.get("item_ids", [])}
            r.update(status="확인 못 함", evidence="이 항목을 확인하는 검사가 없음",
                     unverified=[f"검사 없음 (묶음 상태: {stopped})"])
        # 실패가 모두 "다른 항목 때문"으로 분류된 경우. 이 항목이 맞다는 근거도 없으므로 확인됨으로 올리지 않는다.
        elif not passed:
            r.update(status="확인 못 함", evidence=base,
                     unverified=["통과한 검사가 없음: 이 항목의 검사가 모두 다른 항목 때문에 실패했다고 분류됨"])
        else:
            r.update(status="확인됨", grade=3 if n_pr else 2, evidence=base)
            if not n_pr:
                r["unverified"].append("속성 검사 없음: 예시에 없는 입력은 확인하지 않음")
        # 아래는 검증 계획(plan)이 있는 항목에만 해당한다. 지금 흐름에서는 plan을 만들지 않으므로 보통 건너뛴다.
        plan = it.get("plan") or []
        if plan and r["status"] in ("확인됨", "코드 문제", "확인 못 함"):
            covered = {c for t in tests for c in t.get("cases") or []}
            dec = decided_cases(it)
            done = [c for c in dec if f"{it['id']}#{c['id']}" in covered]
            r["evidence"] += f". 검증 계획의 경우 {len(done)}/{len(dec)}개 검사"
            for c in dec:
                if c not in done:
                    r["unverified"].append(f"계획의 경우 {c['id']} ({c['desc']}) 검사 없음")
            for c in plan:
                if c["expect"] == "decide":
                    r["unverified"].append(f"계획의 경우 {c['id']} ({c['desc']}): 기대값을 사람이 정하기 전이라 검사하지 않음")
        out.append(r)
    return out
