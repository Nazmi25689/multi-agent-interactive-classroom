"""FastAPI 后端接口测试。

用 TestClient(create_app(fake_orchestrator)) 构造应用，fake_orchestrator
返回固定的 Session / AgentTurn / Summary，不联网。
"""

from fastapi.testclient import TestClient

from app.main import create_app


def test_create_and_step_session(fake_orchestrator):
    """创建会话后单步推进，返回的回合含 speaker/text/phase/sources。"""
    client = TestClient(create_app(fake_orchestrator))

    # 创建会话
    resp = client.post("/sessions", json={"topic": "列表与循环"})
    assert resp.status_code == 200
    session_id = resp.json()["session_id"]

    # 单步推进（空 body）
    resp = client.post(f"/sessions/{session_id}/step", json={})
    assert resp.status_code == 200
    turn = resp.json()
    assert "speaker" in turn
    assert "text" in turn
    assert "phase" in turn
    assert "sources" in turn


def test_step_with_blank_input_rejected(fake_orchestrator):
    """input 全空白应返回 422。"""
    client = TestClient(create_app(fake_orchestrator))

    resp = client.post("/sessions", json={"topic": "列表与循环"})
    session_id = resp.json()["session_id"]

    resp = client.post(f"/sessions/{session_id}/step", json={"input": "   "})
    assert resp.status_code == 422


def test_unknown_session_returns_404(fake_orchestrator):
    """未知 session_id 访问 summary 应返回 404。"""
    client = TestClient(create_app(fake_orchestrator))

    resp = client.get("/sessions/nope/summary")
    assert resp.status_code == 404


def test_index_served(fake_orchestrator):
    """GET / 应返回 200 且 content-type 为 text/html。"""
    client = TestClient(create_app(fake_orchestrator))

    resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers.get("content-type", "")


def test_end_session_allows_summary(fake_orchestrator):
    """提前下课：把会话推进到 ENDED，之后才允许取总结。"""
    client = TestClient(create_app(fake_orchestrator))
    sid = client.post("/sessions", json={"topic": "列表与循环"}).json()["session_id"]

    # 还没开始上课就下课 → 409
    assert client.post(f"/sessions/{sid}/end").status_code == 409

    client.post(f"/sessions/{sid}/step", json={})
    # 中途请求总结 → 409（总结不能抢跑）
    assert client.get(f"/sessions/{sid}/summary").status_code == 409

    assert client.post(f"/sessions/{sid}/end").json() == {"done": True}

    resp = client.get(f"/sessions/{sid}/summary")
    assert resp.status_code == 200
    assert resp.json()["knowledge_points"]

    # 幂等：重复下课不报错
    assert client.post(f"/sessions/{sid}/end").status_code == 200
    # 下课之后不再产出任何回合
    assert client.post(f"/sessions/{sid}/step", json={}).json() == {"done": True}


def test_end_unknown_session_returns_404(fake_orchestrator):
    """未知会话下课 → 404。"""
    client = TestClient(create_app(fake_orchestrator))
    assert client.post("/sessions/nope/end").status_code == 404


def test_llm_error_maps_to_503(fake_orchestrator):
    """模型侧故障应转成 503（可重试），而不是 500。"""
    from app.llm import LLMError
    from app.schemas import AgentTurn, Phase, Session, Speaker

    class BoomOrchestrator:
        def start(self, topic: str) -> Session:
            # 已经上过一回合，才能演示「下课→生成总结」路径
            return Session(
                id="boom",
                topic=topic,
                phase=Phase.LECTURE,
                turns=[
                    AgentTurn(speaker=Speaker.ORCHESTRATOR, text="开场", phase=Phase.INTRODUCTION)
                ],
                user_answers=[],
            )

        def next_turn(self, session, user_input=None):
            raise LLMError("upstream 429")

        def finish(self, session):
            raise LLMError("upstream 429")

    client = TestClient(create_app(BoomOrchestrator()))
    sid = client.post("/sessions", json={"topic": "列表与循环"}).json()["session_id"]

    resp = client.post(f"/sessions/{sid}/step", json={})
    assert resp.status_code == 503
    assert "模型调用失败" in resp.json()["detail"]

    assert client.post(f"/sessions/{sid}/end").status_code == 200
    assert client.get(f"/sessions/{sid}/summary").status_code == 503


