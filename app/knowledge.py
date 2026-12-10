"""知识库检索模块：读取 Markdown 并按 ## 标题切块，使用 BM25 检索。

切块时解析正文首行的 <!-- 难度：困难/中等/简单 --> 标注，写入 Chunk.difficulty。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import jieba
from rank_bm25 import BM25Okapi


@dataclass
class Chunk:
    """知识库切块。"""

    id: str
    text: str
    source: str
    difficulty: str = "中等"


class KnowledgeBase:
    """基于 Markdown 的知识库，使用 BM25 + jieba 进行中文检索。"""

    def __init__(self, path: str | Path, source_prefix: str = "python") -> None:
        self.path = Path(path)
        self.source_prefix = source_prefix or "python"
        self.chunks: list[Chunk] = []
        self._load()

    # ------------------------------------------------------------------
    # 加载与切块
    # ------------------------------------------------------------------
    def _load(self) -> None:
        """读取 Markdown 文件，按 ## 标题切块。"""
        if not self.path.exists():
            return

        if self.path.is_file():
            md_files: list[Path] = [self.path]
        else:
            md_files = sorted(self.path.rglob("*.md"))

        for md_file in md_files:
            try:
                content = md_file.read_text(encoding="utf-8")
            except Exception:
                # 单个文件读取失败不影响整体加载
                continue

            self._ingest_text(content, md_file.name)

    def _ingest_text(self, content: str, file_name: str) -> None:
        """把一段 Markdown 切成知识块并追加到 self.chunks（文件与内存文本共用）。"""
        for title, body in self._split_by_heading(content):
            slug = self._slug(title)
            source = f"{self.source_prefix}/{slug}"
            chunk_id = f"{file_name}#{slug}"
            difficulty, clean_body = self._parse_difficulty(body)
            self.chunks.append(
                Chunk(
                    id=chunk_id,
                    text=clean_body,
                    source=source,
                    difficulty=difficulty,
                )
            )

    @classmethod
    def from_text(
        cls, text: str, source_prefix: str = "python", name: str = "material"
    ) -> "KnowledgeBase":
        """用一段 Markdown 文本直接构建知识库（不落盘），供 AI 备课即时成课。

        切块规则与文件版完全一致：每个 ## 标题一块、首行可写难度标注。
        """
        kb = cls.__new__(cls)
        kb.path = Path(f"{name}.md")
        kb.source_prefix = source_prefix or "python"
        kb.chunks = []
        kb._ingest_text(text, f"{name}.md")
        return kb

    @staticmethod
    def _slug(title: str) -> str:
        """将标题转为 slug：去掉首尾空白，保留中文与可见字符。"""
        return title.strip()

    @staticmethod
    def _parse_difficulty(body: str) -> tuple[str, str]:
        """从正文第一行解析难度标注，返回 (难度, 清理后的正文)。

        若第一行匹配 <!-- 难度：困难/中等/简单 -->，读入难度并从正文删除该行；
        缺省为「中等」。
        """
        pattern = re.compile(r"^\s*<!--\s*难度：(困难|中等|简单)\s*-->\s*$")
        lines = body.split("\n")
        if lines:
            match = pattern.match(lines[0])
            if match:
                difficulty = match.group(1)
                remaining = "\n".join(lines[1:]).strip()
                return difficulty, remaining
        return "中等", body

    @staticmethod
    def _split_by_heading(content: str) -> list[tuple[str, str]]:
        """按 ## 标题切分正文，返回 (标题, 正文) 列表。"""
        pattern = re.compile(r"^##\s+(.+)$", re.MULTILINE)
        matches = list(pattern.finditer(content))
        result: list[tuple[str, str]] = []
        for i, match in enumerate(matches):
            title = match.group(1).strip()
            start = match.end()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(content)
            body = content[start:end].strip()
            result.append((title, body))
        return result

    # ------------------------------------------------------------------
    # 检索
    # ------------------------------------------------------------------
    def retrieve(self, query: str, k: int = 3) -> list[Chunk]:
        """检索与查询最相关的 k 个切块。

        使用 BM25Okapi 评分，中文通过 jieba 分词。
        本方法永不抛异常；空查询返回前 k 个切块。
        """
        try:
            if not query or not query.strip():
                return self.chunks[:k]

            if not self.chunks:
                return []

            query_tokens = list(jieba.cut(query))
            corpus = [list(jieba.cut(c.text)) for c in self.chunks]
            bm25 = BM25Okapi(corpus)
            scores = bm25.get_scores(query_tokens)

            ranked = sorted(
                zip(self.chunks, scores), key=lambda x: x[1], reverse=True
            )
            return [chunk for chunk, _score in ranked[:k]]
        except Exception:
            # 检索失败时返回空列表，保证调用方不受异常影响
            return []

    # ------------------------------------------------------------------
    # 元信息
    # ------------------------------------------------------------------
    def all_sources(self) -> list[str]:
        """返回所有去重后的 source 列表，保持首次出现顺序。"""
        sources: list[str] = []
        seen: set[str] = set()
        for chunk in self.chunks:
            if chunk.source not in seen:
                seen.add(chunk.source)
                sources.append(chunk.source)
        return sources

    def all_chunks(self) -> list[Chunk]:
        """返回全部切块，按 Markdown 文档出现顺序（即教材编写顺序）。

        讲解环节用它来决定授课顺序：课堂要按「创建 → 索引切片 → 常用方法 →
        for → while → range → break → 推导式 → 常见错误」的教材顺序推进，
        而不是按 BM25 相关度打乱（否则一上课先讲 range 函数，学生听不懂）。
        """
        return list(self.chunks)
