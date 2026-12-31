"""변경 C26 단위 테스트: 코드에서 이름만 뽑기, ⑨ 평가(구현 문서와 나란히, 참고용)."""
import json

from agent.evaluation import evaluate, write_evaluation_md
from agent.interface import code_names
from tests.conftest import FIX

TARGET = FIX / "mini_target"


def test_code_names_has_names_but_no_rules():
    n = code_names(TARGET, ["schemas/color.schema.json", "validate.py"])
    c = n["schemas/color.schema.json"]
    assert c["fields"] == ["name", "shade"] and c["value_names"]["shade"] == "light | dark"
    text = json.dumps(n, ensure_ascii=False)
    assert "minLength" not in text and "required" not in text and "additionalProperties" not in text
    assert any(f.startswith("main(") for f in n["validate.py"]["functions"])


def test_evaluate_neutral_and_cached(cfg, fake, tmp_path):
    from agent.config import phase_dir
    phase_dir(cfg).mkdir(parents=True, exist_ok=True)
    cfg["evaluation"] = {"docs": ["docs/spec.md"]}
    final = [{"id": "d1.1-a", "group_name": "색", "sub_name": "형식", "text": "밝기는 두 값", "origin": "intent", "status": "확인됨"}]
    f = fake({"evaluator": [{"overview": "o", "same": [{"doc": "밝기", "where": "docs/spec.md:2", "agent": "밝기", "ids": ["d1.1-a", "없는 id"]}],
                             "doc_only": [{"doc": "count는 1 이상", "where": "docs/spec.md:3"}]}]})
    ev = evaluate(cfg, final, {"files": {"d1.1": {"files": ["schemas/color.schema.json"]}}})
    sent = json.loads(f.sent["evaluator"][0])
    assert "docs/spec.md:2:" in sent["docs"]["docs/spec.md"] and sent["scope"] == ["schemas/color.schema.json"]
    assert "code" not in sent                                              # 평가기는 코드를 받지 않는다
    assert ev["same"][0]["ids"] == ["d1.1-a"] and len(ev["doc_only"]) == 1 and ev["differ"] == []
    assert evaluate(cfg, final, {"files": {"d1.1": {"files": ["schemas/color.schema.json"]}}})["sig"] == ev["sig"]   # 같은 입력이면 다시 부르지 않음
    md = write_evaluation_md(tmp_path / "e.md", ev, final)
    assert "정답이 아니다" in md and "## 문서에만 있음 (1개)" in md
