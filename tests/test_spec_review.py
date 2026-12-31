"""변경 C8 단위 테스트: 명세 점검·고치기 루프, 검증 계획, 명세 검토(사람 결정 반영), 되돌리기, 코드 문제 재확인.

fixtures/mini_target 명세:
  docs/spec.md:2 "- color: name(빈 글 안 됨)과 shade(light | dark)만 가진다."
  docs/spec.md:3 "- swatch: color와 count. count는 1 이상인 정수."
"""

from agent.loop import item_results, recheck_code, run_group
from agent.interface import public_interface
from conftest import FIX, py

TARGET = FIX / "mini_target"


def item(id, text, source="docs/spec.md:3", **kw):
    return {"id": id, "text": text, "source": source, "kind": "accept/reject", "target": "schema",
            "schemas": ["swatch"], "ask": False, "ask_reason": [], "question": None, "options": [], **kw}


COUNT = item("S-swatch-count", "count는 1 이상인 정수만 받는다")
COUNT_EXTRA = item("S-swatch-count", "count는 1 이상 100 이하인 정수만 받는다")
SHADE = item("S-color-shade", "shade는 light, dark만 받는다", "docs/spec.md:2", schemas=["color"])


# ---------- ① 점검 ----------


# ---------- ②③ 고치기와 다시 점검 ----------


# ---------- 검증 계획 ----------


PLANNED = {**COUNT, "plan": [{"id": "c1", "desc": "보통 값", "value": 3, "expect": "accept", "basis": "docs/spec.md:3"},
                             {"id": "c2", "desc": "0", "value": 0, "expect": "reject", "basis": "docs/spec.md:3"},
                             {"id": "c3", "desc": "1.0", "value": 1.0, "expect": "decide", "basis": "추측"}]}

PLANNED_TESTS = '''
import pytest
from hypothesis import given, strategies as st
from agent_harness import expect_valid, expect_invalid, load_example

@pytest.mark.item("S-swatch-count")
@pytest.mark.parametrize("n", [pytest.param(3, marks=pytest.mark.case("S-swatch-count#c1"))])
def test_ok(n):
    x = load_example("swatch__three.json"); x["count"] = n; expect_valid("swatch", x)

@pytest.mark.item("S-swatch-count")
@given(st.integers(min_value=1))
def test_ok_many(n):
    x = load_example("swatch__three.json"); x["count"] = n; expect_valid("swatch", x)
'''


def test_sufficiency_requires_every_decided_case_and_harness_records_case_marks(cfg, fake):
    fake({"test_writer": [py(PLANNED_TESTS), py(PLANNED_TESTS)]})
    cfg["budget"]["max_supplements"] = 1
    st = run_group(cfg, "swatch", [PLANNED], public_interface(TARGET, cfg["schemas"], []), {}, TARGET)
    tests = st["results"]["tests"]
    assert [t["cases"] for t in tests if t["name"].startswith("test_ok[")] == [["S-swatch-count#c1"]]
    assert any("S-swatch-count#c2" in m for m in st["missing"])                      # reject 경우가 없음
    assert not any("#c3" in m for m in st["missing"])                                 # 정하기 전인 경우는 요구하지 않음
    r = item_results([PLANNED], {"swatch": st})[0]
    assert "검증 계획의 경우 1/2개 검사" in r["evidence"] and any("c3" in u for u in r["unverified"])


# ---------- 코드 문제 재확인 ----------

def test_code_problem_is_rechecked_and_disagreement_is_unsure(cfg, fake):
    t = {"name": "t1", "items": ["S-swatch-count"], "kind": "example", "outcome": "failed", "longrepr": "", "detail": {}}
    fake({"triage": [{"kind": "test", "item": "S-swatch-count", "reason": "다른 필드까지 바꿈"}]})
    first = {"kind": "code", "item": "S-swatch-count", "reason": "0을 받음"}
    d = recheck_code(first, t, [COUNT], "def t1(): pass", TARGET)
    assert d["kind"] == "unsure" and "엇갈림" in d["reason"]
    from agent.loop import _key
    groups = {"swatch": {"results": {"tests": [t]}, "stopped": "완료", "item_ids": [COUNT["id"]], "triage": {_key(t): d}}}
    r = item_results([COUNT], groups)[0]
    assert r["status"] == "확인 못 함" and "엇갈림" in r["unverified"][0]
    fake({"triage": []})
    assert recheck_code({"kind": "test", "item": "x", "reason": "r"}, t, [COUNT], "", TARGET)["kind"] == "test"  # 다시 부르지 않음


# ---------- 명세 검토: 결정 반영 ----------


# ---------- 되돌리기 ----------


def test_project_api_key_reads_dotenv(tmp_path):
    from agent.llm import project_api_key
    assert project_api_key(tmp_path / ".env") is None
    (tmp_path / ".env").write_text("# 주석\nOTHER=1\nexport ANTHROPIC_API_KEY='sk-test-123'\n", encoding="utf-8")
    assert project_api_key(tmp_path / ".env") == "sk-test-123"
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=\n", encoding="utf-8")
    assert project_api_key(tmp_path / ".env") is None


def test_validation_md_groups_by_design(tmp_path):
    from agent.report import _by_design
    items = [{"id": "d2.1-a", "text": "count는 1 이상", "source": "docs/spec.md:3", "group": "d2", "group_name": "견본",
              "sub": "d2.1", "sub_name": "견본 형식", "outside_plan": True},
             {"id": "d1.1-a", "text": "shade", "source": "docs/spec.md:2", "group": "d1", "group_name": "색", "sub": "d1.1", "sub_name": "색 형식"}]
    L = "\n".join(_by_design(items, [{"id": "d2.1-a", "status": "코드 문제"}, {"id": "d1.1-a", "status": "확인됨"}]))
    assert L.index("### d1 색") < L.index("### d2 견본")
    assert "d2.1-a (계획 밖) | 코드 문제" in L


