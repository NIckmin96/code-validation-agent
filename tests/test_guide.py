"""명세 글 모으기, 유추, 설계 대조 (변경 C9, C11, C13~C15): 조각 모으기, 절, 단계 가리기, 유추·확인, 설계 대조, 보기 파일."""
import json
import shutil

import pytest

from agent.config import phase_dir
from agent.guide import (Unconfirmed, collect_fragments, confirm_understanding, infer_only, intent_units, mask_stage, md_fragments,
                         sections, stage_compare, understanding_path)
from agent.design import accept_design, decide, design_path, design_sections, run_auto, save_design
from agent.guide_view import write_design_md, write_understanding_md
from conftest import FIX

CLAUDE = """# 도구
## 원칙
- 줄은 파일과 줄 번호로 가리킨다 〔변경 C1〕
  - `file`은 폴더 기준 상대 경로다
- 이 도구는 사람을 돕는다
"""
CHANGES = """# 변경 기록
## C1. 줄은 파일 + 줄 번호로 가리킨다
- `file`은 /로 시작하지 않고 `..`를 쓰지 않는다
```python
# 이것은 제목이 아니다
x = 1
```
| 필드 | 필수 |
|---|---|
| `file` | 예 |

긴 문단의 첫 줄이고
둘째 줄은 앞 조각에 붙는다
"""


@pytest.fixture
def target(tmp_path):
    t = tmp_path / "target"
    (t / "docs").mkdir(parents=True)
    (t / "schemas").mkdir()
    (t / "samples").mkdir()
    (t / "CLAUDE.md").write_text(CLAUDE, encoding="utf-8")
    (t / "docs" / "changes.md").write_text(CHANGES, encoding="utf-8")
    (t / "samples" / "answer.md").write_text("# 평가용 정답\n- 열면 안 된다\n", encoding="utf-8")
    shutil.copy(FIX / "mini_target" / "schemas" / "color.schema.json", t / "schemas")
    shutil.copy(FIX / "mini_target" / "validate.py", t)
    return t


@pytest.fixture
def gcfg(cfg, target):
    cfg["target_dir"] = str(target)
    cfg["schemas"] = ["color"]
    cfg["workers"] = 1
    cfg["guide"] = {"code_files": ["validate.py"], "phase_terms": ["file"], "min_score": 0.5, "cut_runs": 2}
    phase_dir(cfg).mkdir(parents=True, exist_ok=True)       # 사람이 확인한 유추 (대분류의 전제)
    u = {"summary": "색을 다루는 도구", "confirmed": True, "fix": "",
         "intents": [{"id": "I1", "area": "색", "text": "색은 이름과 밝기로 정한다"},
                     {"id": "I2", "area": "색", "text": "실행 시간이 길면 멈춘다"}]}
    understanding_path(cfg).write_text(json.dumps(u), encoding="utf-8")
    secs = intent_units(u)                                  # 사람이 확정한 설계 대조: 모든 의도가 이번 Phase 대분류 d1에 연결됨 〔변경 C13, C26〕
    save_design(cfg, {"made_at": "", "models": {}, "understanding": u,
                      "groups": [{"id": "d1", "name": "색 데이터", "does": "색 데이터를 정한다",
                                  "subs": [{"id": "d1.1", "name": "색 형식", "what": "색 이름과 밝기"}]}],
                      "sections": {s["sec"]: {"where": s["where"], "file": "의도", "text": s["text"], "subs": ["d1.1"], "suggest": "", "why": ""} for s in secs},
                      "gaps": {}, "decisions": {}, "confirmed": True, "added": [], "warnings": [], "failures": [],
                      "files": {"d1.1": {"files": ["validate.py"], "why": ""}}})
    cfg["guide"]["phase_groups"] = ["d1"]
    return cfg


