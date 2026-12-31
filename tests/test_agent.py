"""에이전트 자체의 단위 테스트. 대상(rev_review)과 무관한 fixtures/mini_target만 쓴다.

fixtures/mini_target의 swatch 스키마는 일부러 틀렸다: 명세는 "count는 1 이상"인데 스키마는 0을 받는다.
"""
import json
from pathlib import Path

import pytest

from agent import llm
from agent.interface import public_interface
from agent.leakcheck import check_log, find_leaks, forbidden_chunks
from agent.loop import item_results, run_group, sufficiency
from agent.report import write_questions_md, write_validation_md
from agent.runner import run_tests
from agent.spec import (TIDY_REASON, docstring_lines, extract_items, finalize_items, find_problems, number_lines,
                        schema_descriptions, tidy_item)
from conftest import FIX, py

TARGET = FIX / "mini_target"

ITEMS = [
    {"id": "S-color-shade", "text": "shade는 light, dark 두 값만 받는다", "source": "docs/spec.md:2",
     "kind": "accept/reject", "target": "schema", "schemas": ["color"], "ask": False, "ask_reason": [],
     "question": None, "options": []},
    {"id": "S-swatch-count", "text": "count는 1 이상인 정수만 받는다 (0은 거부)", "source": "docs/spec.md:3",
     "kind": "accept/reject", "target": "schema", "schemas": ["swatch"], "ask": False, "ask_reason": [],
     "question": None, "options": []},
    {"id": "C-namelen", "text": "색 이름의 최대 길이", "source": "docs/spec.md:4", "kind": "reject",
     "target": "schema", "schemas": ["color"], "ask": True, "ask_reason": [3],
     "question": "색 이름의 최대 길이는?", "options": ["제한 없음", "40자"]},
]

GOOD_COLOR = '''
import pytest
from hypothesis import given, strategies as st
from agent_harness import expect_valid, expect_invalid, load_example

@pytest.mark.item("S-color-shade")
def test_shade_light():
    x = load_example("color__red.json"); x["shade"] = "light"; expect_valid("color", x)

@pytest.mark.item("S-color-shade")
@given(st.text().filter(lambda s: s not in ("light", "dark")))
def test_shade_other(s):
    x = load_example("color__red.json"); x["shade"] = s; expect_invalid("color", x)
'''

BROKEN_COLOR = GOOD_COLOR.replace('x["shade"] = "light"; expect_valid', 'x["shade"] = "light"; expect_vaild')

SWATCH = '''
import pytest
from hypothesis import given, strategies as st
from agent_harness import expect_valid, expect_invalid, load_example

@pytest.mark.item("S-swatch-count")
def test_count_one():
    x = load_example("swatch__three.json"); x["count"] = 1; expect_valid("swatch", x)

@pytest.mark.item("S-swatch-count")
@given(st.integers(max_value=0))
def test_count_below_one(n):
    x = load_example("swatch__three.json"); x["count"] = n; expect_invalid("swatch", x)
'''


# ---------- 명세 분석기의 입력 만들기 ----------

def test_number_lines_keeps_real_line_numbers():
    text = number_lines(TARGET / "docs/spec.md", 2, 3)
    assert text.splitlines()[0].startswith("2: - color")
    assert text.splitlines()[1].startswith("3: - swatch")


def test_schema_descriptions_maps_lines_and_paths():
    d = schema_descriptions(TARGET / "schemas/color.schema.json", "schemas/color.schema.json")
    assert [x["path"] for x in d] == ["/", "/properties/name", "/properties/shade"]
    assert d[2]["at"] == "schemas/color.schema.json:14"
    assert all("enum" not in x["text"] for x in d)


def test_docstring_lines_excludes_body():
    t = docstring_lines(TARGET / "validate.py", "validate.py")
    assert "종료 코드" in t and "def main" not in t and "iter_errors" not in t


