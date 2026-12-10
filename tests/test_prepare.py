"""备课器测试：关键词 → 大纲 → 逐块正文 → 标准讲义。"""

from app.knowledge import KnowledgeBase
from app.llm import LLMClient
from app.prepare import (
    LessonPreparer,
    OutlineItem,
    check_body,
    check_markdown,
    material_prompt,
)


class ScriptLLM(LLMClient):
    """按提示词内容分派的假模型：大纲请求返回 outline，正文请求按队列返回 body。"""

    def __init__(self, outline: list[dict] | None = None, bodies: list[str] | None = None):
        super().__init__(base_url="http://fake.local", api_key="fake", model="fake")
        self.outline = outline or []
        self.bodies = list(bodies or [])
        self.prompts: list[str] = []
        self.outline_calls = 0
        self.body_calls = 0

    def chat_json(self, system: str, messages: list[dict]) -> dict:
        prompt = messages[-1]["content"] if messages else ""
        self.prompts.append(prompt)
        if '"outline"' in prompt:
            self.outline_calls += 1
            return {"outline": self.outline}
        self.body_calls += 1
        if self.bodies:
            return {"body": self.bodies.pop(0)}
        return {"body": "这是一段用来占位的正文，长度足够通过体检，讲清楚了是什么、为什么、怎么用，最后点一个常见错误。"}


GOOD_BODY = (
    "列表是 Python 里最常用的容器，用方括号就能创建。"
    "它有序、可变，可以放不同类型的数据。\n\n"
    "```python\nfruits = ['apple', 'banana']\nprint(fruits[0])\n```\n"
    "常见错误是索引越界，访问 fruits[2] 会抛 IndexError。"
)


def test_general_lesson_drops_model_generated_code():
    topic = "英语词汇字典怎么用"
    item = OutlineItem(title="查找单词", difficulty="中等", points=["根据词义选例句"])
    body = (
        "查词时先确认语境，再选最贴近句子的释义。可以比较同一个单词在购物和课堂里的不同用法。"
        "如果同一个单词有多个义项，先看例句里的搭配，再对照正在阅读的句子。"
        "常见错误是只抄词典排在第一位的释义，忽略了上下文中的词性和语气。"
        "\n\n```python\nprint('unrelated')\n```"
    )
    preparer = LessonPreparer(ScriptLLM(bodies=[body]))
    prompt = material_prompt(topic, item)
    assert "```python" not in prompt
    result = preparer.generate_material(topic, [item], "零基础")
    assert "查词时先确认语境" in result.markdown
    assert "print('unrelated')" not in result.markdown


def _outline_payload(count: int = 6) -> list[dict]:
    """模拟一份围绕「Python 列表」的大纲（标题里必须带主题词，否则会被判跑题）。"""
    levels = ["简单", "简单", "中等", "中等", "困难", "中等"]
    return [
        {
            "title": f"列表知识点{i + 1}",
            "difficulty": levels[i % len(levels)],
            "points": [f"列表要点{i + 1}A", f"列表要点{i + 1}B"],
        }
        for i in range(count)
    ]


class TestOutline:
    def test_parses_and_normalizes(self):
        llm = ScriptLLM(outline=_outline_payload(6))
        preparer = LessonPreparer(llm)
        outline = preparer.make_outline("Python 列表", "索引 切片", "零基础", 20)

        assert len(outline) == 6
        assert outline[0].title == "列表知识点1"
        assert {i.difficulty for i in outline} <= {"简单", "中等", "困难"}
        assert outline[0].points == ["列表要点1A", "列表要点1B"]
        assert outline[0].parts == 1  # 简单 → 1 段
        assert outline[2].parts == 2  # 中等 → 2 段

    def test_unknown_difficulty_falls_back_to_medium(self):
        llm = ScriptLLM(outline=[{"title": "列表的超难用法", "difficulty": "超难", "points": []}])
        outline = LessonPreparer(llm).make_outline("Python 列表")
        assert outline[0].difficulty == "中等"

    def test_dedupes_titles_and_caps_count(self):
        payload = [{"title": "重复", "difficulty": "中等"} for _ in range(20)]
        payload += [{"title": f"重复{i}", "difficulty": "中等"} for i in range(20)]
        outline = LessonPreparer(ScriptLLM(outline=payload)).make_outline("重复")
        titles = [i.title for i in outline]
        assert titles.count("重复") == 1
        assert len(outline) <= 12

    def test_off_topic_outline_is_rewritten_then_falls_back(self):
        """模型把「Python 字典」讲成通用编程入门时，要重写一次，仍跑题就用兜底大纲。"""
        off_topic = [
            {"title": f"变量与循环{i}", "difficulty": "中等"} for i in range(6)
        ]
        llm = ScriptLLM(outline=off_topic)
        outline = LessonPreparer(llm).make_outline("Python 字典")

        assert llm.outline_calls == 2  # 第一次跑题 → 重写一次
        assert all("Python 字典" in i.title for i in outline)  # 兜底大纲每块都带主题

    def test_falls_back_when_model_fails(self):
        class BoomLLM(LLMClient):
            def chat_json(self, system, messages):
                raise RuntimeError("模型挂了")

        outline = LessonPreparer(BoomLLM("http://x", "k", "m")).make_outline("Python 字典")
        assert len(outline) >= 6
        assert all(i.title for i in outline)

    def test_prompt_carries_level_and_minutes(self):
        llm = ScriptLLM(outline=_outline_payload(6))
        LessonPreparer(llm).make_outline("Python 列表", "切片", "想复习", 40)
        assert "想复习" in llm.prompts[0]
        assert "40 分钟" in llm.prompts[0]


class TestMaterial:
    def test_composes_one_heading_per_item(self):
        llm = ScriptLLM(outline=_outline_payload(6), bodies=[GOOD_BODY] * 6)
        preparer = LessonPreparer(llm)
        outline = preparer.make_outline("Python 列表")
        result = preparer.generate_material("Python 列表", outline)

        kb = KnowledgeBase.from_text(result.markdown)
        assert len(kb.all_chunks()) == 6
        # 简单/困难块带难度标注，中等块不带
        assert "<!-- 难度：简单 -->" in result.markdown
        assert "<!-- 难度：困难 -->" in result.markdown
        assert result.markdown.count("## 列表知识点") == 6
        assert "```python" in result.markdown

    def test_retries_once_when_body_too_short(self):
        llm = ScriptLLM(outline=_outline_payload(1), bodies=["太短", GOOD_BODY])
        preparer = LessonPreparer(llm)
        outline = preparer.make_outline("Python 列表")
        result = preparer.generate_material("Python 列表", outline)
        assert GOOD_BODY in result.markdown
        assert llm.body_calls == 2  # 第一次太短 → 重写一次

    def test_keeps_original_when_retry_also_fails(self):
        llm = ScriptLLM(outline=_outline_payload(1), bodies=["短", "还是短"])
        preparer = LessonPreparer(llm)
        outline = preparer.make_outline("Python 列表")
        result = preparer.generate_material("Python 列表", outline)
        assert "还是短" in result.markdown  # 不为空，课堂不至于崩

    def test_empty_outline_rejected(self):
        import pytest

        with pytest.raises(ValueError):
            LessonPreparer(ScriptLLM()).generate_material("主题", [])


class TestChecks:
    def test_check_body_rejects_short_and_unclosed_fence(self):
        assert "太短" in check_body("短")
        assert "奇数" in check_body(GOOD_BODY + "\n```python\nprint(1)")
        assert check_body(GOOD_BODY) == ""

    def test_check_body_rejects_heading(self):
        assert "标题" in check_body("# 标题\n" + GOOD_BODY)

    def test_check_markdown_flags_too_few_items(self):
        markdown = "## 只有一个\n\n" + GOOD_BODY
        problems = check_markdown(markdown)
        assert any("少于" in p for p in problems)

    def test_check_markdown_passes_good_material(self):
        items = [
            OutlineItem(f"知识点{i}", "中等", ["要点"]).title for i in range(6)
        ]
        markdown = "\n".join(f"## {t}\n\n{GOOD_BODY}\n" for t in items)
        assert check_markdown(markdown) == []