def test_md_fragments_structure():
    fr = {f["id"]: f for f in md_fragments(CHANGES, "docs/changes.md")}
    assert fr["docs/changes.md:2"]["kind"] == "heading"
    assert "docs/changes.md:5" not in fr                       # 코드 블록 안의 # 줄은 제목이 아니다
    assert fr["docs/changes.md:4"]["kind"] == "code"
    assert fr["docs/changes.md:3"]["parent"] == "docs/changes.md:2"
    assert fr["docs/changes.md:8"]["kind"] == "table_head"
    assert "docs/changes.md:9" not in fr                       # 표 구분선은 뺀다
    row = fr["docs/changes.md:10"]
    assert row["kind"] == "row" and row["parent"] == "docs/changes.md:8" and "필수" in row["head"]
    para = fr["docs/changes.md:12"]
    assert para["text"].endswith("앞 조각에 붙는다") and para["end"] == 13
    cl = {f["id"]: f for f in md_fragments(CLAUDE, "CLAUDE.md")}
    assert cl["CLAUDE.md:4"]["parent"] == "CLAUDE.md:3"          # 들여쓴 글머리표 → 위 글머리표
    assert cl["CLAUDE.md:5"]["parent"] == "CLAUDE.md:2"


def test_collect_skips_heldout_and_marks_code(gcfg, target):
    fr = collect_fragments(gcfg, target)
    files = {f["file"] for f in fr}
    assert "samples/answer.md" not in files                    # 평가용 정답 폴더는 열지 않는다
    origin = {f["file"]: f["origin"] for f in fr}
    assert origin["CLAUDE.md"] == "instruction" and origin["schemas/color.schema.json"] == "code"
    assert origin["validate.py"] == "code"
    desc = [f for f in fr if f["kind"] == "description"]
    assert {d["text"] for d in desc} >= {"색 이름. 빈 글은 안 된다", "밝기. light 또는 dark"}
    root = next(d for d in desc if d["pointer"] == "/")
    assert all(d["parent"] == root["id"] for d in desc if d is not root)   # 속성 설명은 스키마 설명 아래


def test_sections_group_lines_under_nearest_heading(gcfg, target):
    fr = collect_fragments(gcfg, target)
    secs = {s["sec"]: s for s in sections(fr)}
    assert set(secs) == {"CLAUDE.md:2", "docs/changes.md:2"}  # 줄 없는 제목(# 도구)은 절이 아니다. 코드 쪽 글은 넣지 않는다
    assert secs["CLAUDE.md:2"]["lines"] == ["CLAUDE.md:3", "CLAUDE.md:4", "CLAUDE.md:5"]
    assert secs["CLAUDE.md:2"]["where"] == "CLAUDE.md › 도구 › 원칙"
    assert secs["docs/changes.md:2"]["lines"] == ["docs/changes.md:3", "docs/changes.md:4", "docs/changes.md:8",
                                                   "docs/changes.md:10", "docs/changes.md:12"]


def test_mask_stage():
    assert mask_stage("(5단계: 실행 직후다) 〔변경 C30〕", [r"\d+\s*단계"]) == ("(〔단계〕: 실행 직후다) ", 1)
    assert mask_stage("C12. 구현 순서", [])[0] == "구현 순서"


def test_stage_compare():
    by = {"a.md:2": {"text": "2단계 검증기"}, "a.md:3": {"text": "2단계 다시"}, "b.md:2": {"text": "4단계 실행기"},
          "b.md:3": {"text": "단계 없음"}}
    secs = {"a.md:1": {"sec": "a.md:1", "lines": ["a.md:2", "a.md:3"]}, "b.md:1": {"sec": "b.md:1", "lines": ["b.md:2"]},
            "c.md:1": {"sec": "c.md:1", "lines": ["b.md:3"]}}
    cmp = stage_compare([{"part": "p1", "secs": ["a.md:1", "b.md:1"]}, {"part": "p2", "secs": ["c.md:1"]}], secs, by)
    assert cmp["stages"] == ["2단계", "4단계", "표시 없음"]
    assert cmp["rows"][0]["counts"] == {"2단계": 1, "4단계": 1} and cmp["rows"][0]["top_share"] == 0.5


