"""主题判定：决定这节课是否允许编程示例 / 代码块。

判定只看主题语义：显式出现编程语言、编程/代码/算法/数据结构等词才视为编程；
「列表/字典/函数/循环」这类通用词单独出现不足以判定为编程（生活中也常见）。
提示词不硬编码单一语言，用「与主题匹配的语言」描述。
"""

from __future__ import annotations

import re

# 明确的编程信号（语言 / 工程 / 开发层词汇）。刻意不含「列表/字典/函数/循环」等通用词。
_PROGRAMMING_SIGNALS: tuple[str, ...] = (
    "python",
    "java",
    "javascript",
    "typescript",
    "c++",
    "c#",
    "golang",
    "rust",
    "sql",
    "html",
    "css",
    "php",
    "ruby",
    "kotlin",
    "swift",
    "scala",
    "编程",
    "程序设计",
    "代码",
    "算法",
    "数据结构",
    "面向对象",
    "函数式",
    "前端开发",
    "后端开发",
    "机器学习",
    "深度学习",
    "数据库查询",
    "正则表达式",
    "命令行",
    "api 调用",
    "单元测试",
)


_ASCII_SIGNALS = frozenset(signal for signal in _PROGRAMMING_SIGNALS if signal.isascii())
_LANGUAGE_PATTERN = re.compile(
    r"(?<![a-z0-9])(?:" + "|".join(map(re.escape, sorted(_ASCII_SIGNALS))) + r")(?![a-z0-9])"
)


def topic_allows_code(topic: str) -> bool:
    """主题是否显式属于编程类；默认（无明确信号）视为非编程。"""
    lowered = (topic or "").strip().lower()
    if lowered == "列表与循环":  # 内置示例课的固定主题
        return True
    return bool(_LANGUAGE_PATTERN.search(lowered)) or any(
        signal in lowered for signal in _PROGRAMMING_SIGNALS if signal not in _ASCII_SIGNALS
    )


def language_hint() -> str:
    """提示词用的语言描述：不硬编码具体语言。"""
    return "与主题匹配的语言（如 python、sql 等）"


_FENCED_CODE = re.compile(
    r"^[ \t]*(?P<fence>`{3,}|~{3,})[^\n]*\n[\s\S]*?"
    r"(?:^[ \t]*(?P=fence)[`~]*[ \t]*(?=\n|\Z)|\Z)",
    re.MULTILINE,
)


def strip_fenced_code(text: str) -> str:
    """删掉 fenced 代码块（用于非编程课过滤模型跑偏的代码），保留其余文本。"""
    if not text:
        return text
    cleaned = _FENCED_CODE.sub("", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned
