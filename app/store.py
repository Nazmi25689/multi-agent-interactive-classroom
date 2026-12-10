"""课程历史存储：把每节课落成 JSON 文件，重启后还能翻回来复习。

设计取舍：
- 用文件而不是数据库：零依赖、可直接用编辑器看、评审复制走也能读；
- 一个会话一个文件，文件名就是 session id，写入走「临时文件 + 原子替换」，
  避免进程被杀时留下半截 JSON；
- 列表接口只读索引区（不解析 turns），课程多了也不会慢。
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class SessionStore:
    """会话存档：data/history/<sid>.json"""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def path_for(self, session_id: str) -> Path:
        # 会话 id 由后端生成（uuid4 前 8 位），这里再兜一层，挡住路径穿越
        safe = "".join(ch for ch in session_id if ch.isalnum() or ch in "-_")
        return self.root / f"{safe}.json"

    def save(self, record: dict[str, Any]) -> None:
        sid = str(record.get("id") or "")
        if not sid:
            raise ValueError("record 缺少 id")
        record = dict(record)
        record.setdefault("created_at", _now())
        record["updated_at"] = _now()

        target = self.path_for(sid)
        # 先写同目录临时文件，再 os.replace：POSIX/Windows 都是原子替换
        fd, tmp = tempfile.mkstemp(dir=str(self.root), prefix=f".{sid}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(record, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, target)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def load(self, session_id: str) -> dict[str, Any] | None:
        target = self.path_for(session_id)
        if not target.exists():
            return None
        try:
            return json.loads(target.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            # 文件坏了就当没有，不让一条坏记录拖垮整个服务
            return None

    def list(self) -> list[dict[str, Any]]:
        """按更新时间倒序列出所有课程（只带列表需要的字段）。"""
        items: list[dict[str, Any]] = []
        for path in self.root.glob("*.json"):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            session = raw.get("session") or {}
            turns = session.get("turns") or []
            items.append(
                {
                    "id": raw.get("id"),
                    "topic": raw.get("topic") or session.get("topic") or "未命名课程",
                    "phase": session.get("phase") or "ENDED",
                    "turn_count": len(turns),
                    "created_at": raw.get("created_at"),
                    "updated_at": raw.get("updated_at"),
                    "ended": str(session.get("phase")) == "ENDED",
                    "has_summary": bool(raw.get("summary")),
                    "generated": bool(raw.get("material")),
                }
            )
        items.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
        return items

    def delete(self, session_id: str) -> bool:
        target = self.path_for(session_id)
        if not target.exists():
            return False
        target.unlink()
        return True