# ----------------------------------------------------------------------
# 备课接口（关键词 → 大纲 → 生成整节课）
# ----------------------------------------------------------------------
def _prepare_client():
    """构造带真 Orchestrator + 假模型的 app，用于备课接口测试。"""
    from tests.test_prepare import GOOD_BODY, ScriptLLM

    from app.agents import Agents
    from app.main import create_app
    from app.orchestrator import Orchestrator
    from app.prepare import LessonPreparer

    outline = [
        {"title": f"列表知识点{i + 1}", "difficulty": "中等", "points": ["章节要点"]}
        for i in range(6)
    ]
    llm = ScriptLLM(outline=outline, bodies=[GOOD_BODY] * 6)
    orch = Orchestrator(llm, None, Agents())  # kb 用不到，备课接口自带讲义
    return TestClient(create_app(orch, LessonPreparer(llm))), llm


def test_prepare_outline_returns_items():
    """关键词 → 大纲：返回条目、难度与预计段数。"""
    client, _ = _prepare_client()
    resp = client.post(
        "/prepare/outline",
        json={"topic": "Python 列表", "keywords": "索引", "level": "零基础", "minutes": 20},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["topic"] == "Python 列表"
    assert len(data["outline"]) == 6
    assert data["outline"][0]["parts"] == 2
    assert data["parts"] == 12


def test_prepare_outline_rejects_blank_topic():
    client, _ = _prepare_client()
    assert client.post("/prepare/outline", json={"topic": "  "}).status_code == 422


def test_prepare_lesson_creates_playable_session():
    """大纲 → 讲义 → 新会话：能直接 step，且来源是「AI 备课/」。"""
    client, _llm = _prepare_client()
    outline = [
        {"title": f"列表知识点{i + 1}", "difficulty": "中等", "points": ["章节要点"]}
        for i in range(6)
    ]
    resp = client.post(
        "/prepare/lesson", json={"topic": "Python 列表", "outline": outline}
    )
    assert resp.status_code == 200
    data = resp.json()
    sid = data["session_id"]
    assert data["sources"][0].startswith("AI 备课/")
    assert "## 列表知识点1" in data["markdown"]

    # 新会话能正常推进，且回合来源来自生成的讲义
    turn = client.post(f"/sessions/{sid}/step", json={}).json()
    assert turn["speaker"] == "ORCHESTRATOR"
    turn = client.post(f"/sessions/{sid}/step", json={}).json()
    assert turn["speaker"] == "LECTURER"
    assert turn["sources"][0].startswith("AI 备课/")


def test_prepare_lesson_rejects_empty_outline():
    client, _ = _prepare_client()
    resp = client.post("/prepare/lesson", json={"topic": "Python", "outline": []})
    assert resp.status_code == 422


def test_prepare_endpoints_503_without_llm(fake_orchestrator):
    """没配模型时备课接口明确 503，而不是 500。"""
    client = TestClient(create_app(fake_orchestrator))
    resp = client.post("/prepare/outline", json={"topic": "Python"})
    assert resp.status_code == 503
    assert "未配置大模型" in resp.json()["detail"]


def test_quiz_requires_started_session(fake_orchestrator):
    """课堂还没开始时不允许出题（没有内容可考）。"""
    client = TestClient(create_app(fake_orchestrator))
    sid = client.post("/sessions", json={"topic": "列表与循环"}).json()["session_id"]

    assert client.get(f"/sessions/{sid}/quiz").status_code == 409


def test_quiz_is_cached_between_requests(fake_orchestrator):
    """同一节课反复取小测，题目不能变。"""
    client = TestClient(create_app(fake_orchestrator))
    sid = client.post("/sessions", json={"topic": "列表与循环"}).json()["session_id"]
    client.post(f"/sessions/{sid}/step", json={})

    first = client.get(f"/sessions/{sid}/quiz").json()
    second = client.get(f"/sessions/{sid}/quiz").json()

    assert [q["id"] for q in first["questions"]] == [
        q["id"] for q in second["questions"]
    ]
    assert first["questions"][0]["answer"]


def test_quiz_submit_returns_score_and_weak_points(fake_orchestrator):
    """判分返回总分与每题结果，答错的题记为该会话的薄弱点。"""
    client = TestClient(create_app(fake_orchestrator))
    sid = client.post("/sessions", json={"topic": "列表与循环"}).json()["session_id"]
    client.post(f"/sessions/{sid}/step", json={})
    client.get(f"/sessions/{sid}/quiz")

    resp = client.post(f"/sessions/{sid}/quiz/submit", json={"answers": ["A", "while"]})

    assert resp.status_code == 200
    body = resp.json()
    assert body["score"] == 0
    assert body["total"] == 2
    assert body["weak_points"] == ["列表索引与切片", "range 函数"]
    assert len(body["items"]) == 2


def test_quiz_submit_without_quiz_returns_409(fake_orchestrator):
    """没出题就交卷 → 409，避免凭空判分。"""
    client = TestClient(create_app(fake_orchestrator))
    sid = client.post("/sessions", json={"topic": "列表与循环"}).json()["session_id"]
    client.post(f"/sessions/{sid}/step", json={})

    resp = client.post(f"/sessions/{sid}/quiz/submit", json={"answers": ["A"]})

    assert resp.status_code == 409


def test_quiz_unknown_session_returns_404(fake_orchestrator):
    """未知会话取小测 → 404。"""
    client = TestClient(create_app(fake_orchestrator))

    assert client.get("/sessions/nope/quiz").status_code == 404
    assert client.post("/sessions/nope/quiz/submit", json={"answers": []}).status_code == 404


def test_summary_includes_quiz_weak_points(fake_orchestrator):
    """交卷后取总结，错题要真的出现在总结里（缓存失效后重新生成）。"""
    client = TestClient(create_app(fake_orchestrator))
    sid = client.post("/sessions", json={"topic": "列表与循环"}).json()["session_id"]
    client.post(f"/sessions/{sid}/step", json={})
    client.post(f"/sessions/{sid}/end")

    # 先取一次总结（此时还没有小测）
    assert client.get(f"/sessions/{sid}/summary").status_code == 200

    client.get(f"/sessions/{sid}/quiz")
    client.post(f"/sessions/{sid}/quiz/submit", json={"answers": ["A", "while"]})

    summary = client.get(f"/sessions/{sid}/summary").json()
    assert "range 函数" in summary["weak_areas"] or "range 函数" in summary[
        "common_mistakes"
    ]

def _new_client(fake_orchestrator) -> TestClient:
    return TestClient(create_app(fake_orchestrator))


def _begin(client: TestClient) -> str:
    session_id = client.post("/sessions", json={"topic": "列表与循环"}).json()["session_id"]
    client.post(f"/sessions/{session_id}/step")
    return session_id


def test_explain_returns_supplementary_turn(fake_orchestrator) -> None:
    """「再讲细一点」返回一条补充讲解回合，且 progress 标明是补充。"""
    client = _new_client(fake_orchestrator)
    session_id = _begin(client)
    resp = client.post(f"/sessions/{session_id}/explain")
    assert resp.status_code == 200
    data = resp.json()
    assert data["speaker"] == "LECTURER"
    assert data["progress"].startswith("补充讲解")
    assert data["counted"] is False


def test_explain_before_start_returns_409(fake_orchestrator) -> None:
    client = _new_client(fake_orchestrator)
    session_id = client.post("/sessions", json={"topic": "列表与循环"}).json()["session_id"]
    assert client.post(f"/sessions/{session_id}/explain").status_code == 409


def test_explain_unknown_session_returns_404(fake_orchestrator) -> None:
    client = _new_client(fake_orchestrator)
    assert client.post("/sessions/nope/explain").status_code == 404


def test_source_endpoint_returns_material(fake_orchestrator) -> None:
    """点来源徽章能看到讲义原文。"""
    client = _new_client(fake_orchestrator)
    session_id = _begin(client)
    resp = client.get(
        f"/sessions/{session_id}/source", params={"name": "python/列表创建"}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["source"] == "python/列表创建"
    assert "列表用方括号创建" in data["text"]


def test_source_endpoint_rejects_blank_name(fake_orchestrator) -> None:
    client = _new_client(fake_orchestrator)
    session_id = _begin(client)
    resp = client.get(f"/sessions/{session_id}/source", params={"name": "  "})
    assert resp.status_code == 422


def test_source_endpoint_unknown_name_returns_404(fake_orchestrator) -> None:
    client = _new_client(fake_orchestrator)
    session_id = _begin(client)
    resp = client.get(f"/sessions/{session_id}/source", params={"name": "python/不存在"})
    assert resp.status_code == 404


def test_turns_endpoint_returns_history(fake_orchestrator) -> None:
    """课堂回放读的是 /turns，返回已发生的全部回合。"""
    client = _new_client(fake_orchestrator)
    session_id = _begin(client)
    client.post(f"/sessions/{session_id}/step")
    resp = client.get(f"/sessions/{session_id}/turns")
    assert resp.status_code == 200
    data = resp.json()
    assert data["session_id"] == session_id
    assert len(data["turns"]) == 2
    assert data["turns"][0]["speaker"] == "LECTURER"


def test_turns_unknown_session_returns_404(fake_orchestrator) -> None:
    client = _new_client(fake_orchestrator)
    assert client.get("/sessions/nope/turns").status_code == 404

# ---------------- 课程历史 / 探活 ----------------

from app.orchestrator import Orchestrator  # noqa: E402
from app.store import SessionStore  # noqa: E402


def test_history_lists_and_deletes_sessions(tmp_path, fake_orchestrator) -> None:
    """讲过的课会出现在历史列表里，也能删掉。"""
    store = SessionStore(tmp_path / "history")
    client = TestClient(create_app(fake_orchestrator, store=store))
    sid = _begin(client)
    client.post(f"/sessions/{sid}/step")

    listing = client.get("/history").json()
    assert listing["total"] == 1
    item = listing["items"][0]
    assert item["id"] == sid
    assert item["turn_count"] >= 1
    assert item["topic"]

    detail = client.get(f"/history/{sid}")
    assert detail.status_code == 200
    assert detail.json()["turns"]

    assert client.delete(f"/history/{sid}").json()["deleted"] is True
    assert client.get("/history").json()["total"] == 0
    # 删掉之后详情也拿不到了
    assert client.get(f"/history/{sid}").status_code == 404


def test_history_unknown_returns_404(fake_orchestrator) -> None:
    client = _new_client(fake_orchestrator)
    assert client.get("/history/nope").status_code == 404


def test_session_survives_restart(tmp_path, kb, agents, recording_llm) -> None:
    """进程重启后：历史能打开，进行中的课还能接着推进（模拟真实服务重启）。"""
    history = tmp_path / "history"
    orch = Orchestrator(recording_llm, kb, agents)
    client = TestClient(create_app(orch, store=SessionStore(history)))
    sid = client.post("/sessions", json={"topic": "列表与循环"}).json()["session_id"]
    client.post(f"/sessions/{sid}/step")
    turns_before = len(client.get(f"/sessions/{sid}/turns").json()["turns"])

    # 新进程：新 Orchestrator、新 app，只共用同一个历史目录
    orch2 = Orchestrator(recording_llm, kb, agents)
    client2 = TestClient(create_app(orch2, store=SessionStore(history)))

    detail = client2.get(f"/history/{sid}")
    assert detail.status_code == 200
    assert len(detail.json()["turns"]) == turns_before

    # 恢复后继续上课不会 404
    again = client2.post(f"/sessions/{sid}/step")
    assert again.status_code == 200
    assert len(client2.get(f"/sessions/{sid}/turns").json()["turns"]) == turns_before + 1


def test_ready_503_without_llm(fake_orchestrator) -> None:
    """/ready 需要真模型；没有 llm 时明确返回 503。"""
    client = _new_client(fake_orchestrator)
    assert client.get("/ready").status_code == 503


def test_ready_ok_with_model() -> None:
    """有可用模型时 /ready 返回 ready=True 与耗时。"""

    class _ChatOnly:
        model = "fake-model"

        def chat(self, system, messages):
            return "ok"

        def chat_json(self, system, messages):
            return {}

    class _Orch:
        def __init__(self, llm):
            self.llm = llm

        def start(self, topic):
            raise AssertionError("ready 不应该开课")

    client = TestClient(create_app(_Orch(_ChatOnly())))
    resp = client.get("/ready")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ready"] is True
    assert data["llm_model"] == "fake-model"