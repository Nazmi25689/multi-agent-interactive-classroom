"""应用配置模块：从环境变量读取设置。

所有默认路径都基于本文件位置推导（项目根 = app/ 的上一级目录），
因此无论从哪个工作目录启动 uvicorn，知识库和前端静态文件都能正确找到。
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

# 项目根目录：app/config.py → app/ → 项目根
PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
# 知识库默认目录（data/knowledge/*.md）
DEFAULT_KB_PATH: Path = PROJECT_ROOT / "data" / "knowledge"
# 前端静态文件目录（index.html / app.js / style.css / vendor/）
FRONTEND_DIR: Path = PROJECT_ROOT / "frontend"


def _env_path(name: str, default: Path) -> Path:
    """读取路径型环境变量；未设置或为空时用默认值，并展开成绝对路径。"""
    raw = os.environ.get(name, "").strip()
    return Path(raw).expanduser().resolve() if raw else default


def load_dotenv(path: Path | None = None) -> None:
    """把项目根目录的 .env 读进 os.environ（不覆盖已存在的环境变量）。

    只支持 ``KEY=VALUE`` 与 ``#`` 注释这种最简格式，不引入额外依赖。
    已用 ``export``/``$env:`` 显式设置的环境变量优先级更高，不会被覆盖。
    """
    env_file = path or (PROJECT_ROOT / ".env")
    try:
        if not env_file.is_file():
            return
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        # 读不到 .env 就当没配，由 /health 与启动日志提示缺失项
        return


load_dotenv()


@dataclass
class Settings:
    """应用配置，字段默认从环境变量读取。"""

    llm_base_url: str = field(default_factory=lambda: os.environ.get("LLM_BASE_URL", ""))
    llm_api_key: str = field(default_factory=lambda: os.environ.get("LLM_API_KEY", ""))
    llm_model: str = field(default_factory=lambda: os.environ.get("LLM_MODEL", ""))
    kb_path: Path = field(default_factory=lambda: _env_path("KB_PATH", DEFAULT_KB_PATH))

    def missing_llm_fields(self) -> list[str]:
        """返回缺失的 LLM 配置项名，用于启动自检与 /health 提示。"""
        missing = []
        if not self.llm_base_url.strip():
            missing.append("LLM_BASE_URL")
        if not self.llm_api_key.strip():
            missing.append("LLM_API_KEY")
        if not self.llm_model.strip():
            missing.append("LLM_MODEL")
        return missing
