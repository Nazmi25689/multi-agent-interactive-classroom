"""课堂总控状态机测试。

测试用 FakeLLM（继承 LLMClient）按顺序返回脚本化 JSON，不联网。
"""

import pytest

from app.agents import Agents
from app.knowledge import KnowledgeBase
from app.llm import LLMClient, LLMError
from app.orchestrator import Orchestrator
from app.schemas import Phase, Quiz, QuizQuestion, QuizResult, Speaker


def _run_full(orchestrator, n=80):
    """跑 n 个回合或直到 ENDED，返回 (session, turns)。"""
    orchestrator.llm.responses = [{"text": "发言", "sources": []} for _ in range(n)]
    session = orchestrator.start("列表与循环")
    turns = []
    while session.phase != Phase.ENDED:
        turn = orchestrator.next_turn(session)
        if turn is None:
            break
        turns.append(turn)
    return session, turns


def test_only_one_legal_speaker_per_turn(orchestrator):
    """每个 turn 的 speaker 必须在该 phase 的合法集合内，5 个阶段都出现过。"""
    session, turns = _run_full(orchestrator)
    seen_phases = set()
    for turn in turns:
        assert turn.speaker in orchestrator.agents.ALLOWED_BY_PHASE[turn.phase]
        seen_phases.add(turn.phase)
    assert session.phase == Phase.ENDED
    for phase in (
        Phase.INTRODUCTION,
        Phase.LECTURE,
        Phase.QUESTION,
        Phase.DISCUSSION,
        Phase.SUMMARY,
    ):
        assert phase in seen_phases


def test_lecture_difficulty_adaptive(orchestrator):
    """困难知识点拆出的段数多于简单知识点（困难=3 段 > 简单=1 段）。"""
    session, turns = _run_full(orchestrator)
    lecture_turns = [t for t in turns if t.phase == Phase.LECTURE]
    src_counts: dict[str, int] = {}
    for t in lecture_turns:
        if t.sources:
            src_counts[t.sources[0]] = src_counts.get(t.sources[0], 0) + 1
    chunks = orchestrator.kb.retrieve("列表与循环", k=9)
    diff_by_source = {c.source: c.difficulty for c in chunks}
    max_hard = max(
        (n for s, n in src_counts.items() if diff_by_source.get(s) == "困难"),
        default=0,
    )
    max_easy = max(
        (n for s, n in src_counts.items() if diff_by_source.get(s) == "简单"),
        default=0,
    )
    assert max_hard > max_easy
    assert max_hard == 3  # 困难=3 段
    assert max_easy == 1  # 简单=1 段


def test_discussion_refresh_questioner(orchestrator):
    """讨论阶段刷新回合的 speaker 必须是 QUESTIONER。"""
    session, turns = _run_full(orchestrator)
    refresh_turns = [
        t
        for t in turns
        if t.phase == Phase.DISCUSSION and t.speaker == Speaker.QUESTIONER
    ]
    assert len(refresh_turns) > 0
    assert all(t.speaker == Speaker.QUESTIONER for t in refresh_turns)


def test_user_input_returns_ai_response(orchestrator):
    """user_input 后返回一条合法 AI 回应、phase 不变、user_answers 记入。"""
    orchestrator.llm.responses = [
        {"text": "开场白", "sources": []},
        {"text": "列表是有序的可变序列", "sources": []},
    ]
    session = orchestrator.start("列表与循环")

    # 跑完 INTRODUCTION，进入 LECTURE
    orchestrator.next_turn(session)
    assert session.phase == Phase.LECTURE

    user_input = "请问什么是列表？"
    turn = orchestrator.next_turn(session, user_input=user_input)

    # phase 不变（回应不计入预算）
    assert session.phase == Phase.LECTURE
    # user_answers 记入输入
    assert user_input in session.user_answers
    # 返回一条合法 AI 回应（speaker 不是 USER，在 ALLOWED_BY_PHASE 里，有正文）
    assert turn is not None
    assert turn.speaker != Speaker.USER
    assert turn.speaker in orchestrator.agents.ALLOWED_BY_PHASE[turn.phase]
    assert turn.text


