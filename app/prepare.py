"""备课器：把「几个关键词」变成一份能直接上课的讲义。

两阶段生成（刻意不一次性生成整份）：
1. make_outline —— 先出大纲，人可确认/删减，降低幻觉，也省得白花 token；
2. generate_material —— 再逐块并发生成正文，每块单独校验、不合格重写一次。

产出是标准 Markdown（每个 `## 标题` 一块、首行可带难度标注），
交给 KnowledgeBase.from_text() 就成了一节课的知识库，状态机完全不用改。
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from app.llm import LLMClient
from app.topics import language_hint, strip_fenced_code, topic_allows_code

# 难度 → 讲解段数（与 orchestrator.DIFFICULTY_PARTS 保持一致）
DIFFICULTY_PARTS: dict[str, int] = {"简单": 1, "中等": 2, "困难": 3}

# 大纲规模：太少讨论没素材，太多一节课讲不完
MIN_ITEMS = 6
MAX_ITEMS = 12
DEFAULT_ITEMS = 9

# 每块正文的字数区间：太短没内容可讲，太长会被句数上限截断成碎片
MIN_BODY_CHARS = 80
MAX_BODY_CHARS = 600

LEVELS = ("零基础", "学过一点", "想复习")

_SYSTEM_JSON = "你必须只输出一个 JSON 对象，不要输出任何解释文字或 markdown 代码块。"


# ----------------------------------------------------------------------
# 数据结构
# ----------------------------------------------------------------------
@dataclass
class OutlineItem:
    """大纲里的一个知识点。"""

    title: str
    difficulty: str = "中等"
    points: list[str] = field(default_factory=list)

    @property
    def parts(self) -> int:
        """这个知识点会被拆成几段讲解。"""
        return DIFFICULTY_PARTS.get(self.difficulty, 2)

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "difficulty": self.difficulty,
            "points": list(self.points),
            "parts": self.parts,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "OutlineItem":
        title = str(data.get("title", "")).strip()
        difficulty = str(data.get("difficulty", "中等")).strip()
        if difficulty not in DIFFICULTY_PARTS:
            difficulty = "中等"
        raw_points = data.get("points") or []
        points = [str(p).strip() for p in raw_points if str(p).strip()]
        return cls(title=title, difficulty=difficulty, points=points)


@dataclass
class PrepareResult:
    """备课产物：大纲 + 拼好的 Markdown + 调用次数（用于成本提示）。"""

    topic: str
    outline: list[OutlineItem]
    markdown: str
    calls: int = 0

    def to_dict(self) -> dict:
        return {
            "topic": self.topic,
            "outline": [item.to_dict() for item in self.outline],
            "markdown": self.markdown,
            "calls": self.calls,
            "parts": sum(item.parts for item in self.outline),
        }


# ----------------------------------------------------------------------
# 提示词
# ----------------------------------------------------------------------
def outline_prompt(
    topic: str,
    keywords: str,
    level: str = "零基础",
    minutes: int = 20,
    problem: str = "",
) -> str:
    """第一阶段提示词：只出大纲，不出正文。problem 非空时是重写要求。"""
    count = DEFAULT_ITEMS
    if minutes >= 40:
        count = MAX_ITEMS
    elif minutes <= 10:
        count = MIN_ITEMS
    points_hint = f"用户补充的关键词：{keywords}\n" if keywords.strip() else ""
    retry_note = f"\n上一版大纲不合格：{problem}\n请针对这一点重写。\n" if problem else ""
    return (
        f"你在为一位学生备一节「{topic}」的课，学员水平：{level}，"
        f"计划时长 {minutes} 分钟。\n"
        f"{points_hint}{retry_note}"
        f"请给出 {count} 个知识点的教学大纲，按**从易到难的授课顺序**排列。\n"
        f"要求：\n"
        f"1. 全部知识点都必须围绕「{topic}」本身展开，"
        f"至少有 2/3 的标题里直接出现「{topic}」或它的关键部分；"
        f"不要写成「变量、条件、循环、函数」这种通用编程入门课；\n"
        f"2. 第一个知识点必须是「{topic}」是什么/基本用法，让零基础的人先上手；\n"
        f"3. 每个知识点给一个不超过 12 字的标题，必须具体（不要「基础知识」这种空标题）；\n"
        f"4. 难度只能取「简单」「中等」「困难」三者之一，"
        f"简单 2 个左右、中等 4~5 个、困难 2~3 个；\n"
        f"5. 每个知识点给 1~3 条要点（points），是要在课上真正讲到的内容；\n"
        f"6. 前后要有铺垫：后面的知识点可以依赖前面的，但不要重复前面讲过的内容。\n"
        f'只输出一个 JSON 对象，格式为 {{"outline": [{{"title": "标题", '
        f'"difficulty": "中等", "points": ["要点1", "要点2"]}}]}}。'
    )


def _topic_terms(topic: str, keywords: str = "") -> list[str]:
    """把主题和关键词拆成用于判断「有没有跑题」的词。"""
    raw = f"{topic} {keywords}".replace("，", " ").replace("、", " ")
    terms = [t.strip() for t in raw.split() if len(t.strip()) >= 2]
    # 「Python 字典」这种也有整体判断价值，放最前面
    whole = topic.strip()
    if whole and whole not in terms:
        terms.insert(0, whole)
    return terms


def outline_mentions_topic(
    outline: list[OutlineItem], topic: str, keywords: str = ""
) -> bool:
    """至少 2/3 的知识点要提到主题词，否则认定为跑题。"""
    if not outline:
        return False
    terms = _topic_terms(topic, keywords)
    if not terms:
        return True
    hit = 0
    for item in outline:
        blob = " ".join([item.title, *item.points])
        if any(term in blob for term in terms):
            hit += 1
    return hit * 3 >= len(outline) * 2


def material_prompt(
    topic: str, item: OutlineItem, level: str = "零基础", problem: str = ""
) -> str:
    """第二阶段提示词：只写这一块的正文。problem 非空时是重写要求。"""
    points = "、".join(item.points) if item.points else "（按标题自行组织）"
    retry_note = f"\n上一版不合格：{problem}\n请针对性修正。\n" if problem else ""
    if topic_allows_code(topic):
        code_hint = (
            f"如果这块适合演示，给一个完整可运行的代码块（用{language_hint()}的围栏，3~8 行）；"
            "不适合就纯文字讲清楚。"
        )
        code_rule = "3. 代码块用与主题匹配的语言围栏（如 python/sql），且成对闭合；\n"
    else:
        code_hint = "本课不是编程课：用一个贴近生活、非编程的具体例子说明，不要出现任何代码块。"
        code_rule = "3. 不要输出任何代码块（```），用生活例子把道理讲清楚；\n"
    return (
        f"你在写一节课的讲义正文，课程主题「{topic}」，学员水平：{level}。\n"
        f"本次只写这一个知识点的正文：\n"
        f"标题：{item.title}\n"
        f"难度：{item.difficulty}\n"
        f"要讲到的要点：{points}\n"
        f"{code_hint}\n"
        f"要求：\n"
        f"1. 正文 {MIN_BODY_CHARS}~{MAX_BODY_CHARS} 字，讲清楚是什么、为什么、怎么用；\n"
        f"2. 不要写 Markdown 标题（不要出现 # 开头的行），正文直接开始；\n"
        f"{code_rule}"
        f"4. 结尾用一句话点一个常见错误；\n"
        f"5. 不要提到其他知识点，不要写「下一节」「回顾上文」。\n"
        f"{retry_note}"
        f'只输出一个 JSON 对象，格式为 {{"body": "正文 Markdown"}}。'
    )


def _looks_like_code_topic(topic: str) -> bool:
    """是否编程类主题（委托主题判定，避免「列表/循环」等通用词误触发代码）。"""
    return topic_allows_code(topic)


# ----------------------------------------------------------------------
# 体检
# ----------------------------------------------------------------------
def check_body(body: str) -> str:
    """检查一块正文是否合格，合格返回空串，否则返回问题描述。"""
    text = body.strip()
    if not text:
        return "正文为空"
    if len(text) < MIN_BODY_CHARS:
        return f"正文只有 {len(text)} 字，太短（建议 {MIN_BODY_CHARS}~{MAX_BODY_CHARS} 字）"
    if len(text) > MAX_BODY_CHARS * 2:
        return f"正文 {len(text)} 字太长（建议不超过 {MAX_BODY_CHARS} 字）"
    if text.lstrip().startswith("#"):
        return "正文里出现了 Markdown 标题，应该只写段落"
    if text.count("```") % 2:
        return "代码块 ``` 围栏数量是奇数，没有闭合"
    return ""


def check_markdown(markdown: str) -> list[str]:
    """整体体检：返回问题列表（空列表表示合格），供命令行与接口共用。"""
    from app.knowledge import KnowledgeBase

    kb = KnowledgeBase.from_text(markdown)
    chunks = kb.all_chunks()
    problems: list[str] = []
    if not chunks:
        return ["没有切出任何知识点：材料里缺少 `## 标题` 行"]
    if len(chunks) < MIN_ITEMS:
        problems.append(f"只有 {len(chunks)} 个知识点，少于 {MIN_ITEMS} 个")
    for chunk in chunks:
        title = chunk.source.rsplit("/", 1)[-1]
        issue = check_body(chunk.text)
        if issue:
            problems.append(f"「{title}」{issue}")
    return problems


# ----------------------------------------------------------------------
# 备课器
# ----------------------------------------------------------------------
class LessonPreparer:
    """两阶段备课：关键词 → 大纲 → 逐块正文 → Markdown。"""

    def __init__(
        self,
        llm: LLMClient,
        *,
        workers: int = 4,
        max_retries: int = 1,
    ) -> None:
        self.llm = llm
        self.workers = max(1, workers)
        self.max_retries = max(0, max_retries)
        # 调用计数（含重试），用于告诉用户大概花了多少钱
        self.calls = 0

    # -- 第一阶段 ------------------------------------------------------
    def make_outline(
        self,
        topic: str,
        keywords: str = "",
        level: str = "零基础",
        minutes: int = 20,
    ) -> list[OutlineItem]:
        """生成教学大纲；跑题或模型返回不合法时先重写一次，再不行退回兜底大纲。"""
        attempt = 0
        while attempt < 2:
            problem = (
                ""
                if attempt == 0
                else f"上一版把课讲成了「通用编程入门」，没有围绕「{topic}」展开"
            )
            prompt = outline_prompt(topic, keywords, level, minutes, problem)
            items = self._ask_outline(prompt)
            if items and outline_mentions_topic(items, topic, keywords):
                return items
            attempt += 1
        return self.fallback_outline(topic)

    def _ask_outline(self, prompt: str) -> list[OutlineItem]:
        """问一次大纲；解析失败返回空列表（由调用方决定重试还是兜底）。"""
        try:
            self.calls += 1
            result = self.llm.chat_json(
                _SYSTEM_JSON, [{"role": "user", "content": prompt}]
            )
        except Exception:
            return []
        raw = result.get("outline") or result.get("items") or []
        items: list[OutlineItem] = []
        seen: set[str] = set()
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            item = OutlineItem.from_dict(entry)
            if not item.title or item.title in seen:
                continue
            seen.add(item.title)
            items.append(item)
        return items[:MAX_ITEMS]

    def fallback_outline(self, topic: str) -> list[OutlineItem]:
        """模型彻底失败时的兜底大纲，保证课堂仍能开起来。"""
        base = topic.strip() or "这节课"
        return [
            OutlineItem(f"{base}：是什么", "简单", ["定义", "用途"]),
            OutlineItem(f"{base}：基本用法", "简单", ["最小例子"]),
            OutlineItem(f"{base}：关键细节", "中等", ["容易忽略的点"]),
            OutlineItem(f"{base}：常见写法", "中等", ["典型场景"]),
            OutlineItem(f"{base}：进阶用法", "困难", ["组合用法"]),
            OutlineItem(f"{base}：易错点", "中等", ["常见错误与规避"]),
        ]

    # -- 第二阶段 ------------------------------------------------------
    def generate_material(
        self,
        topic: str,
        outline: list[OutlineItem],
        level: str = "零基础",
    ) -> PrepareResult:
        """逐块并发生成正文，失败或不合格的块重写一次。"""
        if not outline:
            raise ValueError("大纲为空，无法生成讲义")

        bodies = [""] * len(outline)
        with ThreadPoolExecutor(max_workers=min(self.workers, len(outline))) as pool:
            futures = {
                pool.submit(self._write_one, topic, item, level): index
                for index, item in enumerate(outline)
            }
            for future, index in futures.items():
                try:
                    bodies[index] = future.result()
                except Exception:
                    bodies[index] = ""

        markdown = self._compose(outline, bodies)
        return PrepareResult(
            topic=topic, outline=outline, markdown=markdown, calls=self.calls
        )

    def _write_one(self, topic: str, item: OutlineItem, level: str) -> str:
        """写一块正文；不合格时带问题重写一次，最后仍不合格就用原稿。"""
        body = self._ask_body(topic, item, level)
        problem = check_body(body)
        attempt = 0
        while problem and attempt < self.max_retries:
            attempt += 1
            body = self._ask_body(topic, item, level, problem=problem)
            problem = check_body(body)
        return body

    def _ask_body(
        self, topic: str, item: OutlineItem, level: str, problem: str = ""
    ) -> str:
        prompt = material_prompt(topic, item, level, problem)
        self.calls += 1
        try:
            result = self.llm.chat_json(
                _SYSTEM_JSON, [{"role": "user", "content": prompt}]
            )
        except Exception:
            return ""
        body = str(result.get("body") or result.get("text") or "").strip()
        # 模型偶尔会把围栏写成 markdown 代码块包住 JSON，剥掉外层围栏
        if topic_allows_code(topic) and body.startswith("```"):
            body = re.sub(r"^```[a-zA-Z]*\n?", "", body)
            body = re.sub(r"\n?```$", "", body).strip()
        # 非编程课过滤模型跑偏的 fenced 代码块
        if not topic_allows_code(topic):
            body = strip_fenced_code(body)
        return body

    # -- 拼装 ----------------------------------------------------------
    @staticmethod
    def _compose(outline: list[OutlineItem], bodies: list[str]) -> str:
        """把大纲与正文拼成标准讲义 Markdown（每个 ## 一块）。"""
        parts: list[str] = []
        for item, body in zip(outline, bodies):
            text = body.strip() or f"{item.title}。"
            if item.difficulty != "中等":
                # 中等是默认值，不写标注让源码更干净
                text = f"<!-- 难度：{item.difficulty} -->\n{text}"
            parts.append(f"## {item.title}\n\n{text}\n")
        return "\n".join(parts)
