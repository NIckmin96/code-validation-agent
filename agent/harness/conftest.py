"""생성된 검사의 실행 틀: 항목 표시(marker), Hypothesis 설정, 결과 기록.

결과는 RESULTS_PATH(환경 변수)에 JSON으로 쓴다:
{"tests": [{nodeid, file, name, items, cases, kind, outcome, checks, detail, falsifying, longrepr}],
 "collection_errors": [{file, longrepr}]}
"""
import json
import os
import re
import sys
from pathlib import Path

import pytest
from hypothesis import HealthCheck, settings

sys.path.insert(0, str(Path(__file__).parent))
import agent_harness  # noqa: E402

# 속성 검사의 공통 설정.
#   deadline=None      한 입력이 느려도 실패로 보지 않는다 (하위 프로세스를 띄우는 검사가 있다)
#   derandomize=True   같은 검사는 항상 같은 입력을 만든다. 다시 돌렸을 때 결과가 바뀌지 않는다
#   database=None      이전 반례를 파일에 저장하지 않는다. 임시 폴더라 남겨도 쓸 수 없다
settings.register_profile(
    "agent",
    max_examples=int(os.environ.get("HYPOTHESIS_MAX_EXAMPLES", "100")),
    deadline=None, database=None, derandomize=True, print_blob=False,
    suppress_health_check=list(HealthCheck),
)
settings.load_profile("agent")

# pytest가 도는 동안 모았다가 끝날 때 한 번에 쓴다. runner.run_tests가 이 파일을 읽는다.
_results = {"tests": [], "collection_errors": []}


def parse_falsifying(text: str) -> str | None:
    """pytest 실패 글 → Hypothesis가 줄인 반례 호출 글. 예: "test_count_below_one(n=0)"

    Hypothesis 판에 따라 "Falsifying example:" 또는 "Failing test case:"로 시작하고, 줄 앞에 "E   "가 붙는다.
    """
    lines = [re.sub(r"^E {0,7}", "", l) for l in text.splitlines()]
    for i, l in enumerate(lines):
        m = re.match(r"\s*(?:Falsifying example|Failing test case): (.*)", l)
        if not m:
            continue
        out = [m.group(1)]
        # 반례가 여러 줄에 걸쳐 나올 수 있다. 여는 괄호와 닫는 괄호의 수가 같아질 때까지 이어 붙인다.
        depth = out[0].count("(") - out[0].count(")")
        j = i + 1
        while depth > 0 and j < len(lines):
            out.append(lines[j].strip())
            depth += lines[j].count("(") - lines[j].count(")")
            j += 1
        call = " ".join(out).replace("( ", "(").replace(", )", ")")
        return call[:2000]
    return None


# 이름표를 등록한다. 등록하지 않은 이름표는 pytest가 경고하거나 오류로 처리한다.
def pytest_configure(config):
    config.addinivalue_line("markers", "item(*ids): 이 검사가 확인하는 확인 항목 id")
    config.addinivalue_line("markers", "case(*ids): 이 검사가 옮긴 검증 계획의 경우 (<항목 id>#<경우 id>)")


# 검사마다 기록을 비운다. 비우지 않으면 앞 검사의 확인이 다음 검사의 것으로 기록된다.
def pytest_runtest_setup(item):
    agent_harness.current["checks"] = set()
    agent_harness.current["detail"] = None


# 검사 하나의 결과가 정해진 직후 불린다. 통과·실패뿐 아니라 이름표, 확인 종류, 반례를 함께 남긴다.
@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    # 검사 하나에 준비·실행·정리 세 번 불린다. 실행 결과와, 준비 단계에서 멈춘 경우만 남겨 중복을 막는다.
    if rep.when == "call" or (rep.when == "setup" and rep.outcome != "passed"):
        ids = [a for m in item.iter_markers("item") for a in m.args]
        text = str(rep.longrepr) if rep.failed else ""
        falsifying = parse_falsifying(text)
        _results["tests"].append({
            "nodeid": rep.nodeid,
            "file": Path(str(item.fspath)).name,
            "name": item.name,
            "items": ids,
            "cases": [a for m in item.iter_markers("case") for a in m.args],
            # Hypothesis의 @given이 붙은 함수에는 hypothesis 속성이 생긴다. 이것으로 속성 검사와 예시 검사를 구분한다.
            "kind": "property" if getattr(item.obj, "hypothesis", None) is not None else "example",
            "outcome": rep.outcome if rep.when == "call" else "error",
            "checks": sorted(map(list, agent_harness.current["checks"])),
            "detail": agent_harness.current["detail"],
            "falsifying": falsifying,
            "longrepr": text[-4000:],
        })


# 문법 오류나 잘못된 import로 파일을 읽지 못한 경우. 검사가 0개인 이유를 loop가 알 수 있게 남긴다.
def pytest_collectreport(report):
    if report.failed:
        _results["collection_errors"].append({"file": Path(report.nodeid or "?").name,
                                              "longrepr": str(report.longrepr)[-4000:]})


# 모든 검사가 끝난 뒤 결과를 파일로 쓴다. RESULTS_PATH가 없으면(사람이 직접 돌릴 때) 쓰지 않는다.
def pytest_sessionfinish(session, exitstatus):
    path = os.environ.get("RESULTS_PATH")
    if path:
        Path(path).write_text(json.dumps(_results, ensure_ascii=False, indent=1), encoding="utf-8")