def _mini_design(cfg):
    """mini_target에 맞춘 확정된 설계: 대분류 d1(색: color 스키마, validate.py), d2(견본: swatch 스키마). 의도 둘이 모든 소분류에 연결됨 〔변경 C26〕."""
    from agent.config import phase_dir
    from agent.design import save_design
    from agent.guide import intent_units
    phase_dir(cfg).mkdir(parents=True, exist_ok=True)
    u = {"summary": "색 도구", "intents": [{"id": "I1", "area": "색", "text": "색은 이름과 밝기로 정한다"},
                                           {"id": "I2", "area": "견본", "text": "견본의 개수는 1 이상이다"}]}
    secs = intent_units(u)
    save_design(cfg, {"understanding": u, "confirmed": True, "decisions": {}, "gaps": {},
                      "groups": [{"id": "d1", "name": "색", "does": "색 데이터", "subs": [
                                     {"id": "d1.1", "name": "색 형식", "what": "name과 shade"},
                                     {"id": "d1.2", "name": "검사 실행", "what": "validate.py 종료 코드"},
                                     {"id": "d1.3", "name": "코드 없음", "what": "파일이 없는 소분류"}]},
                                 {"id": "d2", "name": "견본", "does": "견본 데이터", "subs": [
                                     {"id": "d2.1", "name": "견본 형식", "what": "count"}]}],
                      "sections": {s["sec"]: {"where": s["where"], "file": "의도", "text": s["text"], "subs": ["d1.1", "d1.2", "d1.3", "d2.1"],
                                              "suggest": "", "why": ""} for s in secs},
                      "files": {"d1.1": {"files": ["schemas/color.schema.json"]}, "d1.2": {"files": ["validate.py"]},
                                "d1.3": {"files": []}, "d2.1": {"files": ["schemas/swatch.schema.json"]}}})


def test_extract_items_plan_then_sub(cfg, fake):
    """〔변경 C16〕 대분류마다 검사 계획 → 소분류마다 확인 항목. 계획 밖 항목 표시, 정리 단계 되묻기, 대분류·소분류 붙이기."""
    _mini_design(cfg)

    def reply(p):
        if p["task"] == "repair":
            return {"decision": "fix", "item": {"kind": "accept/reject"}, "reason": "r"}
        if p["task"] == "plan":
            return {"checks": [{"id": "p1", "what": f"{s['name']} 규칙", "sub": s["id"], "sources": ["I1"]}
                               for s in p["subs"]] + [{"id": "px", "what": "엉뚱한 소분류", "sub": "d9.9"}]}
        sid = p["sub"]["id"]
        out = [{"id": "rule", "plan_id": p["plan"][0]["id"], "text": f"{sid} 규칙", "source": "I1",
                "kind": "weird" if sid == "d1.1" else "accept", "ask": False,
                "schemas": [] if sid == "d1.2" else [p["sub"]["files"][0].split("/")[1].split(".")[0]]}]
        if sid == "d2.1":
            out.append({"id": "extra", "plan_id": None, "text": "계획에 없던 규칙", "source": "I2",
                        "kind": "reject", "ask": False, "schemas": ["swatch"]})
        return {"items": out}
    f = fake({"spec": [reply] * 10})
    log, plans = [], {}
    items = extract_items(cfg, TARGET, log=log, plans=plans)
    sent = [json.loads(s) for s in f.sent["spec"]]
    sub = next(s for s in sent if s["task"] == "sub")
    assert "intents" in sub and "spec_examples" not in sub and "documents" not in sub   # 〔변경 C26〕 의도와 코드 이름만
    assert "code_names" in sub and "색 도구" in sub["understanding"]
    assert sorted(s["task"] for s in sent) == ["plan", "plan", "repair", "sub", "sub", "sub"]   # d1.3은 코드 파일이 없어 빠짐
    assert {c["sub"] for c in plans["d1"]["checks"]} == {"d1.1", "d1.2"} and plans["d1"]["dropped"]
    by = {i["id"]: i for i in items}
    assert set(by) == {"d1.1-rule", "d1.2-rule", "d2.1-rule", "d2.1-extra"}
    assert by["d1.1-rule"]["kind"] == "accept/reject" and [e["result"] for e in log] == ["고침"]
    assert by["d1.2-rule"]["target"] == "validate.py" and by["d2.1-rule"]["target"] == "schema"
    assert by["d2.1-extra"]["outside_plan"] and not by["d2.1-rule"]["outside_plan"]
    assert by["d2.1-rule"]["group"] == "d2" and by["d2.1-rule"]["sub_name"] == "견본 형식"
    sub = next(s for s in sent if s["task"] == "sub" and s["sub"]["id"] == "d1.1")
    assert sub["intents"]["I1"]["text"] == "I1: 색은 이름과 밝기로 정한다"
    assert "name" in sub["code_names"]["schemas/color.schema.json"]["fields"]                   # 코드에서 뽑은 칸 이름
    assert "schemas/color.schema.json" in sub["code_notes"]
    assert all("minLength" not in json.dumps(s) for s in sent)  # 스키마 제약은 보내지 않음


# ---------- 누출 검사 ----------

