#!/usr/bin/env python3
"""真模型质量验收脚本：用你自己的 API Key 跑一小节课，把「讲得对不对」量化出来。

单元测试用的是假 LLM，只能证明流程不崩；这个脚本才回答三个真问题：
  1. 主讲会不会讲太短 / 代码块有没有丢；
  2. 用户插话后，AI 是不是真的在回答那个问题（而不是继续念流程）；
  3. 课堂总结里的知识点、来源、个人薄弱项是不是编的。

用法：
    # 在工程根目录的 .env 中配置 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL
    python scripts/verify_live.py
    python scripts/verify_live.py --full  # 额外验证 AI 备课、出题与批改

退出码：0 = 全部通过；1 = 有检查项不通过；2 = 环境没配好。
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path
from unittest.mock import patch

# 允许 `python scripts/verify_live.py` 直接跑（把 src/ 加进 sys.path）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agents import Agents  # noqa: E402
from app.config import Settings, load_dotenv  # noqa: E402
from app.knowledge import KnowledgeBase  # noqa: E402
from app.llm import LLMClient, LLMError  # noqa: E402
from app.orchestrator import Orchestrator  # noqa: E402
from app.prepare import LessonPreparer, check_markdown  # noqa: E402
from app.schemas import Phase, Speaker  # noqa: E402

BOUNDARY = re.compile(r"[。！？!?；;]+[ \t]*\n*|\n+")
CODE_BLOCK = re.compile(r"```[\s\S]*?```")

results: list[tuple[bool, str]] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    results.append((ok, label))
    mark = "PASS" if ok else "FAIL"
    suffix = f"  {detail}" if detail else ""
    print(f"{mark}  {label}{suffix}")


def natural_sentences(text: str) -> int:
    """自然语言句数（不把代码块算进去，和 orchestrator._constrain_text 一致）。"""
    body = CODE_BLOCK.sub("\n", text)
    return len([p for p in BOUNDARY.split(body) if p.strip()])


def verify_preparation_and_quiz(llm: LLMClient, orchestrator: Orchestrator) -> None:
    topic = "Python 字典"
    preparer = LessonPreparer(llm)
    outline = preparer.make_outline(topic, "dict、键值对、get", minutes=10)
    check(outline != preparer.fallback_outline(topic), "大纲由模型生成", f"{len(outline)} 个知识点")
    if not outline:
        return

    material = preparer.generate_material(topic, outline)
    problems = check_markdown(material.markdown)
    check(not problems, "生成的讲义通过正文体检", "、".join(problems))
    generated_kb = KnowledgeBase.from_text(material.markdown, source_prefix="AI 备课")
    sources = set(generated_kb.all_sources())
    check(len(sources) == len(outline), "大纲知识点全部进入讲义")
    if not sources:
        return

    session = orchestrator.start(topic, kb=generated_kb)
    intro = orchestrator.next_turn(session)
    lecture = orchestrator.next_turn(session)
    check(bool(intro and intro.text.strip()), "生成课有开场")
    check(
        bool(lecture and lecture.speaker == Speaker.LECTURER and lecture.sources)
        and set(lecture.sources) <= sources,
        "生成课的讲解引用本节课讲义",
    )
    session.phase = Phase.ENDED

    quiz = orchestrator.make_quiz(session)
    ids = [question.id for question in quiz.questions]
    check(
        len(ids) == len(set(ids)) == 3
        and {question.kind for question in quiz.questions} == {"choice", "blank", "code"}
        and all(question.answer for question in quiz.questions),
        "模型生成三种题型且每题有标准答案",
    )
    if len(ids) < 2:
        return

    # 混合正确答案和空答，并保留模型原始判分，以识别本地字符串比对兜底。
    answers = [question.answer for question in quiz.questions]
    answers[-1] = ""
    chat_json = llm.chat_json
    model_result: dict = {}

    def capture_grade(*args, **kwargs):
        response = chat_json(*args, **kwargs)
        model_result.update(response)
        return response

    with patch.object(llm, "chat_json", side_effect=capture_grade):
        grade = orchestrator.grade_quiz(session, quiz, answers)
    grades = model_result.get("results")
    model_ids = {
        item["id"]
        for item in grades
        if isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and isinstance(item.get("correct"), bool)
    } if isinstance(grades, list) else set()
    check(model_ids == set(ids), "模型为所有题目返回了判分")
    check(
        [item.id for item in grade.items] == ids
        and [item.correct for item in grade.items] == [True] * (len(ids) - 1) + [False]
        and grade.score == len(ids) - 1
        and grade.total == len(ids)
        and bool(grade.weak_points),
        "判分区分正确答案与空答，错题形成薄弱项",
        f"{grade.score}/{grade.total}",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="验收多智能体课堂的真实模型输出")
    parser.add_argument("--full", action="store_true", help="额外验证 AI 备课、出题与批改")
    args = parser.parse_args()
    results.clear()
    load_dotenv()
    settings = Settings()
    missing = settings.missing_llm_fields()
    if missing:
        print("环境没配好，缺少：" + "、".join(missing))
        print()
        print("处理办法：")
        print("  1. 在工程根目录执行 cp .env.example .env（Windows：copy .env.example .env）")
        print("  2. 打开 .env，填入 LLM_API_KEY（DeepSeek 控制台 → API keys 新建一个 sk- 开头的）")
        print("  3. 确认 LLM_BASE_URL=https://api.deepseek.com/v1、LLM_MODEL=deepseek-chat")
        print("  4. 重新运行 python scripts/verify_live.py")
        return 2

    print(f"模型：{settings.llm_model}")
    print(f"接口：{settings.llm_base_url}")
    print(f"知识库：{settings.kb_path}")
    print()

    kb = KnowledgeBase(settings.kb_path)
    llm = LLMClient(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        model=settings.llm_model,
    )
    orchestrator = Orchestrator(llm, kb, Agents())

    timings: list[float] = []

    def step(label: str, user_input: str | None = None):
        started = time.perf_counter()
        turn = orchestrator.next_turn(session, user_input)
        elapsed = time.perf_counter() - started
        timings.append(elapsed)
        print(f"--- {label} [{elapsed:5.1f}s] ---")
        if turn is None:
            print("（已下课）")
            return None
        tag = f"{turn.speaker.value}/{turn.phase.value}"
        if turn.progress:
            tag += f" · {turn.progress}"
        print(f"【{tag}】{turn.text}")
        if turn.sources:
            print(f"  来源：{', '.join(turn.sources)}")
        print()
        return turn

    started_all = time.perf_counter()
    session = orchestrator.start("列表与循环")
    print(f"会话 {session.id} 开始\n")

    intro = step("开场")
    check(bool(intro and intro.text.strip()), "开场有内容")
    check(intro is not None and intro.speaker == Speaker.ORCHESTRATOR, "开场由总控说")

    lectures = []
    for i in range(1, 5):
        turn = step(f"讲解第 {i} 段")
        if turn is not None:
            lectures.append(turn)
    check(len(lectures) == 4, "拿到 4 段讲解")

    # 讲解质量：不空、代码块闭合、长短有区分
    lecture_texts = [t.text for t in lectures]
    check(all(t.strip() for t in lecture_texts), "每段讲解都非空")
    unbalanced = [t for t in lecture_texts if t.count("```") % 2 != 0]
    check(not unbalanced, "代码块围栏成对（没有半个 ```）", f"异常段落 {len(unbalanced)} 个")
    sentence_counts = [natural_sentences(t) for t in lecture_texts]
    print(f"各段自然语言句数：{sentence_counts}")
    longest = max(sentence_counts, default=0)
    check(longest >= 2, "至少一段讲解有两句", f"最长 {longest} 句")
    check(0 < longest <= 8, "讲解没有超长（<=8 句）", f"最长 {longest} 句")
    has_code = any("```" in t for t in lecture_texts)
    check(has_code, "至少一段讲解带代码示例（列表/循环课几乎必然要写代码）")

    # 用户插话：AI 必须回答这个问题，而不是继续念流程
    question = "刚才讲的列表索引是什么意思？能不能举个例子？"
    print(f">>> 学生提问：{question}\n")
    reply = step("回应学生提问", question)
    check(reply is not None and reply.speaker != Speaker.USER, "有人回应学生提问")
    reply_text = reply.text if reply else ""
    check("索引" in reply_text or "index" in reply_text.lower(), "回应里正面接住了「索引」这个词")
    check(bool(reply_text.strip()), "回应非空")

    # 下课总结
    print("--- 生成课堂总结 ---")
    started = time.perf_counter()
    session.phase = Phase.ENDED
    summary = orchestrator.finish(session)
    summary_elapsed = time.perf_counter() - started
    print(f"知识点：{summary.knowledge_points}")
    print(f"重难点：{summary.key_points}")
    print(f"高频错题：{summary.common_mistakes}")
    print(f"个人薄弱项：{summary.weak_areas}")
    print(f"来源：{summary.sources}")
    print()

    known_sources = set(kb.all_sources())
    check(bool(summary.knowledge_points), "总结有知识点清单")
    check(
        all(s in known_sources for s in summary.sources),
        "总结来源全部来自知识库（没有编造出处）",
        f"{len(summary.sources)} 个来源",
    )
    check(bool(summary.sources), "总结有来源")
    check(
        session.user_answers == [question],
        "课堂记录保留了学生的原始提问",
    )

    if args.full:
        print("--- 验证 AI 备课与小测 ---")
        try:
            verify_preparation_and_quiz(llm, orchestrator)
        except LLMError:
            check(False, "AI 备课与小测", "模型调用失败")
        print()

    total = time.perf_counter() - started_all
    print(f"总耗时 {total:.1f}s（回合 {len(timings)} 次，平均 {sum(timings) / max(len(timings), 1):.1f}s）")
    print(f"总结耗时 {summary_elapsed:.1f}s")
    print()

    failed = [label for ok, label in results if not ok]
    if failed:
        print(f"有 {len(failed)} 项没通过：")
        for label in failed:
            print(f"  - {label}")
        print()
        return 1

    print("本次验收全部通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
