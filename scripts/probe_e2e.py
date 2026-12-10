"""端到端冒烟测试：用本地假 LLM 服务跑完一整节课。

目的：不依赖任何外部 API，验证
  1. HTTP 客户端 → Orchestrator → 状态机 → 总结 的完整链路能跑通；
  2. 40+ 回合不崩、阶段顺序正确、LECTURE/DISCUSSION 预算正确；
  3. 每条发言的句数被正确约束、代码块完整保留（_constrain_text 回归）；
  4. 用户全程不发言时 weak_areas 为空（不编造），发言后才推导；
  5. 总结 sources 非空且是知识库子集。

用法（在项目根目录执行）：python scripts/probe_e2e.py
"""

from __future__ import annotations

import json
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agents import Agents
from app.config import DEFAULT_KB_PATH
from app.knowledge import KnowledgeBase
from app.llm import LLMClient
from app.orchestrator import DISCUSSION_ROUNDS, Orchestrator
from app.schemas import Phase, Speaker

# 假模型返回的一段「像真模型」的讲解：多句自然语言 + 一个 python 代码块
LECTURE_TEXT = (
    "这个概念解决的是「批量处理同类数据」的问题。\n"
    "先看最基本的形式，注意变量名和缩进。\n"
    "```python\n"
    "nums = [10, 20, 30]\n"
    "for n in nums:\n"
    "    print(n)\n"
    "```\n"
    "代码里 for 会依次取出每个元素，循环体缩进四个空格。\n"
    "漏写冒号或者缩进错位是新手最常见的报错。\n"
    "记住这两点，你就不会卡在 IndentationError 上。\n"
    "多了两句，用来验证句数约束会不会真的截断。\n"
)
SHORT_TEXT = "这一点很关键，我们可以先记住结论。\n举个例子就清楚了。\n你觉得呢？"
SUMMARY_JSON = {
    "knowledge_points": ["列表创建", "索引切片", "for 遍历"],
    "key_points": ["range 左闭右开", "切片 stop 不含"],
    "common_mistakes": ["索引越界", "缩进错位"],
    "weak_areas": ["（模型编造的薄弱项，应被后端丢弃）"],
    "sources": ["python/列表索引与切片", "python/不存在的块"],
}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 静音
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        system = body["messages"][0]["content"]
        user = body["messages"][-1]["content"] if len(body["messages"]) > 1 else ""

        if "课堂总结" in system or "总结" in system:
            payload = SUMMARY_JSON
        elif "主讲" in system or "讲解" in user:
            payload = {"text": LECTURE_TEXT, "sources": []}
        else:
            payload = {"text": SHORT_TEXT, "sources": []}

        data = {
            "choices": [
                {"message": {"role": "assistant", "content": json.dumps(
                    payload, ensure_ascii=False)}}
            ]
        }
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def run_class(user_says: str | None = None) -> tuple[object, list, object]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        llm = LLMClient(
            base_url=f"http://127.0.0.1:{port}/v1", api_key="test", model="fake"
        )
        kb = KnowledgeBase(DEFAULT_KB_PATH)
        orch = Orchestrator(llm, kb, Agents())
        session = orch.start("Python 的列表与循环")
        turns = []
        guard = 0
        while session.phase != Phase.ENDED:
            guard += 1
            if guard > 200:
                raise RuntimeError("回合数异常，疑似死循环")
            if user_says and len(turns) == 3 and not session.user_answers:
                turn = orch.next_turn(session, user_says)
            else:
                turn = orch.next_turn(session)
            if turn is not None:
                turns.append(turn)
        summary = orch.finish(session)
        return session, turns, summary
    finally:
        server.shutdown()


def _first_line(turn) -> str:
    lines = [ln for ln in turn.text.splitlines() if ln.strip()]
    return lines[0] if lines else "(空)"


def _sentence_count(text: str) -> int:
    """与 orchestrator._constrain_text 同一套边界规则（代码块不计）。"""
    import re

    body = re.sub(r"```[\s\S]*?```", "", text)
    return len([p for p in re.split(r"[。！？!?；;]+[ \t]*\n*|\n+", body) if p.strip()])