def test_forbidden_chunks_skip_descriptions_and_imports():
    chunks = [c for _, c in forbidden_chunks(TARGET)]
    assert not any("색 이름. 빈 글은" in c for c in chunks)
    assert any('"minLength": 1' in c for c in chunks)
    assert not any(c.startswith("import json import sys") for c in chunks)


def test_find_leaks_detects_schema_body_even_inside_string():
    chunks = forbidden_chunks(TARGET)
    body = (TARGET / "schemas/swatch.schema.json").read_text()
    assert find_leaks({"x": body}, chunks)
    assert find_leaks({"x": json.loads(body)}, chunks)  # 구조로 넣어도 잡힘
    code = (TARGET / "validate.py").read_text()
    assert find_leaks({"code": code}, chunks)


def test_public_interface_has_no_target_body():
    iface = public_interface(TARGET, ["color", "swatch"], ["color__red.json"])
    assert find_leaks(iface, forbidden_chunks(TARGET)) == []
    assert "종료 코드" in json.dumps(iface, ensure_ascii=False)


# ---------- call_llm ----------

def test_call_llm_logs_every_call(cfg, fake):
    fake({"spec": [{"items": []}]})
    assert llm.call_llm("spec", {"a": 1}) == {"items": []}
    rows = [json.loads(l) for l in (Path(cfg["logs_dir"]) / "llm_calls.jsonl").read_text().splitlines()]
    assert rows[0]["role"] == "spec" and rows[0]["model"] == "fake"
    assert '"a": 1' in rows[0]["sent"]["user"] and "items" in rows[0]["received"]


def test_call_llm_retries_bad_format_then_fails(cfg, fake):
    fake({"spec": ["형식 없음", "```json\n{\"ok\": 1}\n```"]})
    assert llm.call_llm("spec", {}) == {"ok": 1}
    fake({"test_writer": ["코드 아님", "```python\ndef (:\n```"]})
    with pytest.raises(llm.LLMOutputError):
        llm.call_llm("test_writer", {})


def test_call_llm_budget(cfg, fake):
    cfg["budget"]["max_llm_calls"] = 1
    fake({"spec": [{"a": 1}, {"a": 2}]})
    llm.call_llm("spec", {})
    with pytest.raises(llm.BudgetExceeded):
        llm.call_llm("spec", {})


def test_guard_blocks_target_body_for_blind_role(cfg, fake):
    f = fake({"test_writer": [py("x = 1")]})
    with pytest.raises(llm.LeakError):
        llm.call_llm("test_writer", {"schema": (TARGET / "schemas/color.schema.json").read_text()})
    assert "test_writer" not in f.sent  # 보내지 않음
    res = check_log(cfg)
    assert res["summary"]["test_writer"]["blocked"] == 1


# ---------- 실행기 ----------

def test_runner_records_pass_fail_and_shrunk_counterexample(cfg):
    res = run_tests(cfg, {"test_color.py": GOOD_COLOR, "test_swatch.py": SWATCH})
    by = {t["name"]: t for t in res["tests"]}
    assert by["test_shade_light"]["outcome"] == "passed" and by["test_shade_light"]["kind"] == "example"
    assert by["test_shade_other"]["outcome"] == "passed" and by["test_shade_other"]["kind"] == "property"
    bad = by["test_count_below_one"]
    assert bad["outcome"] == "failed" and bad["items"] == ["S-swatch-count"]
    assert "n=0" in bad["falsifying"]  # Hypothesis가 가장 작은 반례 0으로 줄임
    assert bad["detail"]["expected"].startswith("거부") and bad["detail"]["actual"].startswith("받음")
    assert ["swatch", "reject"] in bad["checks"]
    runs = (Path(cfg["logs_dir"]) / "runs.jsonl").read_text().splitlines()
    assert json.loads(runs[-1])["counts"] == {"passed": 3, "failed": 1}


def test_runner_reports_collection_error(cfg):
    res = run_tests(cfg, {"test_x.py": "def broken(:\n"})
    assert res["collection_errors"] and res["tests"] == []


def test_run_validate_in_temp_copy(cfg):
    code = '''
import pytest
from agent_harness import expect_exit
@pytest.mark.item("V-ok")
def test_ok():
    expect_exit({"color__a.json": {"name": "a", "shade": "dark"}}, 0)
@pytest.mark.item("V-bad")
def test_bad():
    expect_exit({"color__a.json": "{깨진"}, 1)
'''
    res = run_tests(cfg, {"test_validate.py": code})
    assert [t["outcome"] for t in res["tests"]] == ["passed", "passed"]
    assert not (TARGET / "samples").exists()  # 원본 예제 폴더는 그대로