def test_summary_sources_subset_of_kb(orchestrator):
    """finish() 返回的 Summary.sources 必须是 kb.all_sources() 的子集。"""
    session = orchestrator.start("列表与循环")
    orchestrator.llm.responses = [
        {
            "knowledge_points": ["列表创建", "for 遍历"],
            "key_points": ["range 用法"],
            "common_mistakes": ["索引越界"],
            "weak_areas": ["嵌套循环"],
            "sources": ["python/列表创建", "python/不存在的来源"],
        }
    ]

    summary = orchestrator.finish(session)

    kb_sources = set(orchestrator.kb.all_sources())
    assert set(summary.sources).issubset(kb_sources)


class TestConstrainText:
    """_constrain_text 的句数预算与排版保留（回归测试）。

    历史 bug：旧实现把 ``。`` 和 ``\n`` 各算一个句号，而提示词要求
    「每句话单独一行」，导致每句被数两次，代码块后的解释被整段砍掉。
    """

    def _ot(self):
        from app.orchestrator import Orchestrator

        return Orchestrator

    def test_punctuation_with_newline_counts_once(self):
        """「。\\n」只算一个句子边界，代码块后的解释不该被砍。"""
        text = (
            "索引从 0 开始。\n"
            "切片左闭右开。\n"
            "```python\nnums[1:4]\n```\n"
            "取到 20、30、40。\n"
            "漏写 stop 会取到末尾。"
        )
        out = self._ot()._constrain_text(text, max_sentences=8)
        assert out == text

    def test_student_three_sentences_kept(self):
        """学生发言上限 3：三句话全保留（旧实现只留 1 句）。"""
        text = "我觉得列表像柜子。\n每个柜子有编号。\n那负数编号呢？"
        assert self._ot()._constrain_text(text, max_sentences=3) == text

    def test_code_block_does_not_consume_budget(self):
        """代码块不消耗句数预算，且超出预算时仍保留。"""
        text = "第一句。\n第二句。\n```python\nprint(1)\n```\n第三句。\n第四句。"
        out = self._ot()._constrain_text(text, max_sentences=2)
        assert "```python\nprint(1)\n```" in out
        assert out.startswith("第一句。\n第二句。")
        assert "第三句" not in out

    def test_truncates_at_boundary_and_keeps_layout(self):
        """超出预算时在句子边界截断，保留原有换行空行。"""
        text = "甲。\n\n乙。\n丙。\n丁。"
        out = self._ot()._constrain_text(text, max_sentences=2)
        assert out == "甲。\n\n乙。\n"

    def test_blank_lines_do_not_eat_budget(self):
        """连续空行只算一个边界，不会把整段内容误判为超限。"""
        text = "甲。\n\n\n乙。"
        assert self._ot()._constrain_text(text, max_sentences=2) == text

    def test_zero_or_negative_budget(self):
        """预算 <= 0 时自然语言清空，代码块仍保留。"""
        text = "句子。\n```python\nx = 1\n```"
        out = self._ot()._constrain_text(text, max_sentences=0)
        assert out == "```python\nx = 1\n```"

    def test_empty_text(self):
        assert self._ot()._constrain_text("") == ""


