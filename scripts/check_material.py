"""讲义体检工具：判断一份 Markdown 材料能不能支撑一节完整的课。

用法：
    python scripts/check_material.py <讲义.md>
    python scripts/check_material.py data/knowledge/lists_and_loops.md
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.knowledge import KnowledgeBase  # noqa: E402

DIFFICULTY_PARTS = {"简单": 1, "中等": 2, "困难": 3}

# 判据（来自实际课堂结构）
MIN_CHUNKS = 4          # 少于 4 块，讨论/刷新没有素材
GOOD_CHUNKS = (8, 12)   # 一节课比较舒服的知识点数量
MIN_CHARS = 40          # 正文太短，模型没什么可讲
MAX_CHARS = 1200        # 正文太长，会被句数上限截断成碎片
SECONDS_PER_PART = 4    # 每段讲解约 4 秒（实测 1.6 秒/回合，留余量）


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python scripts/check_material.py <讲义.md>")
        return 2

    path = Path(sys.argv[1])
    if not path.exists():
        print(f"[错误] 文件不存在: {path}")
        return 2

    kb = KnowledgeBase(path)
    chunks = kb.all_chunks()
    if not chunks:
        print("[不合格] 一个知识点都没切出来。")
        print("        原因：材料里没有 `## 标题` 行（注意必须是两个井号 + 空格）。")
        return 1

    problems: list[str] = []
    warnings: list[str] = []
    total_parts = 0

    print(f"\n材料：{path.name}")
    print(f"切出知识点：{len(chunks)} 个\n")
    print(f"{'#':<3}{'标题':<24}{'字数':>6}{'难度':>6}{'预计段数':>9}")
    print("-" * 52)
    for i, c in enumerate(chunks, 1):
        chars = len(c.text)
        parts = DIFFICULTY_PARTS.get(c.difficulty, 2)
        total_parts += parts
        title = c.source.rsplit("/", 1)[-1]
        show = title if len(title) <= 22 else title[:21] + "…"
        print(f"{i:<3}{show:<24}{chars:>6}{c.difficulty:>6}{parts:>9}")

        if chars < MIN_CHARS:
            problems.append(f"「{title}」正文只有 {chars} 字，太短（建议 ≥ {MIN_CHARS} 字）")
        if chars > MAX_CHARS:
            warnings.append(f"「{title}」正文 {chars} 字偏长，讲解会被句数上限截断（建议 ≤ {MAX_CHARS} 字）")
        if "```" in c.text and c.text.count("```") % 2:
            problems.append(f"「{title}」里的 ``` 围栏数量是奇数，代码块没有闭合")

    est_seconds = total_parts * SECONDS_PER_PART + 4 * 4  # 讲解 + 开场/提问/总结
    print("-" * 52)
    print(f"合计：{len(chunks)} 个知识点 → 约 {total_parts} 段讲解")
    print(f"预计课堂时长：约 {est_seconds // 60} 分 {est_seconds % 60} 秒"
          f"（讲解 {total_parts * SECONDS_PER_PART}s + 其他环节约 16s）")
    print(f"难度分布：" + "、".join(
        f"{d} {sum(1 for c in chunks if c.difficulty == d)} 个"
        for d in ("简单", "中等", "困难")
    ))

    if len(chunks) < MIN_CHUNKS:
        problems.append(f"只有 {len(chunks)} 个知识点，少于 {MIN_CHUNKS} 个，"
                        f"讨论环节会没东西可聊（建议 8~12 个）")
    elif not (GOOD_CHUNKS[0] <= len(chunks) <= GOOD_CHUNKS[1]):
        warnings.append(f"知识点 {len(chunks)} 个，不在建议区间 "
                        f"{GOOD_CHUNKS[0]}~{GOOD_CHUNKS[1]} 内（也能用，但节奏会偏短或偏长）")

    if not any("```" in c.text for c in chunks):
        warnings.append("整份材料没有一个代码块，编程课的演示效果会偏弱")

    print()
    if problems:
        print("[不合格] 有 %d 个必须修的问题：" % len(problems))
        for p in problems:
            print("  ✗ " + p)
    if warnings:
        print("[建议改进] %d 条：" % len(warnings))
        for w in warnings:
            print("  ! " + w)
    if not problems:
        print("[合格] 这份材料可以直接上课 ✔")
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