# ---------- 루프 ----------

def test_loop_rewrites_test_problem_then_completes(cfg, fake):
    triage = {"kind": "test", "item": "S-color-shade", "reason": "expect_vaild 오타로 NameError"}
    f = fake({"test_writer": [py(BROKEN_COLOR), py(GOOD_COLOR)], "triage": [triage]})
    iface = public_interface(TARGET, cfg["schemas"], [])
    st = run_group(cfg, "color", ITEMS, iface, {}, TARGET)
    assert st["stopped"] == "완료" and st["rewrites"] == 1
    rewrite = json.loads(f.sent["test_writer"][1])
    assert rewrite["task"] == "rewrite" and "NameError" in rewrite["test_problems"][0]["triage_reason"]
    res = {r["id"]: r for r in item_results(ITEMS, {"color": st})}
    assert res["S-color-shade"]["status"] == "확인됨" and res["S-color-shade"]["grade"] == 3
    assert res["C-namelen"]["status"] == "명세 모호"


def test_loop_reports_code_problem_with_counterexample(cfg, fake):
    triage = {"kind": "code", "item": "S-swatch-count", "reason": "count 0을 받음. 항목은 1 이상"}
    f = fake({"test_writer": [py(SWATCH)], "triage": [triage, triage]})   # 코드 문제는 두 번 따로 분류 〔변경 C8〕
    st = run_group(cfg, "swatch", ITEMS, public_interface(TARGET, cfg["schemas"], []), {}, TARGET)
    assert st["stopped"] == "완료"
    r = {x["id"]: x for x in item_results(ITEMS, {"swatch": st})}["S-swatch-count"]
    assert r["status"] == "코드 문제" and "n=0" in r["counterexamples"][0]["input"]
    tri = json.loads(f.sent["triage"][0])
    assert "minimum" not in json.dumps(tri)  # 분류기도 스키마 본문을 받지 않음


def test_loop_supplements_when_property_test_missing(cfg, fake):
    only_example = GOOD_COLOR.split("@pytest.mark.item(\"S-color-shade\")\n@given")[0]
    f = fake({"test_writer": [py(only_example), py(GOOD_COLOR)]})
    st = run_group(cfg, "color", ITEMS, public_interface(TARGET, cfg["schemas"], []), {}, TARGET)
    assert st["supplements"] == 1 and st["stopped"] == "완료"
    assert json.loads(f.sent["test_writer"][1])["task"] == "supplement"


def test_loop_spec_ambiguity_becomes_question(cfg, fake):
    triage = {"kind": "spec", "item": "S-swatch-count", "reason": "0을 허용하는지 글로 알 수 없음",
              "question": "count 0을 받나?", "options": ["받는다", "거부"], "ask_reason": [1]}
    fake({"test_writer": [py(SWATCH)], "triage": [triage]})
    st = run_group(cfg, "swatch", ITEMS, public_interface(TARGET, cfg["schemas"], []), {}, TARGET)
    r = {x["id"]: x for x in item_results(ITEMS, {"swatch": st})}["S-swatch-count"]
    assert r["status"] == "명세 모호" and r["questions"][0]["question"] == "count 0을 받나?"


def test_sufficiency_conditions():
    tests = [{"items": ["S-color-shade"], "kind": "example", "checks": [["color", "accept"]], "outcome": "passed"}]
    miss = sufficiency("color", ITEMS[:1], tests)
    assert any("속성 검사 없음" in m for m in miss) and any("reject" in m for m in miss)


def test_budget_exhaustion_is_reported(cfg, fake):
    cfg["budget"]["max_llm_calls"] = 0
    fake({})
    st = run_group(cfg, "color", ITEMS, public_interface(TARGET, cfg["schemas"], []), {}, TARGET)
    assert "예산" in st["stopped"]
    r = {x["id"]: x for x in item_results(ITEMS, {"color": st})}["S-color-shade"]
    assert r["status"] == "확인 못 함"


# ---------- 항목 확정, 보고서 ----------

