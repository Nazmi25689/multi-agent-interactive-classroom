"""LLM 客户端测试：monkeypatch 替换底层 HTTP 请求，不联网。"""

from unittest.mock import MagicMock

import pytest

from app.llm import LLMClient, LLMError


def _make_response(content: str, status_code: int = 200) -> MagicMock:
    """构造一个模拟的 httpx 响应对象，模拟 /chat/completions 返回结构。"""
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = content
    resp.raise_for_status = MagicMock()
    resp.json = MagicMock(
        return_value={"choices": [{"message": {"content": content}}]}
    )
    return resp


def test_chat_json_parses_object(monkeypatch):
    """底层返回 JSON 对象字符串时，chat_json 返回 dict 且字段正确。"""
    import httpx

    monkeypatch.setattr(
        httpx,
        "post",
        lambda *args, **kwargs: _make_response('{"speaker":"LECTURER"}'),
    )

    client = LLMClient(base_url="http://fake.local", api_key="dummy", model="test-model")
    result = client.chat_json(
        system="你是一个课堂助手",
        messages=[{"role": "user", "content": "谁在讲课？"}],
    )

    assert isinstance(result, dict)
    assert result["speaker"] == "LECTURER"


def test_chat_json_raises_on_bad_json(monkeypatch):
    """底层返回非法 JSON 文本时，chat_json 抛 LLMError。"""
    import httpx

    monkeypatch.setattr(
        httpx,
        "post",
        lambda *args, **kwargs: _make_response("this is not json"),
    )

    client = LLMClient(base_url="http://fake.local", api_key="dummy", model="test-model")

    with pytest.raises(LLMError):
        client.chat_json(
            system="你是一个课堂助手",
            messages=[{"role": "user", "content": "随便问"}],
        )


@pytest.mark.parametrize("base_url,local", [
    ("http://127.0.0.1:11434/v1", True),
    ("https://api.example.com/v1", False),
])
def test_local_qwen_uses_bounded_generation(monkeypatch, base_url, local):
    import httpx

    def fake_post(url, *, json, **kwargs):
        if local:
            assert json["reasoning_effort"] == "none"
            assert json["max_tokens"] == 1500
        else:
            assert "reasoning_effort" not in json
            assert "max_tokens" not in json
        return _make_response('{"ok":true}')

    monkeypatch.setattr(httpx, "post", fake_post)
    client = LLMClient(base_url=base_url, api_key="dummy", model="qwen3.5:4b-q4_K_M")
    assert client.chat_json("Return JSON", []) == {"ok": True}


def test_retries_on_503_then_succeeds(monkeypatch):
    """5xx 可重试：第一次 503、第二次 200，最终返回内容且只 sleep 一次。"""
    import httpx

    calls = {"n": 0}
    sleeps: list[float] = []

    def fake_post(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return _make_response("服务暂不可用", status_code=503)
        return _make_response('{"ok":true}')

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr("app.llm.time.sleep", lambda s: sleeps.append(s))

    client = LLMClient(
        base_url="http://fake.local", api_key="dummy", model="m", max_retries=3
    )
    assert client.chat_json("s", []) == {"ok": True}
    assert calls["n"] == 2
    assert len(sleeps) == 1


def test_no_retry_on_401(monkeypatch):
    """4xx（鉴权失败）不重试，直接抛 LLMError。"""
    import httpx

    calls = {"n": 0}

    def fake_post(*args, **kwargs):
        calls["n"] += 1
        return _make_response("unauthorized", status_code=401)

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr("app.llm.time.sleep", lambda s: None)

    client = LLMClient(base_url="http://fake.local", api_key="dummy", model="m")
    with pytest.raises(LLMError):
        client.chat("s", [])
    assert calls["n"] == 1


def test_gives_up_after_max_retries(monkeypatch):
    """一直 503 时尝试 max_retries 次后抛 LLMError。"""
    import httpx

    calls = {"n": 0}

    def fake_post(*args, **kwargs):
        calls["n"] += 1
        return _make_response("busy", status_code=503)

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr("app.llm.time.sleep", lambda s: None)

    client = LLMClient(
        base_url="http://fake.local", api_key="dummy", model="m", max_retries=3
    )
    with pytest.raises(LLMError):
        client.chat("s", [])
    assert calls["n"] == 3
