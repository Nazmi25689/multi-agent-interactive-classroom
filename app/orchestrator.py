"""课堂总控状态机：编排多 Agent 按阶段发言。

这是整个项目的核心。Orchestrator 不直接调用 LLM 的流式接口，
而是通过 LLMClient.chat_json 获取结构化 JSON 输出，
再按阶段预算与发言人规则推进课堂。

LECTURE 阶段按知识块难度自适应拆细：简单=1 段、中等=2 段、困难=3 段，
越难的知识点自然拆得越细。
DISCUSSION 阶段多轮讨论，每 REFRESH_EVERY 个学生回合后由 QUESTIONER 刷新话题，
让讨论一直有新料。
每条发言经 _constrain_text 兜底，自然语言句数截断到 3 句、代码块保留，保证短消息。

用户输入响应：user_input 非空时先追加 USER 回合（counted=False），再按当前阶段
选回应者生成 AI 回应回合（counted=False），不计入任何阶段预算，phase 不变。
阶段预算只数 counted=True 的回合。
"""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass, field
from uuid import uuid4

from app.agents import Agents
from app.knowledge import Chunk, KnowledgeBase
from app.llm import LLMClient, LLMError
from app.topics import strip_fenced_code, topic_allows_code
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


# 阶段固定顺序
PHASE_ORDER: list[Phase] = [
    Phase.INTRODUCTION,
    Phase.LECTURE,
    Phase.QUESTION,
    Phase.DISCUSSION,
    Phase.SUMMARY,
    Phase.ENDED,
]

# 每阶段发言次数预算（LECTURE 与 DISCUSSION 为动态预算，见 _advance_if_budget_reached）
PHASE_BUDGET: dict[Phase, int] = {
    Phase.INTRODUCTION: 1,
    Phase.LECTURE: 2,    # 动态覆盖：实际 = len(_lecture_plan)
    Phase.QUESTION: 1,
    Phase.DISCUSSION: 3,  # 动态覆盖：实际 = _discussion_rounds
    Phase.SUMMARY: 1,
    Phase.ENDED: 0,
}

# 每阶段发言人（DISCUSSION 内学生轮流，QUESTIONER 负责话题刷新）
PHASE_SPEAKERS: dict[Phase, list[Speaker]] = {
    Phase.INTRODUCTION: [Speaker.ORCHESTRATOR],
    Phase.LECTURE: [Speaker.LECTURER],
    Phase.QUESTION: [Speaker.QUESTIONER],
    Phase.DISCUSSION: [
        Speaker.STUDENT_XUEBA,
        Speaker.STUDENT_WEAK,
        Speaker.STUDENT_SKEPTIC,
    ],
    Phase.SUMMARY: [Speaker.SUMMARIZER],
}

# 讨论阶段学生发言总轮数；RANDOM_DISCUSSION=True 时随机 16~32（录制视频建议固定值）
DISCUSSION_ROUNDS = 16
RANDOM_DISCUSSION = False

# 难度到讲解段数映射：越难拆得越细
DIFFICULTY_PARTS: dict[str, int] = {"简单": 1, "中等": 2, "困难": 3}

# 讲解总段数上限（0 = 不限制，讲完所有知识块）。
# 9 个知识块按难度拆分约 18 段，完整跑一遍约需 2 分钟纯讲解；
# 演示时间紧时用环境变量 LECTURE_MAX_SEGMENTS=10 之类收敛（按整块截断，不会切断某一块）。
MAX_LECTURE_SEGMENTS = int(os.environ.get("LECTURE_MAX_SEGMENTS", "0") or "0")

# 每多少个学生回合后刷新一次话题
REFRESH_EVERY = 4

# 每条发言自然语言句数上限（代码块不计入）
_logger = logging.getLogger("classroom.orchestrator")

MAX_SENTENCES = 3

# 角色显示名：拼上下文摘要时用，和前端气泡上的称呼保持一致
_SPEAKER_LABEL: dict[Speaker, str] = {
    Speaker.ORCHESTRATOR: "总控",
    Speaker.LECTURER: "主讲老师",
    Speaker.QUESTIONER: "提问老师",
    Speaker.STUDENT_XUEBA: "学霸同学",
    Speaker.STUDENT_WEAK: "基础薄弱同学",
    Speaker.STUDENT_SKEPTIC: "质疑同学",
    Speaker.SUMMARIZER: "课堂总结",
    Speaker.USER: "我",
}


def _chunk_title(chunk: Chunk) -> str:
    """知识块标题：source 形如 python/列表索引与切片，取最后一段。"""
    return chunk.source.rsplit("/", 1)[-1]


def _compress_covered(text: str, limit: int = 100) -> str:
    """把一段讲解压成一句「已讲要点」，用于给下一段做去重上下文。

    去掉代码块（代码重复不代表内容重复，且占字数），合并换行，
    截到 limit 字以内。
    """
    if not text:
        return ""
    body = re.sub(r"```[\s\S]*?```", " ", text)
    body = re.sub(r"\s+", " ", body).strip()
    if not body:
        return ""
    return body if len(body) <= limit else body[:limit].rstrip() + "…"


def _answer_key(text: str) -> str:
    """把答案归一化成可比较的形式：小写、去空白、去常见标点。"""
    lowered = (text or "").lower()
    lowered = re.sub(r"\s+", "", lowered)
    return re.sub(r"[，。、；：！？,.;:!?'\"`（）()\[\]{}]", "", lowered)


def _choice_letter(text: str) -> str:
    """从「B」「B. 列表索引」「b)」里取出选项字母。"""
    lowered = (text or "").strip().lower()
    for char in lowered:
        if char in "abcd":
            return char
    return lowered[:1]


def _answers_match(question: "QuizQuestion", given: str) -> bool:
    """模型判分不可用时的兜底比对，避免整份小测因为一次调用失败而全判错。

    选择题比选项字母；填空题与代码题做宽松的互相包含判断
    （意思对就算对，不要求和标准答案逐字一致）。
    """
    expected = (question.answer or "").strip()
    text = (given or "").strip()
    if not expected or not text:
        return False
    if question.kind == "choice":
        return _choice_letter(expected) == _choice_letter(text)
    left, right = _answer_key(expected), _answer_key(text)
    if not left or not right:
        return False
    return left in right or right in left


