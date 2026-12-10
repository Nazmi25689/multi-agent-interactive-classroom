"""Agent 人设与阶段发言规则测试。"""

from app.agents import Agents
from app.schemas import Phase, Speaker


def test_allowed_speakers_by_phase(agents):
    # USER 在 SUMMARY、ENDED 之外都能发言（插话）
    assert Speaker.USER in agents.ALLOWED_BY_PHASE[Phase.LECTURE]
    assert Speaker.LECTURER in agents.ALLOWED_BY_PHASE[Phase.LECTURE]
    assert Speaker.USER in agents.ALLOWED_BY_PHASE[Phase.INTRODUCTION]
    assert Speaker.USER in agents.ALLOWED_BY_PHASE[Phase.QUESTION]
    assert Speaker.USER not in agents.ALLOWED_BY_PHASE[Phase.SUMMARY]
    assert Speaker.USER not in agents.ALLOWED_BY_PHASE[Phase.ENDED]
    assert Speaker.STUDENT_WEAK in agents.ALLOWED_BY_PHASE[Phase.DISCUSSION]
    assert Speaker.SUMMARIZER in agents.ALLOWED_BY_PHASE[Phase.SUMMARY]
