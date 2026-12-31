"""에이전트 단위 테스트 공용: fixtures/의 작은 예제 대상과 가짜 LLM."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent import llm  # noqa: E402
from agent.leakcheck import make_guard  # noqa: E402

FIX = ROOT / "fixtures"


# 테스트마다 새 설정을 만든다. 결과와 로그는 pytest의 임시 폴더에 쓰므로 저장소를 바꾸지 않는다.
@pytest.fixture
def cfg(tmp_path):
    c = {
        "phase": "T",
        "target_dir": str(FIX / "mini_target"),
        "spec_examples_dir": str(FIX / "spec_examples"),
        "reports_dir": str(tmp_path / "reports"),
        "logs_dir": str(tmp_path / "logs"),
        "python": sys.executable,
        "schemas": ["color", "swatch"],
        "spec_docs": ["docs/spec.md"],
        "llm": {"max_tokens": 1000,
                "models": {r: "fake" for r in ("spec", "test_writer", "triage", "example",
                                               "guide_classify", "guide_design", "guide_compare", "guide_design_check", "spec_conflict", "code_compare", "diff_judge", "report_writer", "report_chat", "evaluator")},
                "outputs": {"spec": "json", "test_writer": "python", "triage": "json", "example": "json",
                            "guide_classify": "json", "guide_design": "json", "guide_compare": "json", "guide_design_check": "json", "spec_conflict": "json", "code_compare": "json", "diff_judge": "json", "report_writer": "json", "report_chat": "json", "evaluator": "json"},
                "blind_roles": ["test_writer", "triage", "example", "guide_classify", "guide_design", "guide_compare", "guide_design_check", "spec_conflict"]},
        "budget": {"max_llm_calls": 30, "max_rewrites": 2, "max_supplements": 1, "max_triage_per_round": 10},
        "run": {"timeout_sec": 120, "hypothesis_max_examples": 30, "validate_timeout_sec": 30},
        "workers": 2,
    }
    gen = tmp_path / "reports" / "T" / "generated_examples"   # 〔변경 C26〕 검사의 출발 예시는 에이전트가 만든 것만 쓴다. 단위 테스트는 미리 넣어 둠
    gen.mkdir(parents=True)
    for f in (FIX / "spec_examples").glob("*.json"):
        (gen / f.name).write_bytes(f.read_bytes())
    return c


# 진짜 모델 대신 쓰는 가짜 호출. API 키와 비용 없이 루프와 규칙을 시험한다.
class FakeLLM:
    """역할마다 준비한 응답을 차례로 돌려준다. 받은 사용자 메시지는 sent[role]에 남는다."""

    ROLE_OF = {"명세 분석기": "spec", "검사 작성기": "test_writer", "분류기": "triage",
               "예시 작성기": "example", "대분류기": "guide_classify", "설계자": "guide_design", "설계 대조기": "guide_compare", "설계 대조 점검기": "guide_design_check",
               "명세 어긋남 점검기": "spec_conflict", "코드 비교기": "code_compare", "차이 판정기": "diff_judge", "보고서 작성기": "report_writer", "보고서 대화기": "report_chat", "평가기": "evaluator"}

    def __init__(self, scripts: dict):
        self.scripts = {k: list(v) for k, v in scripts.items()}
        self.sent = {}

    # llm.configure의 backend와 같은 모양이다. 시스템 프롬프트의 첫 줄(역할 이름)로 누구를 부른 것인지 알아낸다.
    def __call__(self, model, system, user, max_tokens):
        first = system.splitlines()[0]
        role = next(r for k, r in sorted(self.ROLE_OF.items(), key=lambda kv: -len(kv[0])) if k in first)  # 긴 이름부터 (대분류기 ⊃ 분류기)
        self.sent.setdefault(role, []).append(user)
        reply = self.scripts[role].pop(0)
        # 받은 입력에 따라 답을 바꿔야 하는 테스트는 응답 대신 함수를 넣는다.
        if callable(reply):
            reply = reply(json.loads(user.split("\n\n[이전 응답의 형식 오류]")[0]))
        if isinstance(reply, (dict, list)):
            reply = "```json\n" + json.dumps(reply, ensure_ascii=False) + "\n```"
        return reply, {"fake": True}


# 사용법: fake({"triage": [응답1, 응답2]}) → 분류기를 부를 때마다 차례로 돌려준다.
@pytest.fixture
def fake(cfg):
    def make(scripts, guard=True):
        f = FakeLLM(scripts)
        llm.configure(cfg, backend=f, guard=make_guard(cfg) if guard else None)
        return f
    return make


# 검사 작성기의 응답처럼 코드 블록으로 감싼다.
def py(code: str) -> str:
    return "```python\n" + code + "\n```"