@dataclass
class _LessonState:
    """一节课的编排状态，按 session.id 隔离。

    这些字段原先挂在 Orchestrator 实例上：第二个标签页点「开始上课」时，
    start() 会把第一个标签页的讲解游标和讨论计数一起清掉，两节课互相踩。
    改成按会话存之后，多个会话各推进各的，互不影响。
    """

    plan: list[tuple[Chunk, int, int]] = field(default_factory=list)
    cursor: int = 0
    since_refresh: int = 0
    rounds: int = DISCUSSION_ROUNDS
    # 每个知识块已经讲过的要点（chunk.id -> 每段的压缩摘要）。
    # 同一块拆成多段讲时，把它拼进下一段的 prompt，避免第 2、3 段从头复读。
    covered: dict[str, list[str]] = field(default_factory=dict)



# 讨论阶段学生发言人集合
_STUDENT_SPEAKERS: frozenset[Speaker] = frozenset(
    {Speaker.STUDENT_XUEBA, Speaker.STUDENT_WEAK, Speaker.STUDENT_SKEPTIC}
)

# 用户输入时的回应者映射
_USER_RESPONDER: dict[Phase, Speaker] = {
    Phase.INTRODUCTION: Speaker.ORCHESTRATOR,
    Phase.LECTURE: Speaker.LECTURER,
    Phase.QUESTION: Speaker.QUESTIONER,
}

# 通用 system 提示：要求只输出 JSON 对象
_SYSTEM_JSON = "你必须只输出一个 JSON 对象，不要输出任何解释文字或 markdown 代码块。"

# 开场 system 提示：只讲纪律，不写任何具体课程名（写进去模型会照抄示例）
_SYSTEM_ORCHESTRATOR = (
    "你是课堂总控，负责开场导入。开场白必须明确点出用户消息里给出的课程主题，"
    "禁止自由发挥、禁止把主题换成别的课程、禁止跑题到其他内容。"
    "开场白严格 2~3 句以内，禁止大段输出。"
    '你必须只输出一个 JSON 对象，字段为 {"text": "开场白", "sources": []}。'
)

# 收尾 system 提示
_SYSTEM_SUMMARIZER = (
    "你是课堂总结老师，负责下课收尾。"
    "你只说 2~3 句收尾话（例如「这节课就到这里，重点我整理在下面的总结里」），"
    "知识点清单由系统另外生成，禁止在这里罗列知识点、禁止输出列表。"
    '你必须只输出一个 JSON 对象，字段为 {"text": "收尾语", "sources": []}。'
)

# 收尾语兜底：模型没返回 text 时用它，保证气泡不空
_SUMMARY_LEAD = "这节课就到这里啦，知识点、易错点和讲义的出处都整理在下面的课堂总结里了。"


