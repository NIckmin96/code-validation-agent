"""사용자용 요약 보고서 〔변경 C23〕: 보고서 작성기 응답 정리, 누락 확인, 저장본 재사용, 보고서 모양."""
from agent.report import write_summary_md, write_user_questions_md
from agent.summary import finalize, payload, summarize


def _row(i, sub, status, text="기대", run="확인됨"):
    return {"id": i, "text": text, "origin": "spec", "reason": "", "source": "docs/spec.md:3", "group": "d1", "group_name": "색 기록",
            "sub": sub, "sub_name": "색 이름", "run": run, "run_evidence": "", "counterexamples": [], "compare": {}, "judge": None,
            "status": status, "why": "판정 이유"}


FINAL = [_row("d1.1-a", "d1.1", "코드 문제", "이름이 빈 글이면 거부한다", run="코드 문제"),
         _row("d1.1-b", "d1.1", "코드 문제", "이름이 숫자면 거부한다", run="코드 문제"),
         _row("d1.1-c", "d1.1", "설계와 다름 (참고)"), _row("d1.1-d", "d1.1", "확인됨")]
JUDGED = {"d1.1": {"items": {}, "extra": [{"behavior": "음수 밝기도 받는다", "verdict": "violation", "reason": "r"},
                                          {"behavior": "x", "verdict": "ok", "reason": "r"}]}}
QS = [{"key": "d1.1-q", "sub": "d1.1", "about": "색 기록 › 색 이름", "question": "name이 공백이면?", "options": ["받는다", "거부한다"],
       "from": "기대 동작 정하기"}]


def test_payload_includes_extra_violations_only():
    pl = payload(FINAL, JUDGED, QS, {"summary": "색 도구"})
    assert [p["id"] for p in pl["problems"]] == ["d1.1-a", "d1.1-b", "d1.1-extra-1"]
    assert [n["id"] for n in pl["notes"]] == ["d1.1-c"]


def test_finalize_fills_missing_and_drops_unknown():
    pl = payload(FINAL, JUDGED, QS, None)
    res = {"conclusion": "대체로 됨",
           "problems": [{"title": "이름 검사가 느슨하다", "what": "w", "impact": "i", "evidence": "e", "ids": ["d1.1-a", "zzz", "d1.1-a"]},
                        {"title": "중복", "ids": ["d1.1-a"]}],
           "notes": [], "questions": []}
    out = finalize(res, pl)
    assert out["problems"][0]["ids"] == ["d1.1-a"]                       # 모르는 id·중복 제거, 빈 묶음은 버림
    assert out["problems"][-1]["missing"] and out["problems"][-1]["ids"] == ["d1.1-b", "d1.1-extra-1"]
    assert out["notes"][0]["ids"] == ["d1.1-c"] and out["notes"][0]["missing"]
    assert out["questions"][0]["question"] == "name이 공백이면?" and out["questions"][0]["missing"]


def test_summarize_reuses_saved(cfg, fake):
    reply = {"conclusion": "이름 검사만 고치면 된다",
             "problems": [{"title": "이름이 비어도 저장된다", "what": "w", "impact": "i", "evidence": "e", "ids": ["d1.1-a", "d1.1-b", "d1.1-extra-1"]}],
             "notes": [{"title": "참고", "what": "w", "ids": ["d1.1-c"]}],
             "questions": [{"key": "d1.1-q", "question": "색 이름이 띄어쓰기뿐이면 받을까요?", "why": "y",
                            "options": [{"choice": "받는다", "means": "m"}]}]}
    f = fake({"report_writer": [reply]})
    a = summarize(cfg, FINAL, JUDGED, QS, {"summary": "색 도구"})
    b = summarize(cfg, FINAL, JUDGED, QS, {"summary": "색 도구"})
    assert len(f.sent["report_writer"]) == 1 and a == b and not a["error"]


def test_summary_markdown(tmp_path, cfg):
    pl = payload(FINAL, JUDGED, QS, None)
    summ = finalize({"conclusion": "c", "problems": [{"title": "이름이 비어도 저장된다", "what": "w", "impact": "i", "evidence": "e",
                                                       "ids": ["d1.1-a", "d1.1-b", "d1.1-extra-1"]}], "notes": [], "questions": []}, pl)
    design = {"groups": [{"id": "d1", "name": "색 기록", "subs": [{"id": "d1.1"}]}, {"id": "d2", "name": "화면", "subs": [{"id": "d2.1"}]}],
              "files": {"d1.1": {"files": ["schemas/color.schema.json"]}}}
    text = write_summary_md(tmp_path / "v.md", cfg, summ, FINAL, QS, design, "2026-12-17 23:00")
    assert "### 1. 이름이 비어도 저장된다" in text and "| 색 기록 |  | 4개 | 고쳐야 할 문제 1 · 질문 1개 · 참고 1건 |" in text
    assert "코드가 없어 검수하지 않은 영역 1개: 화면" in text
    q = write_user_questions_md(tmp_path / "q.md", cfg, summ)
    assert "## Q1. name이 공백이면?" in q and 'answer d1.1-q "받는다"' in q


