"""변경 C6 단위 테스트: 명세 예시가 없을 때의 예시 만들기·확인, 질문 묶기·순서, 답 재사용.

fixtures/mini_target의 swatch 스키마를 "명세 예시가 없는 단위"로 쓴다 (spec_examples에서 swatch 예시를 뺀 폴더).
swatch: color와 count. 스키마는 추가 필드를 받지 않고(additionalProperties false), count는 정수다.
"""
import json
import shutil

import pytest

from agent.examples import blame, error_paths, settle_example, try_example, units_without_example
from agent.loop import items_sig, run_all
from agent.questions import question_list
from agent.report import write_questions_md
from tests.conftest import FIX

RED = {"name": "red", "shade": "dark"}
OK_BASIS = [{"path": "/color/name", "source": "schemas/color.schema.json:9"},
            {"path": "/color/shade", "source": "docs/spec.md:2"},
            {"path": "/count", "source": "docs/spec.md:3"}]
SWATCH_ITEMS = [{"id": "S-swatch-count", "text": "count는 1 이상인 정수만 받는다", "source": "docs/spec.md:3",
                 "kind": "accept/reject", "target": "schema", "schemas": ["swatch"], "ask": False},
                {"id": "S-swatch-color", "text": "color는 color 스키마를 따른다", "source": "docs/spec.md:3",
                 "kind": "accept/reject", "target": "schema", "schemas": ["swatch"], "ask": False}]


@pytest.fixture
def no_swatch_example(cfg, tmp_path):
    d = tmp_path / "examples"
    d.mkdir()
    shutil.copy(FIX / "spec_examples" / "color__red.json", d)
    cfg["spec_examples_dir"] = str(d)
    return cfg


def test_units_without_example(cfg):
    assert units_without_example(cfg, {"color__red.json": RED}) == ["swatch"]
    assert units_without_example(cfg, {"color__red.json": RED, "swatch__three.json": {}}) == []


def test_try_example_runs_target_copy(cfg):
    assert try_example(cfg, "swatch", {"color": RED, "count": 3}) == []
    errs = try_example(cfg, "swatch", {"color": RED, "count": 3, "memo": ""})
    assert errs and "memo" in errs[0]
    assert error_paths(try_example(cfg, "swatch", {"color": RED, "count": "3"})) == ["/count"]


def test_blame_prefers_spec_based_value_and_treats_missing_basis_as_guess():
    basis = OK_BASIS + [{"path": "/memo", "source": "추측"}]
    assert blame(["(루트): Additional properties are not allowed ('memo' was unexpected)"], basis) == \
        {"path": "/memo", "source": "추측"}
    assert blame(["count: '3' is not of type 'integer'"], basis) == {"path": "/count", "source": "docs/spec.md:3"}
    assert blame(["(루트): 'extra' is a required property"], basis)["source"] == "추측"   # 근거 목록에 없는 필드
    both = ["(루트): Additional properties are not allowed ('memo' was unexpected)", "count: '3' is not of type 'integer'"]
    assert blame(both, basis)["source"] == "docs/spec.md:3"   # 사람에게 물어야 할 쪽이 먼저


def test_settle_regenerates_when_guessed_value_is_rejected(no_swatch_example, fake):
    f = fake({"example": [
        {"value": {"color": RED, "count": 3, "memo": ""}, "basis": OK_BASIS + [{"path": "/memo", "source": "추측"}]},
        {"value": {"color": RED, "count": 3}, "basis": OK_BASIS}]})
    rec = settle_example(no_swatch_example, "swatch", SWATCH_ITEMS)
    assert rec["status"] == "확정" and rec["value"] == {"color": RED, "count": 3} and len(rec["attempts"]) == 2
    second = json.loads(f.sent["example"][1])
    assert second["avoid"][0]["path"] == "/memo"
    assert "unexpected" not in f.sent["example"][1]   # AI 코드의 오류 글은 예시 작성기에 보내지 않는다


def test_settle_asks_when_spec_based_value_is_rejected(no_swatch_example, fake):
    fake({"example": [{"value": {"color": RED, "count": "3"}, "basis": OK_BASIS}]})
    rec = settle_example(no_swatch_example, "swatch", SWATCH_ITEMS)
    assert rec["status"] == "질문"
    assert rec["question"]["source"] == "docs/spec.md:3" and rec["question"]["path"] == "/count"