class Orchestrator:
    """课堂总控状态机：调度各 Agent 按阶段发言。"""

    def __init__(self, llm: LLMClient, kb: KnowledgeBase, agents: Agents) -> None:
        self.llm = llm
        # 默认知识库；某节课要用别的讲义时用 set_kb() 单独挂，互不影响
        self.kb = kb
        self.agents = agents
        # 每节课一份编排状态，key = session.id（见 _LessonState 注释）
        self._states: dict[str, _LessonState] = {}
        # 每节课自己的知识库，key = session.id（AI 备课 / 用户材料课用）
        self._kbs: dict[str, KnowledgeBase] = {}

    def set_kb(self, session_id: str, kb: KnowledgeBase) -> None:
        """给某一节课挂一份独立知识库（关键词生成的课、用户上传材料的课）。"""
        self._kbs[session_id] = kb

    def kb_for(self, session: Session) -> KnowledgeBase:
        """取这节课用的知识库：先看是否单独挂过，否则用默认讲义。"""
        return self._kbs.get(session.id, self.kb)

    def export_state(self, session: Session) -> dict:
        """把一节课的编排状态导出成可 JSON 化的 dict（落盘用）。

        plan 里的 Chunk 只存 id，恢复时按 id 从这节课的知识库里找回来——
        讲义文本本身也随会话一起落盘，所以重启后能原样重建。
        """
        state = self._state(session)
        return {
            "cursor": state.cursor,
            "since_refresh": state.since_refresh,
            "rounds": state.rounds,
            "covered": {k: list(v) for k, v in state.covered.items()},
            "plan": [[chunk.id, part_index, part_total] for chunk, part_index, part_total in state.plan],
        }

    def restore_state(self, session: Session, data: dict) -> None:
        """从导出结果恢复编排状态；找不到的块会被跳过（讲义换过也不会崩）。"""
        kb = self.kb_for(session)
        by_id = {chunk.id: chunk for chunk in kb.all_chunks()}
        plan: list[tuple[Chunk, int, int]] = []
        for item in data.get("plan") or []:
            try:
                chunk_id, part_index, part_total = item
            except (TypeError, ValueError):
                continue
            chunk = by_id.get(str(chunk_id))
            if chunk is not None:
                plan.append((chunk, int(part_index), int(part_total)))
        self._states[session.id] = _LessonState(
            plan=plan,
            cursor=int(data.get("cursor") or 0),
            since_refresh=int(data.get("since_refresh") or 0),
            rounds=int(data.get("rounds") or DISCUSSION_ROUNDS),
            covered={str(k): list(v) for k, v in (data.get("covered") or {}).items()},
        )

    def _state(self, session: Session) -> _LessonState:
        """取这节课的编排状态；直接构造的 Session（测试、回放）自动补一份。"""
        state = self._states.get(session.id)
        if state is None:
            state = _LessonState()
            if RANDOM_DISCUSSION:
                import random

                state.rounds = random.randint(16, 32)
            self._states[session.id] = state
        return state

    def start(self, topic: str, kb: KnowledgeBase | None = None) -> Session:
        """开启一节新课，处于 INTRODUCTION 阶段，初始化这节课的编排状态。

        kb 非 None 时，这节课用这份独立讲义（AI 备课 / 用户材料），
        不影响其他会话；为 None 时沿用默认讲义。
        """
        session = Session(
            id=str(uuid4())[:8],
            topic=topic,
            phase=Phase.INTRODUCTION,
            turns=[],
            user_answers=[],
        )
        self._states[session.id] = _LessonState()
        if kb is not None:
            self.set_kb(session.id, kb)
        if RANDOM_DISCUSSION:
            import random

            self._states[session.id].rounds = random.randint(16, 32)
        return session

    def next_turn(
        self, session: Session, user_input: str | None = None
    ) -> AgentTurn | None:
        """推进一个回合。

        session.phase == ENDED 时返回 None。
        user_input 非空时：先追加 USER 回合（counted=False），再按当前阶段选
        回应者生成 AI 回应回合（counted=False），不计入任何阶段预算，phase 不变。
        user_input 为空时：按原计划推进一个回合（讨论阶段满 REFRESH_EVERY 个
        学生回合后由 QUESTIONER 刷新话题）。当前阶段发言达到预算后自动推进。
        """
        if session.phase == Phase.ENDED:
            return None

        # 用户输入处理：追加 USER 回合 + 生成 AI 回应（均不计入预算）
        if user_input:
            session.user_answers.append(user_input)
            user_turn = AgentTurn(
                speaker=Speaker.USER,
                text=user_input,
                phase=session.phase,
                sources=[],
                counted=False,
            )
            session.turns.append(user_turn)
            # 按当前阶段选回应者
            responder = self._pick_responder(session)
            return self._emit_user_response(session, responder, user_input)

        # 讨论阶段话题刷新：满 REFRESH_EVERY 个学生回合且还有未讨论的块
        if session.phase == Phase.DISCUSSION and self._should_refresh(session):
            return self._do_refresh(session)

        # 正常发言
        speaker = self._pick_speaker(session)
        turn = self._emit_turn(session, speaker)

        # 讨论阶段学生计数（刷新判断用）
        if session.phase == Phase.DISCUSSION and speaker in _STUDENT_SPEAKERS:
            self._state(session).since_refresh += 1

        self._advance_if_budget_reached(session)
        return turn

    def finish(
        self, session: Session, quiz_result: "QuizResult | None" = None
    ) -> Summary:
        """下课总结：调 LLM 生成知识点清单、重难点、高频错题、个人薄弱项。

        解析前先剥离可能的 ```json ... ``` 包裹；解析后用 .get 兜底；
        若四个内容字段全空，则基于 session.turns 生成最小兜底总结，
        确保总结面板永不为空。Summary.sources 过滤为 kb.all_sources() 子集。
        个人薄弱项（weak_areas）只根据 session.user_answers 和 USER 回合推导；
        若用户没有任何发言，weak_areas 返回空列表，前端显示「暂无发言记录，无法评估」。
        """
        raw = self.llm.chat_json(
            self.agents.summary_prompt(session.topic, session.turns),
            [],
        )
        result = self._strip_json_codeblock(raw)

        knowledge_points = result.get("knowledge_points", []) or []
        key_points = result.get("key_points", []) or []
        common_mistakes = result.get("common_mistakes", []) or []
        model_sources = result.get("sources", []) or []

        # 四个内容字段全空时，基于 turns 生成最小兜底总结（_fallback_summary 返回 3 项）
        if not any([knowledge_points, key_points, common_mistakes]):
            knowledge_points, key_points, common_mistakes = self._fallback_summary(
                session
            )

        # 来源：从 session.turns 收集所有 turn.sources，过滤为 kb 子集，
        # 合并模型返回的合法来源去重，保证总结来源一栏有内容
        kb_sources = set(self.kb_for(session).all_sources())
        final_sources: list[str] = []
        for t in session.turns:
            for s in t.sources:
                if s in kb_sources and s not in final_sources:
                    final_sources.append(s)
        for s in model_sources:
            if s in kb_sources and s not in final_sources:
                final_sources.append(s)

        # 个人薄弱项：只根据真实用户发言推导，禁止编造
        user_has_spoken = bool(session.user_answers) or any(
            t.speaker == Speaker.USER for t in session.turns
        )
        weak_areas: list[str] = []
        if user_has_spoken:
            weak_areas = self._derive_weak_areas(session)

        # 小测错题并入总结：这是真实作答的证据，优先于模型猜测
        if quiz_result is not None and quiz_result.weak_points:
            for point in quiz_result.weak_points:
                if point and point not in common_mistakes:
                    common_mistakes.append(point)
                if point and point not in weak_areas:
                    weak_areas.append(point)

        return Summary(
            knowledge_points=knowledge_points,
            key_points=key_points,
            common_mistakes=common_mistakes,
            weak_areas=weak_areas,
            sources=final_sources,
        )

    # ------------------------------------------------------------------
    # 补充讲解（「再讲细一点」）
    # ------------------------------------------------------------------
    def explain_more(self, session: Session) -> AgentTurn:
        """针对当前知识点再讲一遍，不推进游标、不计入阶段预算。

        学生听不懂是最常见的卡点：喊一声「再讲细一点」，主讲就换例子重讲，
        而不是把同一段话原样复读（prompt 里明确禁止重复）。
        """
        if session.phase == Phase.ENDED:
            raise LLMError("课堂已结束，无法补充讲解")
        state = self._state(session)
        chunk = self._current_chunk(session)
        if chunk is None:
            chunks = self.kb_for(session).all_chunks()
            if not chunks:
                raise LLMError("这节课没有可讲解的知识块")
            chunk = chunks[0]

        last_text = ""
        for turn in reversed(session.turns):
            if turn.speaker == Speaker.LECTURER:
                last_text = turn.text
                break

        started_at = time.perf_counter()
        result = self.llm.chat_json(
            _SYSTEM_JSON,
            [
                {
                    "role": "user",
                    "content": self.agents.explain_more_prompt(
                        session.topic, chunk, last_text
                    ),
                }
            ],
        )
        raw_text = result.get("text", "") if isinstance(result, dict) else ""
        text = self._model_turn_text(session, raw_text, max_sentences=8)
        if not text.strip():
            # 模型偶尔只给空响应：用讲义原文兜底，至少不让气泡空着
            material = self._model_turn_text(session, chunk.text, max_sentences=3)
            text = f"我们再把「{_chunk_title(chunk)}」过一遍。{material[:160]}"
        turn = AgentTurn(
            speaker=Speaker.LECTURER,
            text=text,
            phase=session.phase,
            sources=[chunk.source],
            counted=False,
            progress=f"补充讲解 · {_chunk_title(chunk)}",
        )
        session.turns.append(turn)
        _logger.info(
            "补充讲解 session=%s chunk=%s chars=%d ms=%d",
            session.id,
            _chunk_title(chunk),
            len(text),
            int((time.perf_counter() - started_at) * 1000),
        )
        return turn

    # ------------------------------------------------------------------
    # 课后小测
    # ------------------------------------------------------------------
    def make_quiz(self, session: Session) -> Quiz:
        chunks = self.kb_for(session).all_chunks()
        points = [_chunk_title(c) for c in chunks][:12]
        try:
            result = self.llm.chat_json(
                _SYSTEM_JSON,
                [{"role": "user", "content": self.agents.quiz_prompt(session.topic, points)}],
            )
        except Exception:
            result = {}
        raw = result.get("questions") or []
        questions: list[QuizQuestion] = []
        for index, entry in enumerate(raw[:5]):
            if not isinstance(entry, dict):
                continue
            question = str(entry.get("question") or "").strip()
            if not question:
                continue
            options = [str(o).strip() for o in (entry.get("options") or []) if str(o).strip()]
            questions.append(
                QuizQuestion(
                    id=str(entry.get("id") or f"q{index + 1}"),
                    kind=str(entry.get("kind") or "choice"),
                    question=question,
                    options=options,
                    answer=str(entry.get("answer") or "").strip(),
                    explanation=str(entry.get("explanation") or "").strip(),
                    point=str(entry.get("point") or "").strip(),
                )
            )
        # 非编程课排除代码题（模型可能仍出 kind=code）
        if not topic_allows_code(session.topic):
            questions = [
                q for q in questions
                if q.kind.strip().lower() != "code"
                and all(strip_fenced_code(value) == value.strip() for value in (
                    q.question, q.answer, q.explanation, *q.options
                ))
            ]
        if not questions:
            questions = self._fallback_quiz(session, chunks)
        return Quiz(questions=questions)

    def _fallback_quiz(self, session: Session, chunks: list[Chunk]) -> list[QuizQuestion]:
        """出题失败时的兜底：围绕知识点标题的极简三题，保证页面不空。"""
        titles = [_chunk_title(c) for c in chunks][:4]
        if not titles:
            titles = [session.topic]
        options = [f"{chr(65 + i)}. {t}" for i, t in enumerate(titles)]
        return [
            QuizQuestion(
                id="q1",
                kind="choice",
                question="下面哪一个是本节课讲过的知识点？",
                options=options,
                answer="A",
                explanation=f"本节课讲的是「{titles[0]}」等内容。",
                point=titles[0],
            ),
            QuizQuestion(
                id="q2",
                kind="blank",
                question=f"请用一句话说说「{titles[0]}」是什么。",
                answer=titles[0],
                explanation="能说清楚用途即可。",
                point=titles[0],
            ),
        ]

    def grade_quiz(
        self, session: Session, quiz: Quiz, answers: list[str]
    ) -> QuizResult:
        """判分：一次调用让模型批改；模型失败时退化为字符串比对。"""
        questions = quiz.questions
        judged: dict[str, tuple[bool, str]] = {}
        try:
            raw = self.llm.chat_json(
                _SYSTEM_JSON,
                [
                    {
                        "role": "user",
                        "content": self.agents.grade_prompt(
                            session.topic, questions, answers
                        ),
                    }
                ],
            )
            for entry in raw.get("results") or []:
                if not isinstance(entry, dict):
                    continue
                qid = str(entry.get("id") or "")
                if not qid:
                    continue
                judged[qid] = (
                    bool(entry.get("correct")),
                    str(entry.get("feedback") or "").strip(),
                )
        except Exception:
            judged = {}

        items: list[QuizItemResult] = []
        weak_points: list[str] = []
        score = 0
        for index, question in enumerate(questions):
            given = answers[index] if index < len(answers) else ""
            if question.id in judged:
                correct, feedback = judged[question.id]
            else:
                correct = _answers_match(question, given)
                feedback = "答对了。" if correct else f"参考答案：{question.answer}"
            if correct:
                score += 1
            else:
                point = question.point or question.question[:24]
                if point and point not in weak_points:
                    weak_points.append(point)
            items.append(
                QuizItemResult(
                    id=question.id,
                    correct=correct,
                    expected=question.answer,
                    feedback=feedback,
                    point=(question.point or "").strip(),
                    source=self._match_quiz_source(session, question),
                )
            )
        return QuizResult(
            score=score,
            total=len(questions),
            items=items,
            weak_points=weak_points[:3],
        )

    def _match_quiz_source(self, session: Session, question: QuizQuestion) -> str:
        """从题目的知识点(point)/题干匹配当前会话知识库的讲义来源；匹配不到返回空串。

        只返回知识库里真实存在的 chunk.source，绝不编造；匹配不到由调用方留空，
        前端据此不显示「看讲义」入口。以当前会话实际使用的知识库为准
        （kb_for(session)，兼容备课/材料课与默认讲义）。
        """
        chunks = self.kb_for(session).all_chunks()
        if not chunks:
            return ""
        point = (getattr(question, "point", "") or "").strip()
        stem = (getattr(question, "question", "") or "").strip()
        # 1) 优先用知识点命中块标题（讲义 source 尾段即块标题）
        if point:
            for chunk in chunks:
                if _chunk_title(chunk) == point:
                    return chunk.source
            for chunk in chunks:
                title = _chunk_title(chunk)
                if title and (point in title or title in point):
                    return chunk.source
        # 2) 再用知识点 / 题干命中块标题或正文
        for needle in (point, stem):
            if not needle:
                continue
            for chunk in chunks:
                blob = _chunk_title(chunk) + "\n" + (chunk.text or "")
                if needle in blob:
                    return chunk.source
        return ""

    def make_practice(
        self, session: Session, question: QuizQuestion
    ) -> QuizQuestion:
        """错题「再练一道」：围绕同一知识点、用当前会话讲义生成有明确答案的变式选择题。

        只依据该知识点对应讲义正文；模型失败或返回不合法时抛 LLMError
        （接口转 503，前端提示重试），绝不杜撰题目/答案。答案由服务端保存，不下发前端。
        """
        point = (question.point or "").strip() or (question.question or "").strip()[:24]
        source = self._match_quiz_source(session, question)
        chunk = None
        if source:
            for c in self.kb_for(session).all_chunks():
                if c.source == source:
                    chunk = c
                    break
        if chunk is None or not chunk.text.strip():
            raise LLMError("这道错题没有可引用的讲义，无法生成同知识点练习。")
        material = chunk.text
        if not topic_allows_code(session.topic):
            material = strip_fenced_code(material)
        if not material:
            raise LLMError("这道错题没有可引用的讲义，无法生成同知识点练习。")
        code_rule = (
            "如需代码，只用与课题匹配的语言。"
            if topic_allows_code(session.topic) else "用自然语言，禁止出现编程题或代码块。"
        )
        prompt = (
            f"主题：{session.topic}\n"
            f"知识点：{point}\n"
            f"原题（用来避免重复）：{question.question}\n"
            f"讲义原文（只能用这里的内容出题，不要引入课外知识）：\n{material}\n\n"
            f"请围绕「{point}」出一道新的单项选择题，考察是否真正理解（不要考定义背诵）。\n"
            f"要求：4 个选项；标准答案必须是其中一个选项的首字母（A/B/C/D）；"
            f"题干与选项都要能在上面的讲义里找到依据。{code_rule}\n"
            f'只输出一个 JSON 对象：{{"question": "题干", '
            f'"options": ["选项一","选项二","选项三","选项四"], "answer": "A", '
            f'"explanation": "正确选项为什么成立"}}。'
        )
        try:
            result = self.llm.chat_json(
                _SYSTEM_JSON, [{"role": "user", "content": prompt}]
            )
        except LLMError:
            raise
        except Exception as exc:
            raise LLMError(f"再练一道出题失败：{exc}") from exc
        text = str(result.get("question") or "").strip()
        raw_options = result.get("options")
        options = [o.strip() for o in raw_options if isinstance(o, str)] if isinstance(raw_options, list) else []
        answer = str(result.get("answer") or "").strip().upper()
        explanation = str(result.get("explanation") or "").strip()
        if (
            not text or text == question.question.strip()
            or not 2 <= len(options) <= 4 or not all(options)
            or len(set(options)) != len(options)
            or answer not in ("A", "B", "C", "D")
            or not topic_allows_code(session.topic)
            and any(strip_fenced_code(value) != value for value in (text, explanation, *options))
        ):
            raise LLMError("再练一道出题失败：模型返回不合法")
        if "ABCD".index(answer) >= len(options):
            raise LLMError("再练一道出题失败：答案超出选项范围")
        return QuizQuestion(
            id="practice",
            kind="choice",
            question=text,
            options=options,
            answer=answer,
            explanation=explanation,
            point=point,
        )

    # ------------------------------------------------------------------
    # 内部方法：发言
    # ------------------------------------------------------------------
    def _emit_turn(self, session: Session, speaker: Speaker) -> AgentTurn:
        """构造 prompt、调 LLM、追加 AgentTurn 并返回（counted=True，计入预算）。

        文本经 _constrain_text 兜底：自然语言句数截断到 max_sentences，代码块保留。
        LECTURER 按难度放宽句数上限，其余角色用 MAX_SENTENCES。
        """
        system, messages, sources_override = self._build_prompt(session, speaker)
        started_at = time.perf_counter()
        try:
            result = self.llm.chat_json(system, messages)
        except Exception:
            _logger.warning(
                "回合生成失败 phase=%s speaker=%s",
                session.phase.value,
                speaker.value,
            )
            raise
        elapsed_ms = (time.perf_counter() - started_at) * 1000
        max_sentences = self._lecture_max_sentences(session, speaker)
        text = self._model_turn_text(session, result.get("text"), max_sentences)
        # 模型缺失/空白 text 时兜底：主讲用当前讲义片段，其他角色用一句符合人设的短话，避免空气泡
        if not text.strip():
            text = self._fallback_turn_text(session, speaker, max_sentences)
        if sources_override is not None:
            sources = sources_override
        else:
            sources = result.get("sources", [])
        progress = self._progress_label(session, speaker)
        turn = AgentTurn(
            speaker=speaker,
            text=text,
            phase=session.phase,
            sources=sources,
            counted=True,
            progress=progress,
        )
        session.turns.append(turn)
        # 正式记录发言后才推进。失败重试时仍使用同一段讲义。
        if speaker == Speaker.LECTURER:
            state = self._state(session)
            if state.cursor < len(state.plan):
                chunk = state.plan[state.cursor][0]
                state.cursor += 1
                summary_line = _compress_covered(text)
                if summary_line:
                    state.covered.setdefault(chunk.id, []).append(summary_line)
        _logger.info(
            "回合完成 session=%s phase=%s speaker=%s chars=%d ms=%.0f progress=%s",
            session.id,
            session.phase.value,
            speaker.value,
            len(text),
            elapsed_ms,
            progress or "-",
        )
        return turn

    def _model_turn_text(
        self, session: Session, value: object, max_sentences: int = MAX_SENTENCES
    ) -> str:
        if not isinstance(value, str):
            return ""
        if not topic_allows_code(session.topic):
            value = strip_fenced_code(value)
        return self._constrain_text(value, max_sentences).strip()

    def _fallback_turn_text(
        self, session: Session, speaker: Speaker, max_sentences: int
    ) -> str:
        """模型返回缺失/空白 text 时的兜底正文：绝不返回空串，避免空气泡。

        主讲优先用当前正在讲的那一块讲义原文（截断到句数上限，代码块保留）；
        其他角色各给一句简短、符合人设的话，保持课堂节奏与来源逻辑不变。
        """
        if speaker == Speaker.LECTURER:
            state = self._state(session)
            chunk = state.plan[state.cursor][0] if state.cursor < len(state.plan) else None
            if chunk is not None and chunk.text.strip():
                body = self._model_turn_text(
                    session, chunk.text, max_sentences=max_sentences
                )
                if body.strip():
                    return body
            return "我们先回顾一下这块内容的要点，稍后继续。"
        if speaker == Speaker.SUMMARIZER:
            return _SUMMARY_LEAD
        if speaker == Speaker.ORCHESTRATOR:
            return "同学们好，我们开始上课吧。"
        if speaker == Speaker.QUESTIONER:
            chunk = self._current_chunk(session)
            title = _chunk_title(chunk) if chunk is not None else "这部分内容"
            return f"想一想：「{title}」里最关键的点是什么？"
        if speaker == Speaker.STUDENT_XUEBA:
            return "这一点我大概理解了，想再听一个例子。"
        if speaker == Speaker.STUDENT_WEAK:
            return "老师，我这块还没太跟上，能再讲慢一点吗？"
        if speaker == Speaker.STUDENT_SKEPTIC:
            return "这个结论在所有情况下都成立吗？边界情况呢？"
        return "我们继续。"

    def _progress_label(self, session: Session, speaker: Speaker) -> str | None:
        """主讲回合的进度标签，前端据此显示「正在讲第几个知识点」。

        其他角色、或还没进入讲解阶段时返回 None（前端不渲染）。
        """
        if speaker != Speaker.LECTURER or session.phase != Phase.LECTURE:
            return None
        state = self._state(session)
        idx = state.cursor
        if not state.plan or idx < 0 or idx >= len(state.plan):
            return None
        chunk, part_index, part_total = state.plan[idx]
        label = f"知识点 {idx + 1}/{len(state.plan)} · {_chunk_title(chunk)}"
        if part_total > 1:
            label += f"（第 {part_index}/{part_total} 部分）"
        return label

    def _lecture_max_sentences(self, session: Session, speaker: Speaker) -> int:
        """返回该回合的句数上限。

        LECTURER 按当前知识块难度放宽：简单=2、中等=4、困难=8；
        其他角色统一用 MAX_SENTENCES（全局 2~3 句约束）。
        """
        if speaker != Speaker.LECTURER:
            return MAX_SENTENCES
        # 正在生成的段落在 cursor，最近讲完的段落在 cursor - 1。
        state = self._state(session)
        if state.cursor >= len(state.plan):
            return MAX_SENTENCES
        chunk = state.plan[state.cursor][0]
        return {"简单": 2, "中等": 4, "困难": 8}.get(chunk.difficulty, MAX_SENTENCES)

    # ------------------------------------------------------------------
    # 内部方法：上下文摘要
    # ------------------------------------------------------------------
    def _recent_lines(
        self,
        session: Session,
        n: int = 2,
        limit: int = 120,
        exclude_last: bool = False,
    ) -> str:
        """把最近几条 AI 发言压成「角色：摘要」，供后续 prompt 承接上下文。

        exclude_last=True 时跳过最后一条（通常是刚追加的 USER 回合，或已经被
        单独作为 last_text 传入的那一条），避免同一句话在 prompt 里出现两次。
        """
        turns = session.turns[-n:-1] if exclude_last else session.turns[-n:]
        lines: list[str] = []
        for turn in turns:
            if turn.speaker == Speaker.USER:
                continue
            text = re.sub(r"\s+", " ", turn.text).strip()
            if not text:
                continue
            if len(text) > limit:
                text = text[:limit] + "…"
            lines.append(f"{_SPEAKER_LABEL.get(turn.speaker, turn.speaker.value)}：{text}")
        return "\n".join(lines)

    def _current_chunk(self, session: Session) -> Chunk | None:
        """主讲最近讲完的那一块；还没开始讲时返回 None。"""
        state = self._state(session)
        if not state.plan or state.cursor <= 0:
            return None
        idx = min(state.cursor - 1, len(state.plan) - 1)
        return state.plan[idx][0]

    def _emit_user_response(
        self, session: Session, responder: Speaker, user_input: str
    ) -> AgentTurn:
        """生成 AI 回应用户的回合（counted=False，不计入预算，phase 不变）。

        带上「正在讲的知识点 + 最近几条发言」作为上下文：没有它，用户问
        「刚才那个索引是什么意思」时模型只能空泛作答，互动就变成了各说各的。
        """
        persona = self.agents.PERSONAS.get(responder, "")
        context_parts: list[str] = []
        chunk = self._current_chunk(session)
        if chunk is not None:
            context_parts.append(f"正在讲的知识点：{_chunk_title(chunk)}")
        recent = self._recent_lines(session, n=3, exclude_last=True)
        if recent:
            context_parts.append(f"最近几条发言：\n{recent}")
        system = self.agents.user_response_prompt(
            persona,
            session.topic,
            user_input,
            session.phase,
            "\n".join(context_parts),
        )
        result = self.llm.chat_json(system, [])
        text = self._model_turn_text(session, result.get("text"))
        sources = result.get("sources", []) if text else []
        if not text:
            text = "这次没能生成回答。你可以再问一次。"
        turn = AgentTurn(
            speaker=responder,
            text=text,
            phase=session.phase,
            sources=sources,
            counted=False,
        )
        session.turns.append(turn)
        return turn

    @staticmethod
    def _constrain_text(text: str, max_sentences: int = MAX_SENTENCES) -> str:
        """把自然语言句数约束到 max_sentences，代码块原样保留且不计入句数预算。

        按 ``` 代码块分割：代码块原样保留、不消耗句数预算；自然语言段按
        「句末标点（可带换行）」或「单独换行」算 **一个** 句子边界，
        超出 budget 的部分整段截掉。切点落在原文字符位置上，
        因此换行、空行、Markdown 列表缩进等排版全部原样保留。

        历史 bug（已修）：旧实现把 ``。`` 和 ``\\n`` 各算一个句号，
        而提示词要求「每句话单独一行」，导致每个句子被重复计数两次——
        困难讲解实际只保留 2 句、学生发言只保留 1 句，代码块后面的解释
        全部被砍掉。这是「主讲怎么改提示词都讲不长」的真正原因。
        """
        if not text:
            return text
        parts = re.split(r"(```[\s\S]*?```)", text)
        out: list[str] = []
        remaining = max(0, max_sentences)
        for part in parts:
            if part.startswith("```") and part.endswith("```") and len(part) >= 6:
                # 代码块：原样保留，不消耗句数预算
                out.append(part)
                continue
            if remaining <= 0:
                # 自然语言预算已用完：丢弃该段自然语言，但后面的代码块仍保留
                continue
            bounded, used = Orchestrator._truncate_at_sentence(part, remaining)
            out.append(bounded)
            remaining -= used
        return "".join(out)

    # 句子边界：句末标点（连同其后的空白与换行）算一个边界；连续换行也算一个边界。
    # 这样 "。\\n" 只计一次，不会重复计数。
    _SENTENCE_BOUNDARY = re.compile(r"[。！？!?；;]+[ \t]*\n*|\n+")

    @classmethod
    def _truncate_at_sentence(cls, text: str, limit: int) -> tuple[str, int]:
        """在不超过 limit 个句子边界处截断 text，返回 (截断后文本, 实际句数)。"""
        boundaries = list(cls._SENTENCE_BOUNDARY.finditer(text))
        if len(boundaries) <= limit:
            return text, len(boundaries)
        return text[: boundaries[limit - 1].end()], limit

    # ------------------------------------------------------------------
    # 内部方法：用户输入回应者选择
    # ------------------------------------------------------------------
    def _pick_responder(self, session: Session) -> Speaker:
        """按当前阶段选回应用户输入的角色。"""
        responder = _USER_RESPONDER.get(session.phase)
        if responder is not None:
            return responder
        # DISCUSSION：轮到下一个学生
        if session.phase == Phase.DISCUSSION:
            return self._pick_discussion_student(session)
        # SUMMARY/ENDED 不应有用户输入（ENDED 已返回 None）
        return self._pick_speaker(session)

    # ------------------------------------------------------------------
    # 内部方法：讨论刷新
    # ------------------------------------------------------------------
    def _should_refresh(self, session: Session) -> bool:
        """是否需要在讨论阶段刷新话题：满 REFRESH_EVERY 个学生回合且还有未讨论的块。"""
        if self._state(session).since_refresh < REFRESH_EVERY:
            return False
        return self._has_undiscussed(session)

    def _has_undiscussed(self, session: Session) -> bool:
        """是否还有未讨论过的知识块。"""
        discussed = {
            c
            for t in session.turns
            if t.phase == Phase.DISCUSSION
            for c in t.sources
        }
        all_sources = set(self.kb_for(session).all_sources())
        return bool(all_sources - discussed)

    def _do_refresh(self, session: Session) -> AgentTurn:
        """由 QUESTIONER 从还没讨论过的知识块里一句话抛新问题（counted=False，不计入预算）。"""
        discussed = {
            c
            for t in session.turns
            if t.phase == Phase.DISCUSSION
            for c in t.sources
        }
        kb = self.kb_for(session)
        chunks = kb.all_chunks() or kb.retrieve(session.topic, k=9)
        undiscussed = [c for c in chunks if c.source not in discussed]
        if not undiscussed:
            # 没有未讨论的块，降级为学生发言（counted=True，计入预算）
            speaker = self._pick_discussion_student(session)
            turn = self._emit_turn(session, speaker)
            self._state(session).since_refresh += 1
            self._advance_if_budget_reached(session)
            return turn
        chunk = undiscussed[0]
        system = _SYSTEM_JSON
        messages = [
            {
                "role": "user",
                "content": self.agents.question_prompt(session.topic, chunk),
            }
        ]
        result = self.llm.chat_json(system, messages)
        text = self._model_turn_text(session, result.get("text"))
        if not text:
            text = f"想一想：「{_chunk_title(chunk)}」里最关键的点是什么？"
        turn = AgentTurn(
            speaker=Speaker.QUESTIONER,
            text=text,
            phase=Phase.DISCUSSION,
            sources=[chunk.source],
            counted=False,
        )
        session.turns.append(turn)
        self._state(session).since_refresh = 0  # 重置计数
        # 刷新不计入学生轮数，不推进预算
        return turn

    # ------------------------------------------------------------------
    # 内部方法：发言人选择
    # ------------------------------------------------------------------
    def _pick_speaker(self, session: Session) -> Speaker:
        """按当前阶段规则挑发言人。"""
        speakers = PHASE_SPEAKERS[session.phase]
        if len(speakers) == 1:
            return speakers[0]
        if session.phase == Phase.DISCUSSION:
            return self._pick_discussion_student(session)
        # 其他多 speaker 阶段
        spoken = {t.speaker for t in session.turns if t.phase == session.phase}
        for s in speakers:
            if s not in spoken:
                return s
        return speakers[-1]

    def _pick_discussion_student(self, session: Session) -> Speaker:
        """讨论阶段学生轮流发言：找上一个学生，轮转到下一个。"""
        students = [
            Speaker.STUDENT_XUEBA,
            Speaker.STUDENT_WEAK,
            Speaker.STUDENT_SKEPTIC,
        ]
        last_student = None
        for t in reversed(session.turns):
            if t.phase == Phase.DISCUSSION and t.speaker in _STUDENT_SPEAKERS:
                last_student = t.speaker
                break
        if last_student is None:
            return students[0]
        idx = students.index(last_student)
        return students[(idx + 1) % len(students)]

    # ------------------------------------------------------------------
    # 内部方法：prompt 构造
    # ------------------------------------------------------------------
    def _build_prompt(
        self, session: Session, speaker: Speaker
    ) -> tuple[str, list[dict], list[str] | None]:
        """构造 (system, messages, sources_override)。

        sources_override 非 None 时，该回合的 AgentTurn.sources 取此值，
        覆盖 LLM 返回的 sources（用于 LECTURER 取知识块 source）。
        """
        topic = session.topic

        if speaker == Speaker.LECTURER:
            # 按难度自适应拆解：首次进入 LECTURE 时构建讲解计划。
            # 授课顺序用知识库文档顺序（教材顺序），而不是 BM25 相关度顺序——
            # 相关度排序会让课堂从「range 函数」讲起，学生没有铺垫听不懂。
            state = self._state(session)
            kb = self.kb_for(session)
            if not state.plan:
                chunks = kb.all_chunks() or kb.retrieve(topic, k=9)
                state.plan = self._build_lecture_plan(chunks)
                state.cursor = 0
            if state.cursor >= len(state.plan):
                # 兜底：计划已讲完（不应发生，预算会先推进）
                return _SYSTEM_JSON, [
                    {"role": "user", "content": "（本课知识块已讲完）"}
                ], []
            chunk, part_index, part_total = state.plan[state.cursor]
            sources = [chunk.source]
            # 同一块拆多段时，把前面几段的要点带进 prompt，避免第 2、3 段从头复读
            covered = "\n".join(
                f"- 第 {i + 1} 段：{line}"
                for i, line in enumerate(state.covered.get(chunk.id, []))
            )
            messages = [
                {
                    "role": "user",
                    "content": self.agents.lecture_prompt(
                        topic, chunk, part_index, part_total, covered
                    ),
                }
            ]
            return _SYSTEM_JSON, messages, sources

        if speaker == Speaker.QUESTIONER:
            # 提问优先针对「主讲刚讲完的那一块」，保证课堂连贯；
            # 旧实现用 BM25 取 chunk[0]，每节课都问同一块，且与刚讲内容脱节。
            chunk = self._current_chunk(session)
            if chunk is None:
                chunks = self.kb_for(session).retrieve(topic, k=3)
                chunk = chunks[0] if chunks else None
            messages = [
                {"role": "user", "content": self.agents.question_prompt(topic, chunk)}
            ]
            return _SYSTEM_JSON, messages, None

        if speaker in _STUDENT_SPEAKERS:
            persona = self.agents.PERSONAS[speaker]
            last_text = session.turns[-1].text if session.turns else ""
            messages = [
                {
                    "role": "user",
                    "content": self.agents.student_prompt(
                        persona,
                        topic,
                        last_text,
                        self._recent_lines(session, n=3, exclude_last=True),
                    ),
                }
            ]
            return _SYSTEM_JSON, messages, None

        if speaker == Speaker.ORCHESTRATOR:
            messages = [
                {
                    "role": "user",
                    "content": (
                        f"本节课的主题是「{session.topic}」。\n"
                        f"请只围绕「{session.topic}」做 2~3 句开场导入，"
                        f"不要说成别的课程。"
                    ),
                }
            ]
            return _SYSTEM_ORCHESTRATOR, messages, None

        # SUMMARIZER
        messages = [{"role": "user", "content": "请对本节课进行总结。"}]
        return _SYSTEM_SUMMARIZER, messages, None

    @staticmethod
    def _build_lecture_plan(chunks: list[Chunk]) -> list[tuple[Chunk, int, int]]:
        """按难度构建讲解计划：每个块按难度拆成 1/2/3 段。

        返回 [(chunk, part_index, part_total)]，part_index 从 1 开始。
        MAX_LECTURE_SEGMENTS > 0 时按「整块」截断：宁可少讲一个知识点，
        也不把某个知识点切成半截（part 2/3 没有 part 1 会讲不清）。
        """
        plan: list[tuple[Chunk, int, int]] = []
        for chunk in chunks:
            total = DIFFICULTY_PARTS.get(chunk.difficulty, 2)
            if (
                MAX_LECTURE_SEGMENTS > 0
                and plan
                and len(plan) + total > MAX_LECTURE_SEGMENTS
            ):
                break
            for i in range(1, total + 1):
                plan.append((chunk, i, total))
        return plan

    # ------------------------------------------------------------------
    # 内部方法：阶段推进
    # ------------------------------------------------------------------
    def _advance_if_budget_reached(self, session: Session) -> None:
        """当前阶段发言达到预算则推进到下一阶段。

        LECTURE 用动态预算 = len(state.plan)；
        DISCUSSION 用动态预算 = state.rounds（学生轮数）。

        DISCUSSION 的 student_turns_done 只统计 AI 学生发言（counted=True 且
        speaker 属于学生集合）；话题刷新回合、USER 插话回合、AI 回应用户回合
        都不计入，避免讨论被提前结束、提前进入 SUMMARY。
        其余阶段只数 counted=True 的回合。
        """
        phase = session.phase
        state = self._state(session)
        if phase == Phase.LECTURE:
            budget = len(state.plan)
            count = sum(
                1 for t in session.turns if t.phase == phase and t.counted
            )
        elif phase == Phase.DISCUSSION:
            budget = state.rounds
            # student_turns_done：只统计 AI 学生发言
            count = sum(
                1
                for t in session.turns
                if t.phase == Phase.DISCUSSION
                and t.counted
                and t.speaker in _STUDENT_SPEAKERS
            )
        else:
            budget = PHASE_BUDGET[phase]
            count = sum(
                1 for t in session.turns if t.phase == phase and t.counted
            )
        if count >= budget:
            idx = PHASE_ORDER.index(phase)
            if idx + 1 < len(PHASE_ORDER):
                session.phase = PHASE_ORDER[idx + 1]

    # ------------------------------------------------------------------
    # 内部方法：总结兜底
    # ------------------------------------------------------------------
    @staticmethod
    def _strip_json_codeblock(raw) -> dict:
        """剥离可能的 ```json ... ``` 包裹，解析为 dict；失败返回空 dict。"""
        if isinstance(raw, dict):
            return raw
        if not isinstance(raw, str):
            return {}
        import json

        text = raw.strip()
        # 去掉 ```json 与 ``` 包裹
        if text.startswith("```"):
            first_line_end = text.find("\n")
            if first_line_end != -1:
                text = text[first_line_end + 1 :]
            else:
                text = text[3:]
            text = text.rstrip("`")
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _fallback_summary(
        self, session: Session
    ) -> tuple[list[str], list[str], list[str]]:
        """基于 session.turns 生成最小兜底总结，保证前三字段不为空。

        个人薄弱项（weak_areas）由 _derive_weak_areas 单独处理，
        不在兜底里编造。
        """
        knowledge_points: list[str] = []
        key_points: list[str] = []
        common_mistakes: list[str] = []

        for turn in session.turns:
            if turn.speaker == Speaker.LECTURER and turn.text:
                first_line = turn.text.strip().split("\n")[0]
                if first_line:
                    knowledge_points.append(first_line)
            elif turn.speaker == Speaker.QUESTIONER and turn.text:
                first_line = turn.text.strip().split("\n")[0]
                if first_line:
                    key_points.append(first_line)

        if not knowledge_points:
            knowledge_points = [f"{session.topic}（课堂要点）"]
        if not key_points:
            key_points = [f"{session.topic}（重难点）"]
        if not common_mistakes:
            common_mistakes = ["注意概念边界与索引范围"]

        return knowledge_points, key_points, common_mistakes

    def _derive_weak_areas(self, session: Session) -> list[str]:
        """根据真实用户发言推导个人薄弱项，禁止编造。

        只使用 session.user_answers 和 USER 回合的文本内容，
        返回 0~3 条薄弱项。若用户没有发言，返回空列表。
        """
        user_texts = list(session.user_answers)
        for t in session.turns:
            if t.speaker == Speaker.USER and t.text:
                user_texts.append(t.text)

        if not user_texts:
            return []

        all_text = "\n".join(user_texts).lower()
        weak: list[str] = []
        # 基于用户真实发言中的关键词匹配薄弱项
        weakness_keywords = {
            "range": "range() 函数参数范围",
            "索引": "列表索引与切片",
            "切片": "列表索引与切片",
            "缩进": "Python 缩进与代码块",
            "break": "break 与 continue 区别",
            "continue": "break 与 continue 区别",
            "嵌套": "嵌套循环与多层缩进",
            "推导式": "列表推导式语法",
            "append": "列表常用方法",
            "len": "len() 与索引范围",
        }
        for keyword, topic in weakness_keywords.items():
            if keyword in all_text and topic not in weak:
                weak.append(topic)
                if len(weak) >= 3:
                    break
        return weak
