"""LLM 客户端抽象：调用 OpenAI 兼容接口。

本模块只负责 HTTP 调用与 JSON 解析，不涉及任何业务编排。
base_url / api_key / model 由调用方传入，不在此读取环境变量。

网络健壮性：对超时、连接失败、429 与 5xx 做有限次退避重试，
避免演示现场一次网络抖动就让整节课 500。
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any
from urllib.parse import urlparse

import httpx

# 可重试的状态码（限流与服务端临时故障）
_logger = logging.getLogger("classroom.llm")

_RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
# 重试等待基数（秒）：0.8、1.6、3.2 …
_RETRY_BACKOFF = 0.8


class LLMError(Exception):
    """LLM 调用失败或响应解析失败时抛出。"""


class LLMClient:
    """OpenAI 兼容接口的同步客户端。"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        max_retries: int = 3,
        timeout: float = 60.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        # 总尝试次数 = max_retries（含首次）；<=1 表示不重试
        self.max_retries = max(1, int(max_retries))
        self.timeout = timeout

    def chat(
        self,
        system: str,
        messages: list[dict],
        json_mode: bool = False,
    ) -> str:
        """调用 /chat/completions，返回模型回复的文本内容。

        system 消息置于最前，传入的 messages 追加其后。
        json_mode=True 时通过 response_format 要求模型以 JSON 返回。
        网络类错误按指数退避重试；任何 HTTP 或响应结构异常统一抛 LLMError。
        """
        url = f"{self.base_url}/chat/completions"
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                *messages,
            ],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        endpoint = urlparse(self.base_url)
        if (
            endpoint.hostname in {"127.0.0.1", "localhost", "::1"}
            and endpoint.port == 11434
            and self.model.startswith("qwen3.5:")
        ):
            # 课堂请求需要简短的结构化结果。关闭本地 Qwen 的长推理，避免首次调用超时。
            payload.update(reasoning_effort="none", max_tokens=1500, temperature=0.4)

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                response = httpx.post(
                    url, json=payload, headers=headers, timeout=self.timeout
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = LLMError(f"LLM 请求失败: {exc}")
            else:
                if response.status_code < 400:
                    return self._extract_content(response)
                err = LLMError(
                    f"LLM 请求失败: HTTP {response.status_code} "
                    f"{response.text[:200]}"
                )
                if response.status_code not in _RETRYABLE_STATUS:
                    raise err
                last_error = err

            if attempt < self.max_retries:
                _logger.warning(
                    "LLM 调用失败，%.1fs 后重试（第 %d/%d 次）：%s",
                    _RETRY_BACKOFF * (2 ** (attempt - 1)),
                    attempt,
                    self.max_retries,
                    last_error,
                )
                time.sleep(_RETRY_BACKOFF * (2 ** (attempt - 1)))

        raise last_error if last_error else LLMError("LLM 请求失败：未知原因")

    @staticmethod
    def _extract_content(response: "httpx.Response") -> str:
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMError("LLM 响应不是合法 JSON") from exc
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError("LLM 响应结构异常") from exc
        if not isinstance(content, str):
            raise LLMError("LLM 响应内容非字符串")
        return content

    def chat_json(self, system: str, messages: list[dict]) -> dict:
        """调用 chat(json_mode=True) 并把回复解析为 dict。

        回复不是合法 JSON 或不是 JSON 对象时抛 LLMError。
        """
        text = self.chat(system, messages, json_mode=True)
        try:
            result = json.loads(text)
        except json.JSONDecodeError as exc:
            raise LLMError(f"LLM 回复非合法 JSON: {text!r}") from exc
        if not isinstance(result, dict):
            raise LLMError(f"LLM 回复 JSON 不是对象: {type(result).__name__}")
        return result