class TestPromptContext:
    """验证上下文真的被拼进了 prompt——多智能体「接得住话」的关键。

    这类回归光看模型输出看不出来：prompt 里少了上下文，模型照样能生成
    一句通顺的话，只是答非所问。所以直接断言 prompt 内容。
    """

    @staticmethod
    def _advance_until(ot, session, phase, max_steps=60):
        for _ in range(max_steps):
            if session.phase == phase:
                return
            assert ot.next_turn(session) is not None
        raise AssertionError(f"没有推进到 {phase}，当前 {session.phase}")

    def test_user_response_carries_lesson_context(
        self, recording_orchestrator, recording_llm
    ):
        """用户插话时，回应者 prompt 必须带上「正在讲的知识点」和最近发言。"""
        ot = recording_orchestrator
        session = ot.start("列表与循环")
        self._advance_until(ot, session, Phase.LECTURE)
        ot.next_turn(session)  # 讲第一段

        turn = ot.next_turn(session, "索引为什么从 0 开始？")

        assert turn is not None
        assert turn.counted is False
        assert turn.speaker == Speaker.LECTURER
        system = recording_llm.last_system
        assert "正在讲的知识点" in system
        assert "最近几条发言" in system
        assert "索引为什么从 0 开始" in system

    def test_student_prompt_carries_previous_turns(
        self, recording_orchestrator, recording_llm
    ):
        """学生发言要能看到前面几条，否则讨论会变成各说各的。"""
        ot = recording_orchestrator
        session = ot.start("列表与循环")
        self._advance_until(ot, session, Phase.DISCUSSION)

        prompt = ""
        for _ in range(10):
            ot.next_turn(session)
            prompt = recording_llm.last_user_message
            if "上一条发言" in prompt:
                break

        assert "上一条发言" in prompt
        assert "前面几条发言" in prompt
        assert "不要重复前面已经说过的观点" in prompt

    def test_question_follows_last_lecture_chunk(
        self, recording_orchestrator, recording_llm
    ):
        """提问老师要针对刚讲完的那一块，而不是每次问答同一个块。"""
        ot = recording_orchestrator
        session = ot.start("列表与循环")
        self._advance_until(ot, session, Phase.QUESTION)
        last_chunk = ot._state(session).plan[-1][0]

        ot.next_turn(session)

        prompt = recording_llm.last_user_message
        assert "当前知识块" in prompt
        assert last_chunk.text.strip()[:20] in prompt
        assert "避免重复主讲已经说过的原话" in prompt



class TestSessionIsolation:
    """两节课同时推进时互不干扰。

    编排状态原先挂在 Orchestrator 实例上，第二个标签页点「开始上课」会把
    第一个标签页的讲解游标和讨论计数一起清掉，表现为「课讲到一半突然从头讲」。
    """

    def test_new_session_does_not_reset_running_one(self, recording_orchestrator):
        ot = recording_orchestrator
        first = ot.start("列表与循环")
        ot.next_turn(first)  # 开场
        ot.next_turn(first)  # 讲第 1 段
        cursor_before = ot._state(first).cursor
        assert cursor_before == 1

        second = ot.start("Python 函数")  # 另开一节课
        ot.next_turn(second)  # 第二节的开场

        ot.next_turn(first)  # 第一节继续讲
        assert ot._state(first).cursor == cursor_before + 1
        assert first.phase == Phase.LECTURE
        # 第二节自己的计划还没开始，不受第一节游标影响
        assert ot._state(second).cursor == 0
        assert first.id != second.id


class TestProgressLabel:
    """主讲回合带进度标签，前端用来显示「正在讲第几个知识点」。"""

    def test_lecturer_turn_carries_progress(self, recording_orchestrator):
        ot = recording_orchestrator
        session = ot.start("列表与循环")
        intro = ot.next_turn(session)
        assert intro.progress is None  # 开场不是讲解回合

        turn = ot.next_turn(session)
        assert turn.speaker == Speaker.LECTURER
        assert turn.progress is not None
        assert turn.progress.startswith("知识点 1/")
        assert "·" in turn.progress

    def test_other_speakers_have_no_progress(self, recording_orchestrator):
        ot = recording_orchestrator
        session = ot.start("列表与循环")
        for _ in range(40):  # 推到整节课结束
            turn = ot.next_turn(session)
            if turn is None:
                break
            if turn.speaker != Speaker.LECTURER or turn.phase != Phase.LECTURE:
                assert turn.progress is None


class TestSummaryFallback:
    """模型返回空 JSON 时不能崩。

    回归用例：_fallback_summary 返回 3 项，调用方曾按 4 项解包，
    真模型偶尔返回 {} 时会抛 ValueError（线上表现为 500）。
    """

    def test_empty_model_json_falls_back_without_crashing(self, kb):
        class EmptyLLM(LLMClient):
            def chat_json(self, system, messages, json_mode=True):
                return {}

        ot = Orchestrator(EmptyLLM("http://x", "k", "m"), kb, Agents())
        session = ot.start("列表与循环")
        ot.next_turn(session)
        ot.next_turn(session)
        session.phase = Phase.ENDED
        summary = ot.finish(session)
        assert summary.knowledge_points, "兜底总结应有知识点"
        assert summary.key_points
        assert summary.common_mistakes
        assert summary.sources == [] or all(
            s in kb.all_sources() for s in summary.sources
        )
        assert summary.weak_areas == []  # 用户没发言，不能编造


class TestLectureDedupe:
    """同一知识块拆成多段讲时，后面几段必须知道前面讲过什么。

    回归用例：真模型实测「列表索引与切片」（困难，拆 3 段）第 2、3 段
    与第 1 段内容几乎完全相同——因为 prompt 只说「第 N/3 部分」，
    没告诉它前面讲过什么。
    """

    def _lecture_prompts(self, orch, session, count: int = 4) -> list[str]:
        """驱动到第 count 个主讲回合，返回每个主讲 prompt 的 user 消息。"""
        prompts: list[str] = []
        guard = 0
        while len(prompts) < count and guard < 40:
            guard += 1
            turn = orch.next_turn(session)
            if turn is None:
                break
            if turn.speaker == Speaker.LECTURER:
                prompts.append(orch.llm.last_user_message)
        return prompts

    def test_first_part_has_no_covered_block(self, recording_orchestrator):
        session = recording_orchestrator.start("列表与循环")
        prompts = self._lecture_prompts(recording_orchestrator, session, count=2)
        assert len(prompts) >= 2
        # 第 1 块只有 1 段，prompt 里不该出现「已经讲过」
        assert "已经讲过的内容" not in prompts[0]

    def test_second_part_carries_previous_summary(self, recording_orchestrator):
        session = recording_orchestrator.start("列表与循环")
        prompts = self._lecture_prompts(recording_orchestrator, session, count=3)
        assert len(prompts) >= 3, "应至少推进到困难块的第 2 段"
        # 困难块第 2 段：必须带上第 1 段的要点，且明确要求不要重复
        assert "已经讲过的内容" in prompts[2]
        assert "禁止把上面已有的句子再写一遍" in prompts[2]
        assert "这句话只用来占位，验证上下文拼接。" in prompts[2]

    def test_covered_grows_per_chunk(self, recording_orchestrator):
        session = recording_orchestrator.start("列表与循环")
        state = recording_orchestrator._state(session)
        self._lecture_prompts(recording_orchestrator, session, count=3)
        assert state.covered, "讲过的要点应记录下来"
        assert all(isinstance(v, list) and v for v in state.covered.values())


class TestPerSessionKb:
    """每节课可以挂自己的讲义（AI 备课 / 用户材料），互不干扰。

    回归用例：原先 kb 是全局单例，且 source 前缀写死成 python/，
    换讲义后总结里的来源过滤会把所有引用都丢掉。
    """

    MATERIAL_A = "## 列表\n列表可以装多个值。\n\n## 循环\nfor 用来重复。\n"
    MATERIAL_B = "## 字典\n字典是键值对。\n\n## 集合\n集合自动去重。\n"

    def test_sessions_use_their_own_kb(self, kb, agents, recording_llm):
        from app.knowledge import KnowledgeBase

        ot = Orchestrator(recording_llm, kb, agents)
        kb_a = KnowledgeBase.from_text(self.MATERIAL_A, source_prefix="python")
        kb_b = KnowledgeBase.from_text(self.MATERIAL_B, source_prefix="AI 备课")

        s_a = ot.start("列表", kb=kb_a)
        s_b = ot.start("字典", kb=kb_b)

        assert ot.kb_for(s_a) is kb_a
        assert ot.kb_for(s_b) is kb_b
        assert ot.kb_for(s_a).all_sources() == ["python/列表", "python/循环"]
        assert ot.kb_for(s_b).all_sources() == ["AI 备课/字典", "AI 备课/集合"]

    def test_lecture_sources_follow_session_kb(self, kb, agents, recording_llm):
        from app.knowledge import KnowledgeBase

        ot = Orchestrator(recording_llm, kb, agents)
        kb_b = KnowledgeBase.from_text(self.MATERIAL_B, source_prefix="AI 备课")
        session = ot.start("字典", kb=kb_b)

        turn = ot.next_turn(session)  # 开场
        assert turn is not None
        turn = ot.next_turn(session)  # 第一段讲解
        assert turn is not None
        assert turn.sources == ["AI 备课/字典"]

    def test_default_kb_untouched(self, kb, agents, recording_llm):
        ot = Orchestrator(recording_llm, kb, agents)
        session = ot.start("列表与循环")
        assert ot.kb_for(session) is kb