def test_reports_written(cfg, fake, tmp_path):
    code = {"kind": "code", "item": "S-swatch-count", "reason": "0을 받음"}
    fake({"test_writer": [py(SWATCH)], "triage": [code, code]})
    st = run_group(cfg, "swatch", ITEMS, public_interface(TARGET, cfg["schemas"], []), {}, TARGET)
    groups = {"swatch": st}
    results = item_results(ITEMS, groups)
    meta = {"time": "now", "llm_calls": 2, "confirmed_by": "auto", "budget_exhausted": False}
    v = write_validation_md(tmp_path / "v.md", cfg, ITEMS, results, groups, meta)
    q = write_questions_md(tmp_path / "q.md", cfg, results)
    assert "## 코드 문제 (반례)" in v and "S-swatch-count" in v and "n=0" in v
    assert "C-namelen" in q and "docs/spec.md:4" in q and "3. " in q and "A. 제한 없음" in q


def test_make_groups_splits_large_schema(cfg):
    from agent.loop import group_items, make_groups
    cfg["budget"]["items_per_file"] = 2
    many = [dict(ITEMS[0], id=f"S-color-{k}") for k in range(5)]
    groups = make_groups(cfg, many)
    assert groups == ["color__p1", "color__p2", "color__p3", "swatch", "validate"]
    assert [i["id"] for i in group_items("color__p3", many, 2)] == ["S-color-4"]


def test_run_all_resumes_finished_groups_and_contains_errors(cfg, fake, tmp_path):
    from agent.loop import run_all
    cfg["schemas"] = ["color"]
    ck = tmp_path / "groups"

    def boom(_):
        raise RuntimeError("연결 끊김")
    fake({"test_writer": [boom, py(GOOD_COLOR)]})
    iface = public_interface(TARGET, cfg["schemas"], [])
    first = run_all(cfg, ITEMS, iface, {}, TARGET, checkpoint_dir=ck)
    assert first["color"]["stopped"].startswith("오류: RuntimeError")  # 한 묶음 오류가 전체를 멈추지 않음
    second = run_all(cfg, ITEMS, iface, {}, TARGET, checkpoint_dir=ck)
    assert second["color"]["stopped"] == "완료" and not second["color"].get("resumed")
    fake({})  # 세 번째는 LLM을 부르지 않아야 한다
    third = run_all(cfg, ITEMS, iface, {}, TARGET, checkpoint_dir=ck)
    assert third["color"]["resumed"] and third["color"]["stopped"] == "완료"


def test_backend_retries_transient_error(monkeypatch, cfg, fake):
    import anthropic
    fake({})
    calls = {"n": 0}

    class Stream:
        def __enter__(self):
            calls["n"] += 1
            if calls["n"] == 1:
                raise TimeoutError("read timed out")
            return self

        def __exit__(self, *a):
            return False

        def get_final_message(self):
            class U: input_tokens = 1; output_tokens = 1
            class B: type = "text"; text = "ok"
            class M: content = [B()]; usage = U(); stop_reason = "end_turn"
            return M()

    class Client:
        def __init__(self, **kw):
            self.messages = self

        def stream(self, **kw):
            return Stream()
    monkeypatch.setattr(anthropic, "Anthropic", Client)
    monkeypatch.setattr(llm, "RETRY_WAITS", (0,))
    text, _ = llm.anthropic_backend("m", "s", "u", 10)
    assert text == "ok" and calls["n"] == 2


def test_name_list_from_items_is_not_a_leak():
    chunks = forbidden_chunks(TARGET)
    body = (TARGET / "schemas/color.schema.json").read_text()
    names_chunk = [c for _, c in chunks if '"name", "shade"' in c]
    assert names_chunk  # required 목록 조각이 실제로 본문 조각에 있음
    code = 'REQUIRED = ["name", "shade"]\nSHADES = ["light", "dark"]\n'
    with_items = {"items": [{"text": "name과 shade가 필수. shade는 light, dark"}], "previous_code": code}
    assert not any('"name", "shade"' in h for h in find_leaks(with_items, chunks))
    without = {"items": [{"text": "다른 글"}], "previous_code": 'REQUIRED = ["name", "shade"]'}
    assert find_leaks({"previous_code": body}, chunks)  # 구조가 섞인 본문은 여전히 잡힘


def test_item_with_no_passing_test_is_not_confirmed():
    t = {"name": "t1", "items": ["S-color-shade", "S-swatch-count"], "kind": "example", "outcome": "failed",
         "checks": [], "detail": {"input": "x"}, "falsifying": None}
    from agent.loop import _key
    groups = {"color": {"results": {"tests": [t]}, "stopped": "완료", "item_ids": ["S-color-shade"],
                        "triage": {_key(t): {"kind": "code", "item": "S-swatch-count", "reason": "count 탓"}}}}
    r = {x["id"]: x for x in item_results(ITEMS, groups)}["S-color-shade"]
    assert r["status"] == "확인 못 함"