def test_settle_gives_up_after_regen_limit(no_swatch_example, fake):
    no_swatch_example["examples"] = {"max_regen": 1}
    bad = {"value": {"color": RED, "count": 3, "memo": ""}, "basis": OK_BASIS + [{"path": "/memo", "source": "추측"}]}
    fake({"example": [bad, bad]})
    assert settle_example(no_swatch_example, "swatch", SWATCH_ITEMS)["status"] == "확인 못 함"


def test_question_list_merges_by_line_and_orders_by_blocked():
    results = [{"id": "C-name-max", "text": "색 이름 최대 길이", "source": "docs/spec.md:4",
                "questions": [{"question": "최대 길이는?", "options": [], "ask_reason": [3], "from": "spec"}]},
               {"id": "S-swatch-count-zero", "text": "count 0은?", "source": "docs/spec.md:3",
                "questions": [{"question": "0을 거부하나?", "options": ["예", "아니오"], "ask_reason": [1], "from": "spec"}]}]
    records = {"swatch": {"status": "질문", "value": {"color": RED, "count": "3"},
                          "question": {"source": "docs/spec.md:3", "path": "/count", "question": "count가 정수가 맞나?",
                                       "options": ["맞다", "아니다"], "ask_reason": [1]}}}
    groups = question_list(results, records, SWATCH_ITEMS)
    assert [g["source"] for g in groups] == ["docs/spec.md:3", "docs/spec.md:4"]   # 막힌 수 3 > 1
    assert len(groups[0]["entries"]) == 2   # 1단계 질문과 예시 질문이 한 묶음
    assert set(groups[0]["blocked"]) == {"S-swatch-count", "S-swatch-color", "S-swatch-count-zero"}


def test_settle_with_spec_right_answer_reports_code_problem_candidate(no_swatch_example, fake):
    fake({"example": []})   # LLM을 부르지 않아야 한다
    rec = settle_example(no_swatch_example, "swatch", SWATCH_ITEMS,
                         answer={"kind": "spec_right", "path": "/count", "example": {"count": "3"}})
    assert rec["status"] == "코드 문제 후보"


def test_run_all_skips_unsettled_unit_and_reruns_when_item_text_changes(cfg, fake, tmp_path):
    fake({"test_writer": []})   # 다시 돌면 LLM을 부르다 실패한다 → "오류"로 남는다
    ck = tmp_path / "groups"
    ck.mkdir()
    color = [{"id": "S-color-name", "text": "name은 빈 글이 아니다", "source": "docs/spec.md:2", "kind": "reject",
              "target": "schema", "schemas": ["color"], "ask": False}]
    saved = {"group": "color", "item_ids": ["S-color-name"], "items_sig": items_sig(color), "stopped": "완료",
             "code": None, "results": None, "triage": {}}
    (ck / "color.json").write_text(json.dumps(saved), encoding="utf-8")

    out = run_all(cfg, color + SWATCH_ITEMS, {}, {}, FIX / "mini_target", checkpoint_dir=ck, skip={"swatch": "출발 예시 미확정"})
    assert out["color"].get("resumed") is True
    assert out["swatch"]["stopped"] == "출발 예시 미확정"

    changed = [{**color[0], "text": color[0]["text"] + " → 사람 답: 빈 글은 거부"}]
    out = run_all(cfg, changed, {}, {}, FIX / "mini_target", checkpoint_dir=ck)
    assert not out["color"].get("resumed") and out["color"]["stopped"].startswith("오류")


def test_questions_md_lists_first_k_groups(cfg, tmp_path):
    cfg["questions"] = {"ask_first": 1}
    results = [{"id": f"Q-{n}", "text": "t", "source": f"docs/spec.md:{n}",
                "questions": [{"question": f"질문 {n}", "options": [], "ask_reason": [1], "from": "spec"}]} for n in (2, 3)]
    text = write_questions_md(tmp_path / "q.md", cfg, results, items=[])
    assert text.index("먼저 답할 질문") < text.index("Q1.") < text.index("나중에 답해도 되는 질문") < text.index("Q2.")