def test_background_part_and_area_names(tmp_path, cfg):
    """〔변경 C24〕 범위·영역 설명을 보내고, 배경·어떤 부분인가·쉬운 영역 이름을 보고서에 쓴다."""
    design = {"groups": [{"id": "d1", "name": "색 기록", "does": "색을 저장한다", "subs": [{"id": "d1.1", "name": "색 이름", "what": "w"}]},
                         {"id": "d2", "name": "화면", "does": "보여 준다", "subs": [{"id": "d2.1", "name": "표", "what": "w"}]}],
              "files": {"d1.1": {"files": ["a.py"]}}}
    pl = payload(FINAL, JUDGED, QS, {"summary": "색 도구"}, design)
    assert pl["scope"] == {"checked": ["색 기록"], "unchecked": ["화면"], "expectations": 4, "by_run": 1, "by_reading": 0}
    assert pl["parts"] == [{"area": "색 기록", "does": "색을 저장한다", "subs": [{"name": "색 이름", "what": "w"}]}]
    summ = finalize({"background": {"program": "P", "scope": "S", "method": "M"},
                     "areas": [{"area": "색 기록", "name": "색 저장", "does": "고른 색을 파일에 남긴다"}, {"area": "모름", "name": "x"}],
                     "conclusion": "c",
                     "problems": [{"title": "t", "part": "색을 남기는 부분", "what": "w", "impact": "i", "evidence": "e",
                                   "ids": ["d1.1-a", "d1.1-b", "d1.1-extra-1"]}],
                     "notes": [], "questions": [{"key": "d1.1-q", "part": "색 이름을 받는 부분", "question": "q", "why": "y",
                                                 "options": [{"choice": "받는다", "means": "m"}]}]}, pl)
    assert list(summ["areas"]) == ["색 기록"]
    text = write_summary_md(tmp_path / "v.md", cfg, summ, FINAL, QS, design, "t")
    assert "- **검수한 프로그램**: P" in text and "- 어떤 부분인가: 색을 남기는 부분" in text
    assert "| 색 저장 | 고른 색을 파일에 남긴다 | 4개 |" in text
    q = write_user_questions_md(tmp_path / "q.md", cfg, summ)
    assert "- 어떤 부분인가: 색 이름을 받는 부분" in q and "- 영역:" not in q


def test_unchecked_files_and_actual_behavior(tmp_path, cfg):
    """〔변경 C27〕 검수하지 않은 파일은 보고서에 이름과 이유가 나오고, 참고 사항에는 코드가 실제로 한 동작을 보낸다."""
    design = {"groups": [{"id": "d1", "name": "색 기록", "does": "", "subs": [{"id": "d1.1", "name": "색 이름"}, {"id": "d1.2", "name": "뺌"}]}],
              "files": {"d1.1": {"files": ["a.json"]}, "d1.2": {"files": ["c.json"]}}, "files_left": {"b.json": "맞는 의도가 없음"},
              "scope_files": [{"path": p, "about": f"{p} 설명"} for p in ("a.json", "b.json", "c.json")]}
    ce = {"input": "{}", "expected": "거부", "actual": "받음"}
    final = [_row("d1.1-c", "d1.1", "설계와 다름 (참고)") | {"counterexamples": [ce]},
             _row("d1.1-n", "d1.1", "설계와 다름 (참고)") | {"compare": {"note": "빈 글도 받는다"}},
             _row("d1.1-q", "d1.1", "판단 불가 (질문)"), _row("d1.2-x", "d1.2", "코드에서 온 기대 (제외)")]
    pl = payload(final, {}, [], None, design)
    assert [f["about"] for f in pl["scope"]["unchecked_files"]] == ["b.json 설명", "c.json 설명"]    # 뺀 기대만 있는 파일도 검수하지 않은 것
    assert "실제 받음" in pl["notes"][0]["actual"] and pl["notes"][1]["actual"] == "코드 읽기: 빈 글도 받는다"
    text = write_summary_md(tmp_path / "v.md", cfg, finalize({}, pl), final, [], design, "t")
    assert "검수하지 않은 파일 2개" in text and "`b.json`: 맞는 의도가 없음" in text
    assert "확인됨 0개" in text and "질문이라 결론을 내지 않은 기대 동작 1개" in text and "검사에서 뺀 기대 동작 1개" in text
