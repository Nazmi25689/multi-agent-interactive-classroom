"""主题判定与代码块过滤测试（非编程课不得因通用词触发代码）。"""

from app.topics import strip_fenced_code, topic_allows_code


def test_nonprogramming_topics_disallow_code():
    for topic in (
        "家庭理财",
        "如何做番茄炒蛋",
        "购物列表与物品分类",
        "字典的用法",
        "函数是什么",
        "循环结构",
        "摄影构图",
        "法律程序",
        "Rustic 风格室内设计",
    ):
        assert topic_allows_code(topic) is False, topic


def test_programming_topics_allow_code():
    for topic in (
        "Python 列表与循环",
        "SQL 查询入门",
        "编程零基础",
        "用 JavaScript 写循环",
        "数据结构与算法",
        "C++ 指针",
    ):
        assert topic_allows_code(topic) is True, topic


def test_strip_fenced_code_removes_blocks_keeps_prose():
    text = "先说概念。\n```python\nprint(1)\n```\n再补一句结论。"
    out = strip_fenced_code(text)
    assert "print(1)" not in out
    assert "先说概念" in out and "再补一句结论" in out
    assert "```" not in out
