"""FastAPI 后端接口。

提供备课、创建会话、单步推进、总结、小测、补充讲解、来源、回放、课程历史等接口。
会话在内存里推进，同时按需落盘到 data/history/<sid>.json：进程重启后历史课程
仍然可以打开复习（进行中的课也能接着上，讲解游标一并恢复）。
前端静态文件由本应用直接托管。
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime
from pathlib import Path

from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app.agents import Agents
from app.config import FRONTEND_DIR, PROJECT_ROOT, Settings
from app.knowledge import KnowledgeBase
from app.llm import LLMClient, LLMError
from app.orchestrator import Orchestrator
from app.prepare import LessonPreparer, OutlineItem
from app.schemas import Phase, Quiz, QuizQuestion, QuizResult, Session, Summary
from app.store import SessionStore


class _SessionRequest(BaseModel):
    """创建会话请求体。"""

    topic: str


class _StepRequest(BaseModel):
    """单步推进请求体，input 可选。"""

    input: str | None = None


class _OutlineRequest(BaseModel):
    """生成大纲请求体。"""

    topic: str
    keywords: str = ""
    level: str = "零基础"
    minutes: int = 20


class _OutlineItemIn(BaseModel):
    """前端确认后回传的大纲条目。"""

    title: str
    difficulty: str = "中等"
    points: list[str] = []


class _LessonRequest(BaseModel):
    """按大纲生成整节课请求体。"""

    topic: str
    outline: list[_OutlineItemIn]
    level: str = "零基础"


class _QuizSubmitRequest(BaseModel):
    """提交小测答案：按题目顺序给出的作答文本。"""

    answers: list[str] = []


class _PracticeRequest(BaseModel):
    """错题「再练一道」请求：指定要再练的原题 id。"""

    qid: str


class _PracticeSubmitRequest(BaseModel):
    """错题「再练一道」作答：practice_id 与所选答案。"""

    practice_id: str
    answer: str = ""


def _history_dir() -> Path:
    """历史课程目录：默认 data/history，可用 HISTORY_DIR 覆盖。"""
    raw = os.environ.get("HISTORY_DIR", "").strip()
    return Path(raw).expanduser().resolve() if raw else PROJECT_ROOT / "data" / "history"


def _build_record(app: FastAPI, sid: str) -> dict:
    """把一节课的当前状态拼成可落盘的记录。"""
    session: Session = app.state.sessions[sid]
    orch: Orchestrator = app.state.orchestrator
    summary: Summary | None = app.state.summaries.get(sid)
    quiz: Quiz | None = app.state.quizzes.get(sid)
    quiz_result: QuizResult | None = app.state.quiz_results.get(sid)

    state: dict = {}
    export = getattr(orch, "export_state", None)
    if callable(export):
        try:
            state = export(session)
        except Exception:  # 落盘失败不能影响正常上课
            state = {}

    return {
        "id": sid,
        "topic": session.topic,
        "created_at": app.state.created_at.get(sid),
        "session": session.model_dump(mode="json"),
        "state": state,
        "material": app.state.materials.get(sid),
        "summary": summary.model_dump(mode="json") if summary else None,
        "quiz": quiz.model_dump(mode="json") if quiz else None,
        "quiz_result": quiz_result.model_dump(mode="json") if quiz_result else None,
    }


def _persist(app: FastAPI, sid: str) -> None:
    """保存一节课；任何异常都吞掉并记日志，不能因为写磁盘失败把课上崩。"""
    store: SessionStore | None = getattr(app.state, "store", None)
    if store is None or sid not in app.state.sessions:
        return
    try:
        store.save(_build_record(app, sid))
    except Exception as exc:  # noqa: BLE001 - 落盘是尽力而为
        logging.getLogger("classroom.store").warning("保存课程失败 sid=%s: %s", sid, exc)


def _restore_history(app: FastAPI) -> None:
    """启动时把历史课程读回内存，重启后仍能打开复习。"""
    store: SessionStore | None = getattr(app.state, "store", None)
    orch: Orchestrator = app.state.orchestrator
    if store is None:
        return
    restored = 0
    for item in store.list():
        sid = item.get("id")
        if not sid:
            continue
        record = store.load(sid)
        if not record or not record.get("session"):
            continue
        try:
            session = Session.model_validate(record["session"])
        except Exception:  # 旧格式/坏记录跳过
            continue
        app.state.sessions[sid] = session
        if record.get("created_at"):
            app.state.created_at[sid] = record["created_at"]

        material = record.get("material") or None
        if material and material.get("text"):
            app.state.materials[sid] = material
            set_kb = getattr(orch, "set_kb", None)
            if callable(set_kb):
                try:
                    kb = KnowledgeBase.from_text(
                        material["text"],
                        source_prefix=material.get("source_prefix", "AI 备课"),
                    )
                    set_kb(sid, kb)
                except Exception:
                    pass

        restore = getattr(orch, "restore_state", None)
        if callable(restore) and record.get("state"):
            try:
                restore(session, record["state"])
            except Exception:
                pass

        if record.get("summary"):
            try:
                app.state.summaries[sid] = Summary.model_validate(record["summary"])
            except Exception:
                pass
        if record.get("quiz"):
            try:
                app.state.quizzes[sid] = Quiz.model_validate(record["quiz"])
            except Exception:
                pass
        if record.get("quiz_result"):
            try:
                app.state.quiz_results[sid] = QuizResult.model_validate(record["quiz_result"])
            except Exception:
                pass
        restored += 1
    if restored:
        logging.getLogger("classroom.store").info("已恢复 %d 节历史课程", restored)


def create_app(
    orchestrator: Orchestrator | None = None,
    preparer: LessonPreparer | None = None,
    store: SessionStore | None = None,
) -> FastAPI:
    """创建 FastAPI 应用。

    orchestrator 为 None 时按 config.Settings 构造默认 Orchestrator
    （LLMClient + KnowledgeBase + Agents）。
    preparer 为 None 时复用同一个 LLMClient 构造备课器。
    """
    app = FastAPI(title="多智能体互动课堂")

    # 日志：每个回合打印 speaker/字数/耗时，方便排错与统计（LOG_LEVEL=DEBUG 更详细）
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
    )

    # CORS 中间件：允许前端跨域访问
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    settings = Settings()
    injected = orchestrator is not None
    if orchestrator is None:
        llm = LLMClient(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            model=settings.llm_model,
        )
        kb = KnowledgeBase(settings.kb_path)
        agents = Agents()
        orchestrator = Orchestrator(llm, kb, agents)

    app.state.orchestrator = orchestrator
    if preparer is None:
        # 假 Orchestrator（测试用）可能不带 llm，这时不造备课器，
        # 相关接口明确返回 503，而不是在启动阶段崩掉。
        llm = getattr(orchestrator, "llm", None)
        preparer = LessonPreparer(llm) if llm is not None else None
    app.state.preparer = preparer
    app.state.sessions: dict[str, Session] = {}
    # 总结缓存：一节课只调一次 finish()，重复请求（刷新页面、重复点「下一步」）
    # 直接返回同一份结果，既不浪费模型调用，也保证总结内容稳定。
    app.state.summaries: dict[str, Summary] = {}
    # 小测缓存：题目只出一次（刷新页面不会换题），判分结果也只留一次
    app.state.quizzes: dict[str, Quiz] = {}
    app.state.quiz_results: dict[str, QuizResult] = {}
    # 错题「再练一道」：每会话的变式题（带服务端答案，绝不下发前端）
    app.state.practices: dict[str, dict[str, QuizQuestion]] = {}
    # 每节课的讲义快照（AI 备课的课重启后要靠它重建知识库）
    app.state.materials: dict[str, dict] = {}
    # 课程创建时间，写进历史列表
    app.state.created_at: dict[str, str] = {}
    # 课程存档：显式传入优先；注入了自定义 orchestrator（测试）时默认不落盘，
    # 避免测试写到真实 data/history 里。
    app.state.store = store if store is not None else (None if injected else SessionStore(_history_dir()))
    # 启动自检信息，供 /health 暴露（不含密钥）
    app.state.settings = settings

    missing = settings.missing_llm_fields()
    if missing:
        # 启动就把问题喊出来，别等评委点第一下才发现没配 key
        print(
            "[警告] 缺少环境变量：" + "、".join(missing)
            + "。课堂无法调用大模型，请检查 .env 或部署平台的环境变量配置。",
            flush=True,
        )

    # 把上一次运行留下的课程读回内存（重启不丢历史）
    _restore_history(app)

    @app.get("/health")
    def health(request: Request) -> dict:
        """健康检查：云托管平台（华为云）探活用，同时暴露配置自检结果。"""
        settings: Settings = request.app.state.settings
        orch: Orchestrator = request.app.state.orchestrator
        missing = settings.missing_llm_fields()
        return {
            "status": "ok" if not missing else "degraded",
            "llm_model": settings.llm_model or None,
            "llm_base_url": settings.llm_base_url or None,
            "missing_env": missing,
            "kb_sources": len(orch.kb.all_sources()),
            "sessions": len(request.app.state.sessions),
        }

    @app.post("/sessions", status_code=200)
    def create_session(req: _SessionRequest, request: Request) -> dict:
        """创建课堂会话，返回 session_id。"""
        topic = req.topic
        if not topic or not topic.strip():
            raise HTTPException(status_code=422, detail="topic 不能为空")
        session = request.app.state.orchestrator.start(topic)
        request.app.state.sessions[session.id] = session
        request.app.state.created_at[session.id] = datetime.now().astimezone().isoformat(
            timespec="seconds"
        )
        _persist(request.app, session.id)
        return {"session_id": session.id}

    @app.post("/prepare/outline")
    def prepare_outline(req: _OutlineRequest, request: Request) -> dict:
        """第一阶段备课：几个关键词 → 教学大纲（还没花正文的钱）。

        返回的 outline 每项带 parts（预计拆几段），前端据此展示课堂长度。
        """
        topic = (req.topic or "").strip()
        if not topic:
            raise HTTPException(status_code=422, detail="topic 不能为空")
        preparer: LessonPreparer | None = request.app.state.preparer
        if preparer is None:
            raise HTTPException(status_code=503, detail="未配置大模型，无法备课")
        try:
            outline = preparer.make_outline(
                topic, req.keywords, req.level, req.minutes
            )
        except LLMError as exc:
            raise HTTPException(status_code=503, detail=f"模型调用失败：{exc}") from exc
        return {
            "topic": topic,
            "outline": [item.to_dict() for item in outline],
            "parts": sum(item.parts for item in outline),
        }

    @app.post("/prepare/lesson")
    def prepare_lesson(req: _LessonRequest, request: Request) -> dict:
        """第二阶段备课：确认后的大纲 → 逐块生成正文 → 直接开一节新课。

        生成的讲义挂在这节课自己的知识库上（source 前缀「AI 备课」），
        不影响默认课程；返回 session_id 后前端就能开始上课。
        """
        topic = (req.topic or "").strip()
        if not topic:
            raise HTTPException(status_code=422, detail="topic 不能为空")
        outline = [
            OutlineItem.from_dict(item.model_dump()) for item in req.outline
        ]
        outline = [item for item in outline if item.title]
        if not outline:
            raise HTTPException(status_code=422, detail="大纲不能为空")

        preparer: LessonPreparer | None = request.app.state.preparer
        if preparer is None:
            raise HTTPException(status_code=503, detail="未配置大模型，无法备课")
        try:
            result = preparer.generate_material(topic, outline, req.level)
        except LLMError as exc:
            raise HTTPException(status_code=503, detail=f"模型调用失败：{exc}") from exc

        kb = KnowledgeBase.from_text(result.markdown, source_prefix="AI 备课")
        if not kb.all_chunks():
            raise HTTPException(status_code=503, detail="讲义生成失败，没有切出知识点")
        session = request.app.state.orchestrator.start(topic, kb=kb)
        request.app.state.sessions[session.id] = session
        # 记下这份讲义：重启后要靠它把知识库重建出来，历史课才能正常回看
        request.app.state.materials[session.id] = {
            "text": result.markdown,
            "source_prefix": "AI 备课",
        }
        request.app.state.created_at[session.id] = datetime.now().astimezone().isoformat(
            timespec="seconds"
        )
        _persist(request.app, session.id)
        return {
            "session_id": session.id,
            "markdown": result.markdown,
            "calls": result.calls,
            "parts": sum(item.parts for item in outline),
            "sources": kb.all_sources(),
        }

    @app.post("/sessions/{sid}/step")
    def step_session(
        sid: str,
        req: _StepRequest | None = None,
        request: Request = None,
    ) -> dict:
        """推进一个回合。

        未知 sid 返回 404；input 空白返回 422；
        next_turn 返回 None（已 ENDED）时返回 {"done": true}；
        否则返回该 AgentTurn 的 JSON。
        """
        sessions: dict[str, Session] = request.app.state.sessions
        if sid not in sessions:
            raise HTTPException(status_code=404, detail="session not found")
        session = sessions[sid]

        user_input = req.input if req else None
        if user_input is not None and not user_input.strip():
            raise HTTPException(status_code=422, detail="input 不能为空白")

        try:
            if user_input is not None and user_input.strip():
                turn = request.app.state.orchestrator.next_turn(session, user_input)
            else:
                turn = request.app.state.orchestrator.next_turn(session, None)
        except LLMError as exc:
            # 模型侧故障（限流/超时/返回异常）统一转 503，前端可提示「稍后重试」，
            # 会话状态保持在该回合之前，重试即可继续。
            raise HTTPException(status_code=503, detail=f"模型调用失败：{exc}") from exc

        if turn is None:
            _persist(request.app, sid)
            return {"done": True}
        _persist(request.app, sid)
        return turn.model_dump(mode="json")

    @app.get("/sessions/{sid}/summary")
    def get_summary(sid: str, request: Request) -> dict:
        """获取课堂总结。

        未知 sid 返回 404；课程尚未进入 ENDED 返回 409。
        finish() 只允许在课程结束后调用，之后不会再产出任何 AgentTurn
        （next_turn 在 ENDED 阶段一律返回 None）。
        """
        sessions: dict[str, Session] = request.app.state.sessions
        if sid not in sessions:
            raise HTTPException(status_code=404, detail="session not found")
        session = sessions[sid]
        if session.phase != Phase.ENDED:
            raise HTTPException(
                status_code=409, detail="课程尚未结束，暂不能生成总结"
            )
        cached: Summary | None = request.app.state.summaries.get(sid)
        if cached is not None:
            return cached.model_dump(mode="json")
        try:
            quiz_result = request.app.state.quiz_results.get(sid)
            if quiz_result is None:
                summary: Summary = request.app.state.orchestrator.finish(session)
            else:
                summary = request.app.state.orchestrator.finish(session, quiz_result)
        except LLMError as exc:
            raise HTTPException(status_code=503, detail=f"模型调用失败：{exc}") from exc
        request.app.state.summaries[sid] = summary
        _persist(request.app, sid)
        return summary.model_dump(mode="json")

    @app.get("/sessions/{sid}/quiz")
    def get_quiz(sid: str, request: Request) -> dict:
        """课后小测：出 3 道题（首次生成后缓存，刷新不会换题）。

        课堂至少产生过一个回合才允许出题；未结束也可以出（讲完一节就能测）。
        """
        sessions: dict[str, Session] = request.app.state.sessions
        if sid not in sessions:
            raise HTTPException(status_code=404, detail="session not found")
        session = sessions[sid]
        if not session.turns:
            raise HTTPException(status_code=409, detail="课堂还没开始，暂不能出题")
        cached: Quiz | None = request.app.state.quizzes.get(sid)
        if cached is None:
            try:
                cached = request.app.state.orchestrator.make_quiz(session)
            except LLMError as exc:
                raise HTTPException(
                    status_code=503, detail=f"模型调用失败：{exc}"
                ) from exc
            if not cached.questions:
                raise HTTPException(status_code=503, detail="出题失败，请重试")
            request.app.state.quizzes[sid] = cached
        return cached.model_dump(mode="json")

    @app.post("/sessions/{sid}/explain")
    def explain_more(sid: str, request: Request) -> dict:
        """「再讲细一点」：针对当前知识点补充讲解，不推进进度、不计预算。"""
        sessions: dict[str, Session] = request.app.state.sessions
        if sid not in sessions:
            raise HTTPException(status_code=404, detail="session not found")
        session = sessions[sid]
        if not session.turns:
            raise HTTPException(status_code=409, detail="课堂还没开始")
        try:
            turn = request.app.state.orchestrator.explain_more(session)
        except LLMError as exc:
            raise HTTPException(status_code=503, detail=f"模型调用失败：{exc}") from exc
        _persist(request.app, sid)
        return turn.model_dump(mode="json")

    @app.get("/sessions/{sid}/source")
    def get_source(sid: str, name: str = "", request: Request = None) -> dict:
        """取某个来源的讲义原文，供前端「点来源看原文」用。"""
        sessions: dict[str, Session] = request.app.state.sessions
        if sid not in sessions:
            raise HTTPException(status_code=404, detail="session not found")
        if not name.strip():
            raise HTTPException(status_code=422, detail="name 不能为空")
        orch = request.app.state.orchestrator
        kb = orch.kb_for(sessions[sid])
        for chunk in kb.all_chunks():
            if chunk.source == name:
                return {
                    "source": chunk.source,
                    "title": chunk.source.rsplit("/", 1)[-1],
                    "difficulty": getattr(chunk, "difficulty", ""),
                    "text": chunk.text,
                }
        raise HTTPException(status_code=404, detail="没有这个来源")

    @app.get("/sessions/{sid}/concept-map")
    def concept_map(sid: str, request: Request) -> dict:
        """课内概念图：课题为中心，节点=当前会话知识库的真实知识块标题。

        只读知识库、不调用模型；节点与来源都取自真实 chunk，杜绝编造关系。
        """
        sessions: dict[str, Session] = request.app.state.sessions
        if sid not in sessions:
            raise HTTPException(status_code=404, detail="session not found")
        session = sessions[sid]
        kb = request.app.state.orchestrator.kb_for(session)
        nodes: list[dict] = []
        seen: set[str] = set()
        for chunk in kb.all_chunks():
            title = chunk.source.rsplit("/", 1)[-1]
            if not title or title in seen:
                continue
            seen.add(title)
            nodes.append({"title": title, "source": chunk.source})
        return {"topic": session.topic, "center": session.topic, "nodes": nodes}

    @app.post("/sessions/{sid}/quiz/practice")
    def start_practice(sid: str, req: _PracticeRequest, request: Request) -> dict:
        """错题「再练一道」：仅当该题确实答错，围绕同知识点生成变式选择题。

        原答案保存在服务端、绝不下发前端；模型出题失败返回 503（前端提示重试）。
        """
        sessions: dict[str, Session] = request.app.state.sessions
        if sid not in sessions:
            raise HTTPException(status_code=404, detail="session not found")
        session = sessions[sid]
        quiz: Quiz | None = request.app.state.quizzes.get(sid)
        result: QuizResult | None = request.app.state.quiz_results.get(sid)
        if quiz is None or result is None:
            raise HTTPException(status_code=409, detail="请先完成小测")
        item = next((it for it in result.items if it.id == req.qid), None)
        if item is None:
            raise HTTPException(status_code=404, detail="没有这道题")
        if item.correct:
            raise HTTPException(status_code=409, detail="这道题答对了，无需再练")
        question = next((q for q in quiz.questions if q.id == req.qid), None)
        if question is None:
            raise HTTPException(status_code=404, detail="没有这道题")
        try:
            practice = request.app.state.orchestrator.make_practice(session, question)
        except LLMError as exc:
            raise HTTPException(
                status_code=503, detail=f"出题失败，请重试：{exc}"
            ) from exc
        pid = uuid4().hex
        bank = request.app.state.practices.setdefault(sid, {})
        if len(bank) >= 16:
            bank.pop(next(iter(bank)))
        bank[pid] = practice
        return {
            "practice_id": pid,
            "id": req.qid,
            "question": practice.question,
            "options": practice.options,
            "point": practice.point,
            "source": item.source,
        }

    @app.post("/sessions/{sid}/quiz/practice/submit")
    def submit_practice(
        sid: str, req: _PracticeSubmitRequest, request: Request
    ) -> dict:
        """判「再练一道」：服务端校验题目归属并判分，不影响原小测成绩。"""
        sessions: dict[str, Session] = request.app.state.sessions
        if sid not in sessions:
            raise HTTPException(status_code=404, detail="session not found")
        practice = request.app.state.practices.get(sid, {}).get(req.practice_id)
        if practice is None:
            raise HTTPException(status_code=404, detail="练习不存在或已过期")

        answer = req.answer.strip().upper()
        if answer not in "ABCD"[: len(practice.options)] or len(answer) != 1:
            raise HTTPException(status_code=422, detail="请选择题目提供的一个选项。")
        correct = answer == practice.answer
        lead = "答对了。" if correct else f"正确答案是 {practice.answer}。"
        return {
            "practice_id": req.practice_id,
            "correct": correct,
            "answer": practice.answer,
            "feedback": lead + practice.explanation,
        }

    @app.post("/sessions/{sid}/quiz/submit")
    def submit_quiz(
        sid: str,
        req: _QuizSubmitRequest,
        request: Request,
    ) -> dict:
        """判分：返回总分、每题对错与一句反馈，并把错题记为该会话的薄弱点。

        判分后立刻让总结缓存失效，这样再取总结时错题会被并入「高频错题」与
        「个人薄弱项」——证据来自真实作答，而不是模型猜的。
        """
        sessions: dict[str, Session] = request.app.state.sessions
        if sid not in sessions:
            raise HTTPException(status_code=404, detail="session not found")
        session = sessions[sid]
        quiz: Quiz | None = request.app.state.quizzes.get(sid)
        if quiz is None:
            raise HTTPException(status_code=409, detail="还没有出题，请先获取小测")
        try:
            result: QuizResult = request.app.state.orchestrator.grade_quiz(
                session, quiz, list(req.answers or [])
            )
        except LLMError as exc:
            raise HTTPException(status_code=503, detail=f"模型调用失败：{exc}") from exc
        request.app.state.quiz_results[sid] = result
        request.app.state.practices.pop(sid, None)
        request.app.state.summaries.pop(sid, None)
        _persist(request.app, sid)
        return result.model_dump(mode="json")


    @app.post("/sessions/{sid}/end")
    def end_session(sid: str, request: Request) -> dict:
        """提前下课：立刻把会话推进到 ENDED，之后不再产出任何回合。

        演示/试讲时用来跳过剩下的讲解与讨论——总结基于「已经发生的回合」生成，
        所以下课不会凭空编造没讲过的内容。幂等：已 ENDED 再调一次仍返回 done。
        """
        sessions: dict[str, Session] = request.app.state.sessions
        if sid not in sessions:
            raise HTTPException(status_code=404, detail="session not found")
        session = sessions[sid]
        if not session.turns:
            raise HTTPException(status_code=409, detail="课堂还没开始，无需下课")
        session.phase = Phase.ENDED
        _persist(request.app, sid)
        return {"done": True}

    @app.get("/sessions/{sid}/turns")
    def list_turns(sid: str, request: Request) -> dict:
        """按顺序返回本课已发生的全部回合，供前端「课堂回放」使用。

        注意：这里返回的是**已经生成完的回合**，不是流式生成。
        之前这里有一个 `/stream` 端点，但它只是把已有回合一次性念一遍，
        并不是真的流式输出——留着容易让人误以为模型在边想边说，已删除。
        """
        sessions: dict[str, Session] = request.app.state.sessions
        if sid not in sessions:
            raise HTTPException(status_code=404, detail="session not found")
        session = sessions[sid]
        return {
            "session_id": session.id,
            "topic": session.topic,
            "phase": session.phase.value,
            "turns": [turn.model_dump(mode="json") for turn in session.turns],
        }

    @app.get("/history")
    def list_history(request: Request) -> dict:
        """课程历史：按更新时间倒序列出上过的课（含进行中的）。"""
        store: SessionStore | None = getattr(request.app.state, "store", None)
        items = store.list() if store is not None else []
        return {"total": len(items), "items": items}

    @app.get("/history/{sid}")
    def get_history(sid: str, request: Request) -> dict:
        """某个历史课程的完整记录：回合、总结、小测与作答。"""
        session: Session | None = request.app.state.sessions.get(sid)
        store: SessionStore | None = getattr(request.app.state, "store", None)
        if session is None:
            record = store.load(sid) if store is not None else None
            if not record:
                raise HTTPException(status_code=404, detail="没有这节课的记录")
            return {
                "id": sid,
                "topic": record.get("topic"),
                "phase": (record.get("session") or {}).get("phase"),
                "created_at": record.get("created_at"),
                "updated_at": record.get("updated_at"),
                "turns": (record.get("session") or {}).get("turns") or [],
                "summary": record.get("summary"),
                "quiz": record.get("quiz"),
                "quiz_result": record.get("quiz_result"),
            }
        summary: Summary | None = request.app.state.summaries.get(sid)
        quiz: Quiz | None = request.app.state.quizzes.get(sid)
        quiz_result: QuizResult | None = request.app.state.quiz_results.get(sid)
        return {
            "id": sid,
            "topic": session.topic,
            "phase": session.phase.value,
            "created_at": request.app.state.created_at.get(sid),
            "updated_at": None,
            "turns": [turn.model_dump(mode="json") for turn in session.turns],
            "summary": summary.model_dump(mode="json") if summary else None,
            "quiz": quiz.model_dump(mode="json") if quiz else None,
            "quiz_result": quiz_result.model_dump(mode="json") if quiz_result else None,
        }

    @app.delete("/history/{sid}")
    def delete_history(sid: str, request: Request) -> dict:
        """删除一节课的记录（内存与磁盘一起删）。"""
        request.app.state.sessions.pop(sid, None)
        request.app.state.summaries.pop(sid, None)
        request.app.state.quizzes.pop(sid, None)
        request.app.state.quiz_results.pop(sid, None)
        request.app.state.practices.pop(sid, None)
        request.app.state.materials.pop(sid, None)
        request.app.state.created_at.pop(sid, None)
        store: SessionStore | None = getattr(request.app.state, "store", None)
        removed = store.delete(sid) if store is not None else False
        return {"deleted": removed}

    @app.get("/ready")
    def ready(request: Request) -> dict:
        """真模型探活：真的调用一次模型，确认 key 与网络可用。

        /health 只看配置齐不齐，这个接口才判断「现在能不能上课」，
        演示前先打它，避免开场第一句就 503。
        """
        orch = request.app.state.orchestrator
        llm = getattr(orch, "llm", None)
        if llm is None:
            raise HTTPException(status_code=503, detail="未配置大模型")
        started = time.monotonic()
        try:
            llm.chat(
                "你是探活助手，只回复 ok 两个字符。",
                [{"role": "user", "content": "ping"}],
            )
        except LLMError as exc:
            raise HTTPException(status_code=503, detail=f"模型不可用：{exc}") from exc
        except Exception as exc:  # noqa: BLE001 - 探活失败一律当成不可用
            raise HTTPException(status_code=503, detail=f"模型不可用：{exc}") from exc
        return {
            "ready": True,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "llm_model": getattr(llm, "model", None),
        }

    # 在所有 API 路由之后挂载前端静态文件，由后端直接托管。
    # 用基于 __file__ 的绝对路径，避免从其它工作目录启动时 404。
    from fastapi.staticfiles import StaticFiles

    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")

    return app


# 模块级默认应用实例，供 uvicorn 直接加载
app = create_app()
