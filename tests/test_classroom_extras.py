from fastapi.testclient import TestClient

from app.knowledge import KnowledgeBase
from app.main import create_app
from app.orchestrator import Orchestrator
from app.schemas import Quiz, QuizItemResult, QuizQuestion, QuizResult


def test_concept_map_contains_this_courses_handout_sources(kb, agents, recording_llm):
    orch = Orchestrator(recording_llm, kb, agents)
    app = create_app(orch)
    with TestClient(app) as client:
        sid = client.post("/sessions", json={"topic": "古代诗歌"}).json()["session_id"]
        custom = KnowledgeBase.from_text(
            "## 比喻\n\n把相似事物联系起来。\n\n## 对偶\n\n上下句对应。",
            source_prefix="诗歌",
        )
        orch.set_kb(sid, custom)
        response = client.get(f"/sessions/{sid}/concept-map")
        assert response.status_code == 200
        result = response.json()
        assert result["topic"] == "古代诗歌"
        assert [node["source"] for node in result["nodes"]] == custom.all_sources()
        assert not recording_llm.calls


def test_practice_is_grounded_and_does_not_replace_grade(kb, agents, recording_llm, monkeypatch):
    orch = Orchestrator(recording_llm, kb, agents)
    app = create_app(orch)
    with TestClient(app) as client:
        sid = client.post("/sessions", json={"topic": "列表与循环"}).json()["session_id"]
        other = client.post("/sessions", json={"topic": "列表与循环"}).json()["session_id"]
        app.state.quizzes[sid] = Quiz(questions=[
            QuizQuestion(id="wrong", question="列表的第一个索引是什么？", point="列表索引与切片", answer="0"),
            QuizQuestion(id="right", question="列表的负索引是什么？", point="列表索引与切片", answer="-1"),
        ])
        score = QuizResult(score=1, total=2, items=[
            QuizItemResult(id="wrong", correct=False, point="列表索引与切片", source="python/列表索引与切片"),
            QuizItemResult(id="right", correct=True),
        ])
        app.state.quiz_results[sid] = score
        response_data = {
            "question": "三个元素的列表，第二个元素的正向索引是哪一个？",
            "options": ["0", "1", "2"],
            "answer": "B",
            "explanation": "索引从 0 开始，所以第二个元素的索引是 1。",
        }
        monkeypatch.setattr(recording_llm, "chat_json", lambda *_: response_data)
        base = f"/sessions/{sid}/quiz/practice"
        assert client.post(base, json={"qid": "right"}).status_code == 409
        response = client.post(base, json={"qid": "wrong"})
        assert response.status_code == 200
        card = response.json()
        assert "answer" not in card and "explanation" not in card
        assert len(card["options"]) == len(response_data["options"])
        assert client.post(
            f"/sessions/{other}/quiz/practice/submit",
            json={"practice_id": card["practice_id"], "answer": "B"},
        ).status_code == 404
        grade = client.post(
            f"{base}/submit", json={"practice_id": card["practice_id"], "answer": "B"}
        )
        assert grade.status_code == 200
        assert grade.json()["correct"]
        assert app.state.quiz_results[sid] == score