class TestQuiz:
    """C1 课后小测：出题兜底、判分兜底、错题并入总结。

    回归动机：小测的价值在于「真实作答」——判分失败时不能把对的判成错的，
    错题也必须真的出现在总结里，否则小测就只是个装饰。
    """

    class DictLLM(LLMClient):
        """返回固定 JSON 的假模型。"""

        def __init__(self, payload):
            super().__init__(base_url="http://fake.local", api_key="fake", model="fake")
            self.payload = payload

        def chat_json(self, system, messages, json_mode=True):
            return self.payload

    class BoomLLM(LLMClient):
        """每次都失败的假模型，用来验证本地兜底判分。"""

        def chat_json(self, system, messages, json_mode=True):
            raise RuntimeError("model down")

    TWO_QUESTIONS = Quiz(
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

    def test_make_quiz_uses_model_questions(self, kb):
        llm = self.DictLLM(
            {
                "questions": [
                    {
                        "id": "q1",
                        "kind": "choice",
                        "question": "for 循环遍历列表用什么关键字？",
                        "options": ["A. for", "B. while"],
                        "answer": "A",
                        "point": "for 循环遍历列表",
                    }
                ]
            }
        )
        ot = Orchestrator(llm, kb, Agents())
        session = ot.start("列表与循环")
        ot.next_turn(session)

        quiz = ot.make_quiz(session)

        assert len(quiz.questions) == 1
        assert quiz.questions[0].answer == "A"
        assert quiz.questions[0].point

    def test_make_quiz_falls_back_when_model_returns_nothing(self, kb):
        ot = Orchestrator(self.DictLLM({}), kb, Agents())
        session = ot.start("列表与循环")
        ot.next_turn(session)

        quiz = ot.make_quiz(session)

        assert quiz.questions, "模型没给题时必须兜底出题，页面不能空"
        assert quiz.questions[0].answer

    def test_grade_quiz_falls_back_to_local_compare(self, kb):
        ot = Orchestrator(self.BoomLLM("http://x", "k", "m"), kb, Agents())
        session = ot.start("列表与循环")

        result = ot.grade_quiz(session, self.TWO_QUESTIONS, ["b", "0, 1, 2"])

        assert result.score == 2, "判分模型挂了也不能把正确答案判错"
        assert result.total == 2
        assert result.weak_points == []

    def test_grade_quiz_reports_wrong_points(self, kb):
        ot = Orchestrator(self.BoomLLM("http://x", "k", "m"), kb, Agents())
        session = ot.start("列表与循环")

        result = ot.grade_quiz(session, self.TWO_QUESTIONS, ["A", "while"])

        assert result.score == 0
        assert set(result.weak_points) == {"列表索引与切片", "range 函数"}
        assert all(item.feedback for item in result.items)

    def test_finish_merges_quiz_weak_points(self, kb):
        ot = Orchestrator(self.DictLLM({}), kb, Agents())
        session = ot.start("列表与循环")
        ot.next_turn(session)
        session.phase = Phase.ENDED

        quiz_result = QuizResult(
            score=0,
            total=1,
            items=[],
            weak_points=["range 函数"],
        )
        summary = ot.finish(session, quiz_result)

        assert "range 函数" in summary.common_mistakes
        assert "range 函数" in summary.weak_areas

class TestExplainMore:
    """「再讲细一点」：不推进游标、不计预算、ENDED 后不允许。"""

    class ExplainLLM(LLMClient):
        def __init__(self) -> None:
            super().__init__(
                base_url="http://fake.local", api_key="fake", model="fake"
            )
            self.prompts: list[str] = []
            self.index = 0

        def chat_json(self, system: str, messages: list[dict]) -> dict:
            self.prompts.append(messages[-1]["content"])
            reply = (
                "换个例子再讲一遍。\n这里是最容易错的地方。"
                if self.index > 0
                else "第一段讲解。\n第二段讲解。"
            )
            self.index += 1
            return {"text": reply, "sources": []}

    def _orch(self, kb):
        llm = self.ExplainLLM()
        return Orchestrator(llm, kb, Agents()), llm

    def test_explain_does_not_advance_cursor(self, kb):
        ot, _ = self._orch(kb)
        session = ot.start("列表与循环")
        ot.next_turn(session)  # 开场
        before = len(session.turns)
        state = ot._state(session)
        cursor_before = state.cursor

        turn = ot.explain_more(session)

        assert turn.speaker == Speaker.LECTURER
        assert turn.counted is False
        assert turn.progress.startswith("补充讲解")
        assert len(session.turns) == before + 1
        assert state.cursor == cursor_before

    def test_explain_after_ended_raises(self, kb):
        ot, _ = self._orch(kb)
        session = ot.start("列表与循环")
        ot.next_turn(session)
        session.phase = Phase.ENDED
        with pytest.raises(LLMError):
            ot.explain_more(session)

    def test_explain_prompt_forbids_repeating(self, kb):
        ot, llm = self._orch(kb)
        session = ot.start("列表与循环")
        ot.next_turn(session)
        ot.next_turn(session)
        ot.explain_more(session)
        prompt = llm.prompts[-1]
        assert "再讲细一点" in prompt
        assert "不要原样重复" in prompt
class TestIntroUsesTopic:
    """开场白必须围绕课程主题：曾把示例「Python 的列表与循环」写进 system，模型照抄。"""

    def test_intro_prompt_carries_topic(self, recording_llm):
        ot = Orchestrator(recording_llm, None, Agents())
        session = ot.start("Python 字典")
        system, messages, _ = ot._build_prompt(session, Speaker.ORCHESTRATOR)
        merged = system + "\n" + messages[0]["content"]

        assert "Python 字典" in merged
        assert "列表与循环" not in merged  # 示例字样不许再出现，否则模型会照抄

class TestEmptyTextFallback:
    """回归：模型返回缺失/空白 text 时，回合正文必须兜底，绝不出现空气泡。

    复现：旧实现只在 SUMMARIZER 时用 _SUMMARY_LEAD 兜底，主讲/总控/提问/学生
    拿到空 text 会原样写入 AgentTurn，前端渲染出空白气泡。
    """

    class BlankLLM(LLMClient):
        """模拟模型只返回空正文（缺 text 或 text 为空）。"""

        def chat_json(self, system, messages, json_mode=True):
            return {"text": ""}

    def _run(self, kb, agents):
        ot = Orchestrator(self.BlankLLM("http://x", "k", "m"), kb, agents)
        session = ot.start("列表与循环")
        turns = []
        for _ in range(80):
            t = ot.next_turn(session)
            if t is None:
                break
            turns.append(t)
        return ot, session, turns

    def test_no_empty_turn_text_any_speaker(self, kb, agents):
        """经 _emit_turn 产出的正常发言回合（counted=True）正文都必须非空。

        话题刷新回合（_do_refresh 生成的 QUESTIONER，counted=False）不在本次
        _emit_turn 容错范围内，故这里只校验 counted 的正常发言回合。
        """
        _ot, _session, turns = self._run(kb, agents)
        assert turns, "应至少产生一个回合"
        empty = [
            f"{t.speaker.value}/{t.phase.value}"
            for t in turns
            if t.counted and not t.text.strip()
        ]
        assert not empty, f"存在空正文回合：{empty}"

    def test_lecturer_fallback_uses_chunk_text(self, kb, agents):
        """主讲空正文时优先用当前讲义片段兜底（而非通用话术）。"""
        ot = Orchestrator(self.BlankLLM("http://x", "k", "m"), kb, agents)
        session = ot.start("列表与循环")
        lect = None
        chunk = None
        for _ in range(6):
            t = ot.next_turn(session)
            if t is not None and t.speaker == Speaker.LECTURER:
                lect = t
                chunk = ot._current_chunk(session)  # 主讲刚生成，cursor-1 即该主讲所用块
                break
        assert lect is not None and lect.text.strip(), "主讲回合正文不应为空"
        assert chunk is not None
        frag = "".join((chunk.text or "").split())[:8]
        assert frag and frag in "".join(lect.text.split()), "主讲兜底应取自当前讲义片段"


class TestQuizReviewSources:
    """错题讲义复习：错题返回 point + 匹配到的讲义来源；答对不变；匹配不到不编造。"""

    class BoomLLM(LLMClient):
        """判分模型失败 → 走本地字符串比对，便于稳定构造对错。"""

        def chat_json(self, system, messages, json_mode=True):
            raise RuntimeError("down")

    def _quiz(self):
        return Quiz(
            questions=[
                QuizQuestion(
                    id="q1",
                    kind="choice",
                    question="负索引 -1 指向哪个元素？",
                    options=["A. 第一个", "B. 最后一个"],
                    answer="B",
                    point="列表索引与切片",
                ),
                QuizQuestion(
                    id="q2",
                    kind="blank",
                    question="一个知识库里根本不存在的题目",
                    answer="zzz",
                    point="完全不存在的知识点ZZZ",
                ),
            ]
        )

    def test_wrong_items_carry_point_and_matched_source(self, kb, agents):
        ot = Orchestrator(self.BoomLLM("http://x", "k", "m"), kb, agents)
        session = ot.start("列表与循环")
        result = ot.grade_quiz(session, self._quiz(), ["A", "yyy"])  # 两题都错
        items = {i.id: i for i in result.items}
        kb_sources = set(kb.all_sources())
        # q1：错题，point 透传，source 必须命中当前会话知识库的真实来源
        assert items["q1"].correct is False
        assert items["q1"].point == "列表索引与切片"
        assert items["q1"].source and items["q1"].source in kb_sources
        # q2：point/题干在知识库匹配不到 → source 为空（禁止编造）
        assert items["q2"].correct is False
        assert items["q2"].source == ""

    def test_correct_item_keeps_behavior(self, kb, agents):
        ot = Orchestrator(self.BoomLLM("http://x", "k", "m"), kb, agents)
        session = ot.start("列表与循环")
        result = ot.grade_quiz(session, self._quiz(), ["B", "zzz"])  # 两题都对
        items = {i.id: i for i in result.items}
        assert items["q1"].correct is True
        assert items["q1"].expected == "B"
        # 答对题不应因复习功能报错/丢字段（表现保持）
        assert result.score == 2

    def test_match_source_returns_empty_when_not_found(self, kb, agents):
        ot = Orchestrator(self.BoomLLM("http://x", "k", "m"), kb, agents)
        session = ot.start("列表与循环")
        q = QuizQuestion(
            id="qx", kind="blank", question="无关问题", answer="a", point="不存在的点"
        )
        assert ot._match_quiz_source(session, q) == ""


def test_non_string_turn_text_uses_fallback(kb, agents):
    class InvalidTextLLM(LLMClient):
        def chat_json(self, system, messages, json_mode=True):
            return {"text": self.value}

    llm = InvalidTextLLM("http://example.invalid", "unused", "mock")
    for invalid in (None, 123, [], ["text"]):
        llm.value = invalid
        orchestrator = Orchestrator(llm, kb, agents)
        session = orchestrator.start("列表与循环")
        orchestrator.next_turn(session)
        lecture = orchestrator.next_turn(session)
        assert lecture.speaker == Speaker.LECTURER
        assert lecture.text.strip()


def test_quiz_source_prefers_full_title(agents, recording_llm):
    kb = KnowledgeBase.from_text(
        "## 列表\n\n列表可以存放多个值。\n\n"
        "## 列表索引与切片\n\n负索引从末尾计数。\n",
        source_prefix="demo",
    )
    orchestrator = Orchestrator(recording_llm, kb, agents)
    session = orchestrator.start("列表")
    question = QuizQuestion(
        id="q1", question="负索引怎么用？", point="列表索引与切片"
    )
    assert orchestrator._match_quiz_source(session, question) == "demo/列表索引与切片"


def test_lecture_timeout_retries_same_part(kb, agents, recording_llm, monkeypatch):
    orch = Orchestrator(recording_llm, kb, agents)
    session = orch.start("列表与循环")
    orch.next_turn(session)
    chat_json = recording_llm.chat_json
    prompts = []

    def fail_once(system, messages):
        prompts.append(messages)
        if len(prompts) == 1:
            raise LLMError("simulated timeout")
        return chat_json(system, messages)

    monkeypatch.setattr(recording_llm, "chat_json", fail_once)
    with pytest.raises(LLMError, match="simulated timeout"):
        orch.next_turn(session)
    assert len(session.turns) == 1
    turn = orch.next_turn(session)
    assert turn.progress.startswith("知识点 1/")
    assert prompts[0] == prompts[1]


@pytest.mark.parametrize("bad_text", [None, " ", 123])
def test_discussion_refresh_falls_back_to_its_own_handout(kb, agents, recording_llm, monkeypatch, bad_text):
    orch = Orchestrator(recording_llm, kb, agents)
    session = orch.start("列表与循环")
    while not (session.phase == Phase.DISCUSSION and orch._should_refresh(session)):
        assert orch.next_turn(session) is not None
    monkeypatch.setattr(
        recording_llm, "chat_json", lambda *_: {"text": bad_text, "sources": ["fake"]}
    )
    turn = orch.next_turn(session)
    assert turn.phase == Phase.DISCUSSION
    assert turn.speaker == Speaker.QUESTIONER
    assert not turn.counted
    assert len(turn.sources) == 1 and turn.sources[0] in kb.all_sources()
    assert turn.sources[0].rsplit("/", 1)[-1] in turn.text


def test_empty_reply_to_student_is_reported(kb, agents, recording_llm, monkeypatch):
    orch = Orchestrator(recording_llm, kb, agents)
    session = orch.start("列表与循环")
    monkeypatch.setattr(recording_llm, "chat_json", lambda *_: {"text": None})
    reply = orch.next_turn(session, "第一个元素的索引是多少？")
    assert not reply.counted
    assert "再问一次" in reply.text


@pytest.mark.parametrize("topic,allows_code", [("中国古代诗歌", False), ("Python 列表与切片", True)])
def test_generated_lesson_applies_code_policy_to_turns(topic, allows_code, kb, agents, recording_llm, monkeypatch):
    material = KnowledgeBase.from_text(
        "## 本节知识点\n\n这是供讲解和回答问题的讲义正文。", source_prefix="AI 备课"
    )
    orch = Orchestrator(recording_llm, kb, agents)
    session = orch.start(topic, kb=material)
    payload = {"text": "可以结合这个例子理解。\n\n```python\nprint(42)\n```"}
    monkeypatch.setattr(recording_llm, "chat_json", lambda *_: payload)
    opening = orch.next_turn(session)
    lecture = orch.next_turn(session)
    reply = orch.next_turn(session, "再举一个例子？")
    explanation = orch.explain_more(session)
    for turn in (opening, lecture, reply, explanation):
        assert ("print(42)" in turn.text) is allows_code
