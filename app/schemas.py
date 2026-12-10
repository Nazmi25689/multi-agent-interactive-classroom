"""共享数据结构：发言者、课堂环节、单轮发言。"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class Speaker(str, Enum):
    """课堂中的发言者。USER 为真人学生，其余为 AI 角色。"""

    ORCHESTRATOR = "ORCHESTRATOR"
    LECTURER = "LECTURER"
    QUESTIONER = "QUESTIONER"
    STUDENT_XUEBA = "STUDENT_XUEBA"
    STUDENT_WEAK = "STUDENT_WEAK"
    STUDENT_SKEPTIC = "STUDENT_SKEPTIC"
    SUMMARIZER = "SUMMARIZER"
    USER = "USER"


class Phase(str, Enum):
    """课堂环节状态，由总控状态机驱动转场。"""

    INTRODUCTION = "INTRODUCTION"
    LECTURE = "LECTURE"
    QUESTION = "QUESTION"
    DISCUSSION = "DISCUSSION"
    SUMMARY = "SUMMARY"
    ENDED = "ENDED"


class AgentTurn(BaseModel):
    """单轮发言记录，用于课堂会话历史与总结输入。

    counted=False 表示该回合不计入阶段预算（如 USER 插话、AI 回应用户、
    话题刷新），保证用户互动不影响课堂推进节奏。

    progress 只在主讲回合有值，用于前端显示「正在讲第几个知识点」，
    例如「知识点 3/18 · 列表索引与切片（第 1/3 部分）」。
    """

    speaker: Speaker
    text: str
    phase: Phase
    sources: list[str] = Field(default_factory=list)
    counted: bool = True
    progress: str | None = None


class Session(BaseModel):
    """课堂会话状态，全程进程内内存态，无外部存储。"""

    id: str
    topic: str
    phase: Phase
    turns: list[AgentTurn]
    user_answers: list[str]


class Summary(BaseModel):
    """下课总结：知识点清单、重难点、高频错题、个人薄弱项。"""

    knowledge_points: list[str]
    key_points: list[str]
    common_mistakes: list[str]
    weak_areas: list[str]
    sources: list[str]


class QuizQuestion(BaseModel):
    """课后小测的一道题。

    kind: choice（单选）/ blank（填空）/ code（写一段代码）。
    answer 为标准答案；options 仅选择题有。
    """

    id: str
    kind: str = "choice"
    question: str
    options: list[str] = Field(default_factory=list)
    answer: str = ""
    explanation: str = ""
    point: str = ""


class Quiz(BaseModel):
    """课后小测：3 道题，覆盖本节知识点。"""

    questions: list[QuizQuestion] = Field(default_factory=list)


class QuizItemResult(BaseModel):
    """单题判分结果。

    point/source 为「错题讲义复习」新增（默认空，兼容缺该字段的旧结果）：
    point 是题目考察的知识点；source 是该知识点在当前会话知识库里匹配到的
    讲义来源（匹配不到为空，前端据此不显示「看讲义」入口）。
    """

    id: str
    correct: bool
    expected: str = ""
    feedback: str = ""
    point: str = ""
    source: str = ""


class QuizResult(BaseModel):
    """整份小测结果：分数 + 每题对错 + 由错题推出的薄弱点。"""

    score: int = 0
    total: int = 0
    items: list[QuizItemResult] = Field(default_factory=list)
    weak_points: list[str] = Field(default_factory=list)