# --- 정리 단계 A·B·C 〔변경 C5〕 ---

OK = {"text": "count는 1 이상", "source": "docs/spec.md:3", "kind": "reject", "target": "schema",
      "schemas": ["swatch"], "ask": False}


def test_tidy_a_changes_shape_only_without_llm(cfg, fake):
    f = fake({"spec": []})  # 부르면 응답이 없어 실패한다
    log = []
    raw = [dict(OK), dict(OK, id="X"), dict(OK, id="X"), {"kind": "reject"},
           dict(OK, ask=True, ask_reason=1, question="받나?", options=["예", "아니오"])]
    items = finalize_items(raw, ["color", "swatch"], "S-swatch", "schema", log=log)
    assert [i["id"] for i in items] == ["S-swatch-1", "X", "X", "S-swatch-5"]  # 중복 번호는 dedupe_ids가 붙임
    assert items[0]["ask_reason"] == [] and items[0]["question"] is None and items[0]["options"] == []
    assert items[3]["ask_reason"] == [1]
    assert log == [{"step": "C", "id": None, "result": "버림", "reason": "내용 문장 없음", "raw": {"kind": "reject"}}]
    assert "spec" not in f.sent


def test_find_problems_flags_values_that_need_meaning():
    sch = ["color", "swatch"]
    item, _ = tidy_item(dict(OK, kind="must", ask="false", schemas=["swatchh"], source=""), "S", 1, "schema")
    fields = {p["field"] for p in find_problems(item, sch)}
    assert fields == {"kind", "ask", "schemas", "source"}  # "false"(글자)를 참으로 바꾸지 않는다
    q, _ = tidy_item(dict(OK, ask=True, question="", options=["하나"]), "S", 1, "schema")
    assert {p["field"] for p in find_problems(q, sch)} == {"question", "options", "ask_reason"}
    assert find_problems(tidy_item(dict(OK), "S", 1, "schema")[0], sch) == []


def test_tidy_b_repair_fixes_only_problem_fields_and_records(cfg, fake):
    f = fake({"spec": [{"decision": "fix", "item": {"kind": "reject", "text": "바뀌면 안 됨"}, "reason": "거부 뜻"}]})
    log = []
    items = finalize_items([dict(OK, kind="must")], ["swatch"], "S", "schema", lambda it: "3: count는 1 이상", log)
    assert items[0]["kind"] == "reject" and items[0]["text"] == OK["text"]
    assert items[0]["repairs"] == [{"field": "kind", "before": "must", "after": "reject"}]
    assert log[0]["result"] == "고침"
    sent = json.loads(f.sent["spec"][0])
    assert sent["task"] == "repair" and sent["problems"][0]["field"] == "kind" and "kind" in sent["allowed"]
    assert sent["source_text"] == "3: count는 1 이상"


def test_tidy_b_proposal_becomes_question(cfg, fake):
    fake({"spec": [{"decision": "propose", "proposal": "두 필드 합 비교", "reason": "네 종류로 표현 불가"}]})
    log = []
    items = finalize_items([dict(OK, kind="sum")], ["swatch"], "S", "schema", log=log)
    q = items[0]
    assert q["ask"] is True and q["ask_reason"] == [TIDY_REASON] and "두 필드 합 비교" in q["question"]
    assert len(q["options"]) == 3 and log[0]["result"] == "질문 (새 방식 제안)"


def test_tidy_b_gives_up_after_limit_and_asks(cfg, fake):
    bad = {"decision": "fix", "item": {"kind": "still-bad"}, "reason": "?"}
    f = fake({"spec": [bad, bad, bad]})
    log = []
    items = finalize_items([dict(OK, kind="must")], ["swatch"], "S", "schema", log=log)
    assert len(f.sent["spec"]) == 2  # 상한 MAX_REPAIRS
    assert items[0]["ask"] is True and items[0]["ask_reason"] == [TIDY_REASON]
    assert log[0]["result"] == "질문 (상한 초과)"


def test_tidy_c_out_of_scope_is_dropped_with_record(cfg, fake):
    fake({"spec": [{"decision": "out_of_scope", "reason": "send_email에만 걸림"}]})
    log = []
    items = finalize_items([dict(OK, schemas=["send_email"])], ["swatch"], "S", "schema", log=log)
    assert items == [] and log[0]["step"] == "C" and "send_email" in log[0]["reason"]


