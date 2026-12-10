"""测试 fixtures：提供知识库、Agents、Orchestrator 与 FakeOrchestrator 实例。"""

import sys
from pathlib import Path

import pytest

# 将 backend 根目录加入模块搜索路径，使 app 包可被导入
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agents import Agents
from app.knowledge import KnowledgeBase
from app.llm import LLMClient
from app.orchestrator import Orchestrator
from app.schemas import (
    AgentTurn,
    Phase,
    Quiz,
    QuizItemResult,
    QuizQuestion,
    QuizResult,
    Session,
    Speaker,
    Summary,
)


class FakeLLM(LLMClient):
    """脚本化的 Fake LLM，按顺序返回预设 JSON，不联网。"""

    def __init__(self) -> None:
        super().__init__(base_url="http://fake.local", api_key="fake", model="fake")
        self.responses: list[dict] = []
        self.index: int = 0

    def chat_json(self, system: str, messages: list[dict]) -> dict:
        if self.index >= len(self.responses):
            raise AssertionError(f"FakeLLM 脚本耗尽：index={self.index}")
        result = self.responses[self.index]
        self.index += 1
        return result


class RecordingLLM(LLMClient):
    """记录每次调用的 system/messages，返回固定 JSON，不联网。

    用来断言「上下文到底有没有被塞进 prompt」——这类回归光看输出文本看不出来。
    """

    def __init__(self, text: str = "这句话只用来占位，验证上下文拼接。") -> None:
        super().__init__(base_url="http://fake.local", api_key="fake", model="fake")
        self.calls: list[tuple[str, list[dict]]] = []
        self._text = text

    def chat_json(self, system: str, messages: list[dict]) -> dict:
        self.calls.append((system, messages))
        return {"text": self._text, "sources": []}

    @property
    def last_system(self) -> str:
        return self.calls[-1][0] if self.calls else ""

    @property
    def last_user_message(self) -> str:
        if not self.calls:
            return ""
        messages = self.calls[-1][1]
        return messages[-1]["content"] if messages else ""


@pytest.fixture
def kb() -> KnowledgeBase:
    """加载 lists_and_loops.md 的知识库实例。"""
    kb_path = (
        Path(__file__).resolve().parent.parent
        / "data"
        / "knowledge"
        / "lists_and_loops.md"
    )
    return KnowledgeBase(kb_path)


@pytest.fixture
def agents() -> Agents:
    """提供 Agents 实例，供人设与阶段发言规则测试使用。"""
    return Agents()


@pytest.fixture
def orchestrator(kb, agents):
    """提供 Orchestrator 实例，内置 FakeLLM，供状态机测试使用。"""
    fake_llm = FakeLLM()
    return Orchestrator(fake_llm, kb, agents)


@pytest.fixture
def recording_llm() -> RecordingLLM:
    """提供记录 prompt 的 Fake LLM。"""
    return RecordingLLM()


@pytest.fixture
def recording_orchestrator(kb, agents, recording_llm):
    """提供 Orchestrator 实例，可断言每回合 prompt 里到底写了什么。"""
    return Orchestrator(recording_llm, kb, agents)


class _FakeChunk:
    """最小化的知识块，供来源接口测试使用。"""

    def __init__(self, source: str, text: str, difficulty: str = "中等") -> None:
        self.source = source
        self.text = text
        self.difficulty = difficulty
        self.id = source


class _FakeKb:
    def __init__(self) -> None:
        self._chunks = [
            _FakeChunk(
                "python/列表创建",
                "列表用方括号创建，元素之间有逗号。\n\n```python\nfruits = ['a', 'b']\n```",
            )
        ]

    def all_chunks(self) -> list[_FakeChunk]:
        return list(self._chunks)


class FakeOrchestrator:
    """脚本化的 Fake Orchestrator，返回固定 Session/AgentTurn/Summary，不联网。"""

    def __init__(self) -> None:
        self._session = Session(
            id="fake-session",
            topic="列表与循环",
            phase=Phase.INTRODUCTION,
            turns=[],
            user_answers=[],
        )

    def start(self, topic: str) -> Session:
        return Session(
            id="fake-session",
            topic=topic,
            phase=Phase.INTRODUCTION,
            turns=[],
            user_answers=[],
        )

    def next_turn(
        self, session: Session, user_input: str | None = None
    ) -> AgentTurn | None:
        # 与真实 Orchestrator 一致：ENDED 之后不再产出回合
        if session.phase == Phase.ENDED:
            return None
        turn = AgentTurn(
            speaker=Speaker.LECTURER,
            text="列表是有序的可变序列，支持索引、切片和追加操作。",
            phase=Phase.LECTURE,
            sources=["python/列表创建"],
        )
        session.turns.append(turn)
        return turn

    def finish(
        self, session: Session, quiz_result: QuizResult | None = None
    ) -> Summary:
        common_mistakes = ["索引越界"]
        weak_areas = ["嵌套循环"]
        if quiz_result is not None:
            for point in quiz_result.weak_points:
                if point not in common_mistakes:
                    common_mistakes.append(point)
                if point not in weak_areas:
                    weak_areas.append(point)
        return Summary(
            knowledge_points=["列表创建", "for 遍历"],
            key_points=["range 用法"],
            common_mistakes=common_mistakes,
            weak_areas=weak_areas,
            sources=["python/列表创建"],
        )

    def explain_more(self, session: Session) -> AgentTurn:
        """固定返回一条「补充讲解」回合，不推进进度。"""
        turn = AgentTurn(
            speaker=Speaker.LECTURER,
            text="换个说法：索引就是盒子的编号，-1 表示从右边数第一个。",
            phase=session.phase,
            sources=["python/列表创建"],
            counted=False,
            progress="补充讲解 · 列表创建",
        )
        session.turns.append(turn)
        return turn

    def kb_for(self, session: Session) -> "_FakeKb":
        return _FakeKb()

    def make_quiz(self, session: Session) -> Quiz:
        """固定两题，供接口层测试用。"""
        return Quiz(
            questions=[
                QuizQuestion(
                    id="q1",
                    kind="choice",
                    question="负索引 -1 指向哪个元素？",
                    options=["A. 第一个", "B. 最后一个", "C. 报错", "D. 随机"],
                    answer="B",
                    point="列表索引与切片",
                ),
                QuizQuestion(
                    id="q2",
                    kind="blank",
                    question="range(3) 会生成哪些数字？",
                    answer="0,1,2",
                    point="range 函数",
                ),
            ]
        )

    def grade_quiz(
        self, session: Session, quiz: Quiz, answers: list[str]
    ) -> QuizResult:
        """极简判分：选择题比首字母，填空题看是否含关键词。"""
        items: list[QuizItemResult] = []
        weak_points: list[str] = []
        score = 0
        for index, question in enumerate(quiz.questions):
            given = (answers[index] if index < len(answers) else "").strip()
            if question.kind == "choice":
                correct = given.upper().startswith(question.answer)
            else:
                correct = bool(given) and given.replace(" ", "") == question.answer.replace(
                    " ", ""
                )
            if correct:
                score += 1
            elif question.point:
                weak_points.append(question.point)
            items.append(
                QuizItemResult(
                    id=question.id,
                    correct=correct,
                    expected=question.answer,
                    feedback="答对了。" if correct else "再看一眼讲义。",
                )
            )
        return QuizResult(
            score=score,
            total=len(quiz.questions),
            items=items,
            weak_points=weak_points,
        )


@pytest.fixture
def fake_orchestrator() -> FakeOrchestrator:
    """提供 FakeOrchestrator 实例，供 API 测试使用（不联网）。"""
    return FakeOrchestrator()