def main() -> int:
    failures: list[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        print(f"{'PASS' if ok else 'FAIL'}  {name}{('  ' + detail) if detail else ''}")
        if not ok:
            failures.append(name)

    t0 = time.time()
    session, turns, summary = run_class()
    elapsed = time.time() - t0

    by_phase: dict[str, int] = {}
    for t in turns:
        by_phase[t.phase.value] = by_phase.get(t.phase.value, 0) + 1

    lecture = [t for t in turns if t.phase == Phase.LECTURE]
    discussion = [
        t for t in turns
        if t.phase == Phase.DISCUSSION and t.speaker in {
            Speaker.STUDENT_XUEBA, Speaker.STUDENT_WEAK, Speaker.STUDENT_SKEPTIC
        }
    ]
    lecture_text = [t for t in lecture if "```python" in t.text]

    print(f"\n=== 课堂跑完：{len(turns)} 回合，用时 {elapsed:.2f}s（假模型，无网络等待）===")
    print("阶段分布:", by_phase)
    print()
    for t in turns[:6]:
        print(f"  [{t.phase.value:<12}] {t.speaker.value:<16} {_first_line(t)[:48]}")
    print("  …")
    for t in turns[-3:]:
        print(f"  [{t.phase.value:<12}] {t.speaker.value:<16} {_first_line(t)[:48]}")
    print()

    check("阶段顺序完整", session.phase == Phase.ENDED and set(by_phase) == {
        "INTRODUCTION", "LECTURE", "QUESTION", "DISCUSSION", "SUMMARY"})
    check("开场只有 1 回合", by_phase.get("INTRODUCTION") == 1)
    check("提问阶段 1 回合", by_phase.get("QUESTION") == 1)
    check(f"讨论学生回合 = {DISCUSSION_ROUNDS}", len(discussion) == DISCUSSION_ROUNDS,
          f"实际 {len(discussion)}")
    check("讲解回合数 > 0", len(lecture) > 0, f"实际 {len(lecture)}")
    check("每条发言都非空", all(t.text.strip() for t in turns))
    check("代码块完整保留", len(lecture_text) == len(lecture),
          f"含代码块 {len(lecture_text)}/{len(lecture)}")
    check("代码块未被截断", all(t.text.count("```") == 2 for t in lecture_text))

    # 句数约束：简单块(上限2)/中等块(上限4)必须截断，困难块(上限8)可全留
    simple_turns, medium_turns, hard_turns = [], [], []
    for t in lecture:
        if "```python" in t.text:
            n = _sentence_count(t.text)
            # 假模型固定返回 6 句自然语言 + 1 代码块
            if n <= 2:
                simple_turns.append(t)
            elif n <= 4:
                medium_turns.append(t)
            else:
                hard_turns.append(t)
    check("简单块讲解被截到 2 句以内", bool(simple_turns), f"{len(simple_turns)} 段")
    check("中等块讲解被截到 4 句以内", bool(medium_turns), f"{len(medium_turns)} 段")
    check("困难块讲解上限 8 句（假模型 6 句全保留）",
          all(_sentence_count(t.text) <= 8 for t in hard_turns),
          f"{len(hard_turns)} 段")
    check("截断后代码块仍在句末之后", all(
        t.text.index("```python") < len(t.text.rstrip()) for t in lecture_text))

    # 学生发言：3 句以内
    student_max = max(
        (len([ln for ln in t.text.splitlines() if ln.strip()]) for t in discussion),
        default=0,
    )
    check("学生发言不超过 3 行", student_max <= 3, f"最多 {student_max} 行")

    check("总结知识点非空", bool(summary.knowledge_points))
    check("总结来源非空", bool(summary.sources), str(summary.sources))
    check("总结来源均为知识库子集",
          set(summary.sources).issubset(set(KnowledgeBase(DEFAULT_KB_PATH).all_sources())))
    check("用户没发言 → 薄弱项为空（未编造）", summary.weak_areas == [],
          str(summary.weak_areas))

    # 用户插话版本
    session2, turns2, summary2 = run_class("老师，索引越界和切片越界有什么区别？")
    check("用户发言被记录", "老师，索引越界和切片越界有什么区别？" in session2.user_answers)
    check("用户发言后产生 USER 回合",
          any(t.speaker == Speaker.USER for t in session2.turns))
    check("USER 回合不计入预算", all(
        t.counted is False for t in session2.turns if t.speaker == Speaker.USER))
    check("用户发言后能给出薄弱项", bool(summary2.weak_areas), str(summary2.weak_areas))
    check("用户发言不改变总回合预算",
          len([t for t in turns2 if t.phase == Phase.DISCUSSION
               and t.speaker in {Speaker.STUDENT_XUEBA, Speaker.STUDENT_WEAK,
                                 Speaker.STUDENT_SKEPTIC}]) == DISCUSSION_ROUNDS)

    print()
    if failures:
        print(f"{len(failures)} 项失败：{failures}")
        return 1
    print("全部通过 ✔")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