def _infer_reply(p):
    assert p["task"] == "infer"
    return {"summary": "색 이름과 밝기를 검사하는 도구다.", "user_does": ["색을 고른다"],
            "intents": [{"id": "X", "area": "색", "text": "색 이름은 비어 있으면 안 된다", "quote": "q"}, {"text": ""}],
            "evidence": [{"sec": "CLAUDE.md:2", "why": "줄 표기 규칙"}, {"sec": "없는 절", "why": "버려야 함"}], "unsure": []}


def test_infer_and_confirm(gcfg, target, fake, tmp_path):
    understanding_path(gcfg).unlink()
    f = fake({"guide_classify": [_infer_reply]})
    u = infer_only(gcfg, target)
    assert u["summary"] and not u["confirmed"] and [e["sec"] for e in u["evidence"]] == ["CLAUDE.md:2"]
    assert [x["id"] for x in u["intents"]] == ["I1"] and u["user_does"] == ["색을 고른다"]   # 번호는 다시 매기고 빈 의도는 버림
    assert "프로그램이 지켜야 할 것" in write_understanding_md(tmp_path / "u0.md", u)
    sent = f.sent["guide_classify"][0]
    assert '"task": "infer"' in sent and '"where": "CLAUDE.md' not in sent   # 위치에 파일 경로를 넣지 않는다
    assert "changes.md" not in sent                               # 유추에는 변경 기록을 보내지 않는다
    assert "〔변경 C1〕" not in sent                               # 변경 번호는 지워서 보낸다
    assert "확인 전" in write_understanding_md(tmp_path / "u.md", u)
    u = confirm_understanding(gcfg, "밝기는 두 가지뿐")
    assert u["confirmed"] and u["fix"] == "밝기는 두 가지뿐"
    assert infer_only(gcfg, target)["confirmed"]                  # 같은 글로 확인받은 유추는 다시 부르지 않는다
    assert len(f.sent["guide_classify"]) == 1
    understanding_path(gcfg).unlink()
    with pytest.raises(Unconfirmed):
        confirm_understanding(gcfg)                               # 유추가 없으면 확인할 수 없다