def test_tidy_b_typo_in_scope_name_is_fixed(cfg, fake):
    fake({"spec": [{"decision": "fix", "item": {"schemas": ["swatch"]}, "reason": "오타"}]})
    items = finalize_items([dict(OK, schemas=["swatchh"])], ["swatch"], "S", "schema")
    assert items[0]["schemas"] == ["swatch"] and items[0]["ask"] is False


def test_compare_flow_conflict_compare_judge_final(cfg, fake):
    """〔변경 C20〕 명세 어긋남 점검(코드 안 봄) → 코드 비교(코드 본문 보냄) → 차이 판정 → 최종 결과와 질문."""
    from agent.compare import code_compare, conflict_check, final_results, judge, open_questions
    _mini_design(cfg)
    base = {"group": "d1", "group_name": "색", "sub": "d1.1", "sub_name": "색 형식", "kind": "reject", "ask": False, "source": ""}
    items = [dict(base, id="d1.1-a", text="a", origin="spec"), dict(base, id="d1.1-b", text="b", origin="design", reason="r"),
             dict(base, id="d1.1-c", text="c", origin="design", reason="r"), dict(base, id="d1.1-d", text="d", origin="spec"),
             dict(base, id="d1.1-e", text="e", origin="spec")]
    f = fake({"spec_conflict": [{"items": [{"id": "d1.1-e", "verdict": "conflict", "note": "명세와 반대"}]}],
              "code_compare": [{"items": [{"id": "d1.1-a", "status": "implemented"}, {"id": "d1.1-b", "status": "missing"},
                                          {"id": "d1.1-c", "status": "different"}, {"id": "d1.1-d", "status": "missing"}],
                                "extra": [{"behavior": "x도 받음", "where": "schemas/color.schema.json:3"}]}],
              "diff_judge": [{"items": [{"id": "d1.1-b", "verdict": "design_diff", "reason": "참고"},
                                        {"id": "d1.1-c", "verdict": "unclear", "reason": "애매", "question": "q?", "options": ["1", "2"]},
                                        {"id": "d1.1-d", "verdict": "ok", "reason": "실행하니 됨"}],
                              "extra": [{"behavior": "x도 받음", "verdict": "violation", "reason": "위반"}]}]})
    v = conflict_check(cfg, TARGET, items)
    assert v["d1.1-e"]["verdict"] == "conflict" and v["d1.1-a"]["verdict"] == "unchecked"
    assert '"type"' not in f.sent["spec_conflict"][0]          # 코드 본문을 보내지 않음
    items[4]["conflict"] = v["d1.1-e"]["note"]
    cmp = code_compare(cfg, TARGET, [i for i in items if not i.get("conflict")])
    assert "schemas/color.schema.json" in json.loads(f.sent["code_compare"][0])["code"]
    results = [{"id": "d1.1-a", "status": "확인됨", "evidence": "통과"}, {"id": "d1.1-d", "status": "확인됨", "evidence": "통과"}]
    judged = judge(cfg, TARGET, items, cmp, results)
    sent = json.loads(f.sent["diff_judge"][0])
    assert [i["id"] for i in sent["items"]] == ["d1.1-b", "d1.1-c", "d1.1-d"] and sent["extra"]
    st = {r["id"]: r["status"] for r in final_results(items, results, cmp, judged)}
    assert st == {"d1.1-a": "확인됨", "d1.1-b": "설계와 다름 (참고)", "d1.1-c": "판단 불가 (질문)",
                  "d1.1-d": "확인됨", "d1.1-e": "의도와 어긋남 (제외)"}
    qs = open_questions(items, results, judged, {})
    assert [q["key"] for q in qs] == ["d1.1-c"]
    assert open_questions(items, results, judged, {"d1.1-c": {"answer": "1"}}) == []


# ---------- 〔변경 C27〕 ----------

def _item(i, **kw):
    return {"id": i, "text": i, "group": "d1", "group_name": "색", "sub": "d1.1", "sub_name": "색 형식", "kind": "reject",
            "ask": False, "source": "I1", "origin": "design", "reason": "r", **kw}