def test_design_auto_check_loop(gcfg, target, fake, tmp_path):
    design_path(gcfg).unlink()
    gcfg["guide"]["phase_groups"] = []
    secs = intent_units(json.loads(understanding_path(gcfg).read_text()))
    ids = [s["sec"] for s in secs]
    tree = {"groups": [{"id": "x", "name": "색 데이터", "does": "색을 정한다",
                        "subs": [{"id": "x1", "name": "색 형식", "what": "이름과 밝기"}, {"id": "x2", "name": "시간 제한", "what": "멈춘다"}]},
                       {"id": "y", "name": "보기", "does": "보여 준다", "subs": [{"id": "y1", "name": "표", "what": "표로"}]}]}
    cmp = lambda p: {"intents": [{"sec": s["sec"], "subs": ["d1.1", "d2.1"] if s["sec"] == ids[0] else [], "suggest": "remove", "why": "w"}
                                 for s in p["intents"]]}
    gap = {"subs": [{"id": "d1.2", "suggest": "add_spec", "why": "몇 초인가?"}]}
    def check(p):                                  # 의도의 remove에는 반대, 소분류의 add_spec에는 동의하고 질문을 만듦
        return {"checks": [{"key": x["key"], "agree": not x["key"].startswith("I") or x["suggest"] == "add_design", "why": "근거 문장이 있음",
                            "question": {"text": "제한은 몇 초인가?", "known": "", "options": ["2초", "5초"]}} for x in p["proposals"]]}
    revise = lambda p: {"items": [{"key": x["key"], "suggest": "add_design", "why": "규칙이 맞다"} for x in p["items"]]}
    ext = lambda p: {"add": [{"group": "d1", "name": "놓친 것", "what": "w", "secs": [x["sec"] for x in p["intents"]]}]}
    files = lambda p: {"subs": [{"id": "d1.1", "files": ["validate.py", "없는.py"], "why": "w"}, {"id": "d1.3", "files": ["validate.py"], "why": "w"}]}
    f = fake({"guide_design": [tree, ext], "guide_compare": [cmp, gap, revise],
              "guide_design_check": [check, check, check, files,
                                     {"files": [{"path": "schemas/color.schema.json", "subs": ["d1.1", "d9.9"], "why": "색의 모양"}]}]})
    d = run_auto(gcfg, target)
    assert d["sections"][ids[0]]["subs"] == ["d1.1", "d2.1"]                     # 여러 소분류에 연결
    c = d["checks"][ids[1]]
    assert c["status"] == "agreed" and len(c["rounds"]) == 2 and c["rounds"][0]["revise"]["suggest"] == "add_design"
    assert d["sections"][ids[1]]["subs"] == ["d1.3"] and d["added"] == ["d1.3"]  # 점검을 거쳐 설계에 더함
    assert [q["key"] for q in d["questions"]] == ["d1.2"] and d["questions"][0]["options"] == ["2초", "5초"]
    assert "intents" in json.loads(f.sent["guide_design_check"][0]) or "intents" in json.loads(f.sent["guide_design_check"][1])
    assert "docs" not in json.loads(f.sent["guide_design"][0])            # 〔변경 C26〕 설계는 의도만 보고 세운다
    assert "changes.md" not in "".join(f.sent["guide_compare"])           # 대상의 문서를 보내지 않는다
    got, parts = design_sections(gcfg, d, secs)
    assert [s["sec"] for s in got] == ids and [p["part"] for p in parts] == ["d1"]  # 코드가 있는 소분류의 절만, 대분류 묶음
    assert d["files"]["d1.1"]["files"] == ["validate.py", "schemas/color.schema.json"] and d["files"]["d2.1"]["files"] == []   # 대상에 없는 파일은 버림
    left = json.loads(f.sent["guide_design_check"][4])                    # 〔변경 C27〕 연결되지 않은 파일만 다시 묻고, 의도가 있는 소분류만 후보로 준다
    assert left["task"] == "files_left" and [x["path"] for x in left["files"]] == ["schemas/color.schema.json"]
    assert {s["id"] for s in left["subs"]} == {"d1.1", "d1.3", "d2.1"} and d["files_left"] == {}
    decide(gcfg, ["d1.2=skip"])
    with pytest.raises(ValueError):
        decide(gcfg, [f"{ids[0]}=remove"])                    # 설계에 연결된 의도는 나눔 대상이 아님
    d = accept_design(gcfg, target)
    assert d["questions"] == []                               # 사람이 답한 질문은 빠짐
    md = write_design_md(tmp_path / "d.md", d)
    assert "연결되지 않은 파일" not in md
    assert "## 사람이 볼 질문" in md and "| 사람 (1회) |" in md and "(설계에 더함)" in md


def test_left_file_is_recorded_when_no_part_fits(gcfg, target, fake, tmp_path):
    """〔변경 C27〕 다시 물어도 맞는 소분류가 없으면 이유와 함께 남긴다. 응답이 없어도 조용히 빠지지 않는다."""
    from agent.design import link_left_files, load_design
    from agent.guide import Calls
    for reply, why in (({"files": [{"path": "schemas/color.schema.json", "subs": [], "why": "맞는 의도가 없음"}]}, "맞는 의도가 없음"),
                       ({"files": []}, "연결할 기능을 찾는 응답이 없음")):
        d = load_design(gcfg)
        fake({"guide_design_check": [reply]})
        link_left_files(gcfg, d, target, Calls(tmp_path / f"c{len(why)}.json"), [])
        assert d["files_left"] == {"schemas/color.schema.json": why}
        assert d["files"]["d1.1"]["files"] == ["validate.py"]
        assert "schemas/color.schema.json`: " + why in write_design_md(tmp_path / "d.md", {**d, "checks": {}})