def test_referenced_files_follow_refs_and_imports(tmp_path):
    """참조의 참조까지 찾고, 자기 자신·대상 밖 모듈·돌아오는 참조는 넣지 않는다."""
    from agent.interface import referenced_files
    (tmp_path / "schemas").mkdir()
    (tmp_path / "pkg").mkdir()
    w = lambda rel, text: (tmp_path / rel).write_text(text, encoding="utf-8")
    w("schemas/a.schema.json", '{"properties": {"x": {"$ref": "b.schema.json#/$defs/k"}, "y": {"$ref": "#/$defs/z"}}}')
    w("schemas/b.schema.json", '{"$defs": {"k": {"$ref": "https://example.test/schemas/c.schema.json"}}}')
    w("schemas/c.schema.json", '{"items": [{"$ref": "a.schema.json"}, {"$ref": "gone.schema.json"}]}')
    w("run.py", "import json\nfrom pkg.load import f\nfrom pkg import other\n")
    w("pkg/load.py", "def f(): pass\n")
    w("pkg/other.py", "")
    assert referenced_files(tmp_path, ["schemas/a.schema.json"]) == ["schemas/b.schema.json", "schemas/c.schema.json"]
    assert referenced_files(tmp_path, ["run.py"]) == ["pkg/load.py", "pkg/other.py"]
    assert referenced_files(tmp_path, ["schemas/a.schema.json", "schemas/b.schema.json"]) == ["schemas/c.schema.json"]


def test_judge_gets_definitions_and_all_intents_but_not_questions(cfg, fake):
    """swatch가 참조하는 color의 정의와, 소분류에 연결되지 않은 의도까지 판정기에 보낸다. 답을 기다리는 질문은 판정하지 않는다."""
    from agent.compare import code_compare, judge
    from agent.design import load_design, save_design
    _mini_design(cfg)
    d = load_design(cfg)
    d["sections"]["I1"]["subs"] = ["d1.1"]                       # I1은 d2.1에 연결되지 않음
    save_design(cfg, d)
    items = [_item("d2.1-a", sub="d2.1"), _item("d2.1-q", sub="d2.1", ask=True, question="q?")]
    f = fake({"code_compare": [{"items": [{"id": "d2.1-a", "status": "missing"}, {"id": "d2.1-q", "status": "different"}], "extra": []}],
              "diff_judge": [{"items": [{"id": "d2.1-a", "verdict": "violation", "reason": "r"}]}]})
    cmp = code_compare(cfg, TARGET, items)
    judge(cfg, TARGET, items, cmp, [])
    for role in ("code_compare", "diff_judge"):
        p = json.loads(f.sent[role][0])
        assert list(p["code"]) == ["schemas/swatch.schema.json"] and list(p["code_refs"]) == ["schemas/color.schema.json"]
    p = json.loads(f.sent["diff_judge"][0])
    assert "I1:" in p["all_intents"] and "I1:" not in p["intent_text"]
    assert [i["id"] for i in p["items"]] == ["d2.1-a"]


def test_final_results_question_and_from_code():
    """질문은 코드 비교가 '구현됨'이어도 확인됨이 아니다. 코드에서 온 기대는 검사에서 빠지고 따로 표시된다."""
    from agent.compare import final_results
    from agent.loop import item_results
    items = [_item("d1.1-q", ask=True, question="어느 쪽?", options=["1", "2"]), _item("d1.1-c", conflict="목록이 의도에 없음", conflict_kind="from_code"),
             _item("d1.1-x", conflict="I1과 반대", conflict_kind="conflict"), _item("d1.1-ok")]
    cmp = {"d1.1": {"items": {i["id"]: {"status": "implemented", "note": "n"} for i in items}}}
    res = item_results(items, {})
    st = {r["id"]: r["status"] for r in final_results(items, res, cmp, {})}
    assert st == {"d1.1-q": "판단 불가 (질문)", "d1.1-c": "코드에서 온 기대 (제외)", "d1.1-x": "의도와 어긋남 (제외)", "d1.1-ok": "확인됨"}
    assert "코드에서 가져온" in next(r for r in res if r["id"] == "d1.1-c")["evidence"]


def test_stage_check_marks_from_code(cfg, fake):
    import run_phase_a
    from agent.config import phase_dir
    _mini_design(cfg)
    draft = [_item("d1.1-list"), _item("d1.1-ok")]
    (phase_dir(cfg) / "items_draft.json").write_text(json.dumps(draft), encoding="utf-8")
    f = fake({"spec_conflict": [{"items": [{"id": "d1.1-list", "verdict": "from_code", "note": "세 값이 의도에 없음"}, {"id": "d1.1-ok", "verdict": "ok"}]}]})
    items = {i["id"]: i for i in run_phase_a.stage_check(cfg)}
    assert items["d1.1-list"]["conflict"] == "세 값이 의도에 없음" and items["d1.1-list"]["conflict_kind"] == "from_code"
    assert "conflict" not in items["d1.1-ok"] and "I2:" in json.loads(f.sent["spec_conflict"][0])["all_intents"]
