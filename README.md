# 多智能体互动课堂

> 一个由 7 个 AI 角色协作授课的「一对一互动课堂」Web 应用。
> 学生不再看单向视频：老师按知识点分步讲解，三个 AI 同学实时提问、质疑、暴露误区，
> 学生随时插话打断，下课前自动生成带讲义出处的课堂总结与个人薄弱项。

**课程主题**：Python 列表与循环（示例知识库，可替换任意学科）

---

## 1. 为什么做这个

真实课堂有三个解决不了的问题：

| 痛点 | 现状 |
| --- | --- |
| 老师只顾往前讲 | 听不懂也没人停下来重讲，一节课的疑问留到期末 |
| 网课视频是单向的 | 不能打断、不能质疑，看完等于没看 |
| 自学资料鱼龙混杂 | 不知道哪句话可信，学错了也不知道 |

本项目用多智能体把「课堂」重新拆开：**讲解、提问、质疑、总结分别由专门的 Agent 承担**，
并且每个 AI 的发言都必须基于本地讲义（带出处），不能自由发挥。

---

## 2. 多智能体设计

### 2.1 角色

| 角色 | 职责 | 说话风格 |
| --- | --- | --- |
| 总控 ORCHESTRATOR | 开场导入、串词、控制节奏 | 简短、明确今天讲什么 |
| 主讲 LECTURER | 按知识块分步讲解，带 Python 代码示例 | 严谨、每段只讲一个点 |
| 提问老师 QUESTIONER | 讲完一个知识点抛一个问题检检 | 引导式提问 |
| 学霸同学 STUDENT_XUEBA | 快速理解、补充要点、给出更优写法 | 自信、爱总结 |
| 基础薄弱同学 STUDENT_WEAK | 暴露真实困惑、追问「为什么」 | 犹豫、口语化 |
| 质疑同学 STUDENT_SKEPTIC | 挑刺、抬杠、逼出边界条件 | 尖锐、爱举反例 |
| 课堂总结 SUMMARIZER | 收尾，输出知识点/易错点/薄弱项 | 简洁、结构化 |

学生的角色是**随时插话**：一输入就直接打断，由当前阶段的角色回应，不消耗课堂预算。

### 2.2 课堂状态机

```
INTRODUCTION ──1回合──▶ LECTURE ──18回合──▶ QUESTION ──1回合──▶
DISCUSSION ──16个学生回合──▶ SUMMARY ──1回合──▶ ENDED
```

- **LECTURE 预算不固定**：按知识块的 `difficulty` 拆分讲解粒度
  （简单 1 段 / 中等 2 段 / 困难 3 段），9 个知识点共 18 段，越难讲得越细。
- **DISCUSSION 预算**：16 个学生回合，每 4 个学生回合由提问老师抛一个新话题，
  保证讨论不跑偏。
- **用户插话**、**话题刷新**、**AI 回应用户** 三类回合都 `counted=false`，
  不计入任何阶段预算 —— 所以学生聊得再多，课堂节奏也不会被打乱。
- **总结只出现一次**：`SUMMARY` 阶段说完收尾语立刻 `ENDED`，
  `ENDED` 之后 `next_turn` 永远返回 `None`；总结接口在课程结束前返回 `409`，
  只有真的结束才允许调用 `finish()`。
- **提前下课**：`POST /sessions/{sid}/end` 直接把会话推进到 `ENDED`，
  总结基于已发生的回合生成 —— 演示时不用真的等满 40 回合。

### 2.3 防跑偏设计（每一条都对应一个真实 bug）

| 机制 | 解决的问题 |
| --- | --- |
| 每条发言强制句数上限（学生 3 句，主讲按难度 2/4/8 句），代码块不占预算 | 模型爱写小作文，消息太长没人读 |
| 主讲每回合只取 **1 个知识块**，按讲义顺序讲 | 一次性塞全部知识块 → 内容重复 |
| 所有 Agent 发言必须带 `sources`，且过滤为知识库子集 | 讲解幻觉、无出处 |
| 薄弱项只从**真实学生发言**推导；没发言就返回空 | 模型编造「你的薄弱项」 |
| 收尾语兜底 | 模型只返回总结字段时，渲染出空气泡 |
| 单一合法发言人校验 | 多智能体互相抢话、跑题 |

---

## 3. 技术架构

```
浏览器 (原生 HTML/CSS/JS)
   │  POST /sessions  →  POST /sessions/{sid}/step  →  GET /summary
   ▼
FastAPI (app/main.py)
   │  会话管理 + 总结缓存 + 错误映射(503) + /health
   ▼
Orchestrator (app/orchestrator.py)
   │  状态机 / 发言人选择 / 句数约束 / 讲解计划 / 薄弱项推导
   ├── Agents (app/agents.py)      7 个角色的提示词
   ├── KnowledgeBase (app/knowledge.py)  BM25 + jieba 分词的本地讲义检索
   └── LLMClient (app/llm.py)      OpenAI 兼容协议，超时/限流自动重试
   ▼
大模型（本机 Ollama，或其他 OpenAI 兼容服务）
```

**为什么用 BM25 而不是向量检索**：讲义只有 9 个知识块，BM25 + 中文分词已经足够准，
零额外依赖、零额外部署成本，检索结果还能直接当「出处」展示。

---

## 4. 目录结构

```
.
├── app/
│   ├── config.py         环境变量与路径（自动加载 .env）
│   ├── knowledge.py      讲义切块 + BM25 检索
│   ├── llm.py            LLM 客户端（重试 / JSON 模式）
│   ├── schemas.py        Pydantic 数据模型
│   ├── agents.py         7 个角色的提示词
│   ├── orchestrator.py   课堂状态机（核心）
│   └── main.py           FastAPI 应用与路由
├── data/knowledge/
│   └── lists_and_loops.md   讲义（按 ## 标题切块，可直接替换成别的学科）
├── frontend/
│   ├── index.html
│   ├── style.css
│   ├── app.js            回合渲染 + 进度标签 + 回放 + 小测 + 总结面板
│   └── vendor/           marked / highlight.js / 主题（已本地化，离线可用）
├── tests/                pytest 单测
├── docs/
│   └── 演示脚本.md        3 分钟演示流程与答辩要点
├── requirements.txt      运行时依赖（锁版本）
├── requirements-dev.txt  测试依赖
├── .env.example          环境变量模板
└── Dockerfile
```

---

## 5. 本地运行

### 5.1 准备

需要 Python 3.10+（开发验证于 3.12）。

```bash
cd <项目根目录>
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

国内网络建议加镜像：

```bash
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

### 5.2 配置大模型

参赛复现可以使用本机 Ollama。首次需要联网下载安装 [Ollama](https://ollama.com/download) 和模型，然后在项目目录运行以下命令。Windows PowerShell：

```powershell
ollama pull qwen3.5:4b-q4_K_M
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

这些命令可直接在 PowerShell 中运行，无需运行 `.ps1` 文件或激活虚拟环境。复制模板时会保留已有 `.env`。复用已有项目时，请确认本机 `.env` 中的三项设置：

```ini
LLM_BASE_URL=http://127.0.0.1:11434/v1
LLM_API_KEY=ollama
LLM_MODEL=qwen3.5:4b-q4_K_M
```

保持 Ollama 运行，在项目目录启动课堂服务：

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

在浏览器打开 <http://127.0.0.1:8000/>，点「试学示例课」，或新建一节课并生成大纲。模型和 Python 依赖下载完成后，课堂模型请求在本机执行。参赛提交包使用 `.env.example`，去掉本机 `.env`、历史课程数据和模型缓存。若部署成评委可以直接访问的网址，由部署主机安装和运行 Ollama，评委只需浏览器。

### 5.3 启动

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

打开 <http://127.0.0.1:8000>，点「试学示例课」使用内置讲义，或从「新建课程」输入主题、生成大纲，再用 AI 生成讲义并开课。上课后可用「自动播放」或手动推进。点「提前下课」即可结束课程，课后总结会基于已经发生的回合生成。

先自检一次：

```bash
curl http://127.0.0.1:8000/health
```

```json
{"status":"ok","llm_model":"qwen3.5:4b-q4_K_M","llm_base_url":"http://127.0.0.1:11434/v1","missing_env":[],"kb_sources":9,"sessions":0}
```

`status` 为 `degraded` 表示 `missing_env` 里还有没配的变量。

### 5.4 提速 / 控时长

一节课完整跑完 40 回合，按 DeepSeek 平均 3~8 秒/回合，约 3~5 分钟。
答辩想压到 2 分钟内，可以只讲一半：

```ini
LECTURE_MAX_SEGMENTS=10
```

按「整块」截断（宁可少讲一个知识点，也不把一个知识点切成半截），
讲解从 18 段收敛到 9 段左右，全课约 30 回合。

### 5.5 真模型验收（强烈建议先跑一次）

单元测试用的是假 LLM，只能证明流程不崩。真正影响观感的是「讲得对不对」，
所以配好 `.env` 后先跑这个脚本，它在 30 秒内跑一小节课并逐项检查：

```bash
python scripts/verify_live.py
python scripts/verify_live.py --full  # 额外验收 AI 备课、生成课的讲义出处和课后小测
```

它会打印每段讲解的原文、句数、耗时与来源，并检查：

- 讲解不空、代码块围栏成对、长短有区分（不是一句话敷衍，也不超 8 句）；
- 学生提问后，AI 是否正面接住了问题里的关键词（而不是继续念流程）；
- 课堂总结的知识点、来源是否来自知识库（没编造出处）、薄弱项是否基于真实发言。

全部 PASS 再录演示视频；有 FAIL 说明是提示词要调，不是代码 bug，
把没通过的原文贴出来按实际输出改 prompt 即可。

跑真模型时终端会打印每个回合的耗时，用来估算演示时长：

```text
2026-12-02 17:30:01 INFO classroom.orchestrator | 回合完成 session=ab12cd34 phase=LECTURE speaker=LECTURER chars=186 ms=4210 progress=知识点 2/18 · 列表索引与切片（第 1/3 部分）
```

`LOG_LEVEL=DEBUG` 可以看到更多细节。

---

## 6. 华为云部署

项目是单容器应用，三种方式任选，**推荐方式一**（最快、最少踩坑）。

### 方式一：弹性云服务器 ECS + Docker

1. 购买 ECS（2 核 4G 足够，镜像 Ubuntu 22.04）。
2. **安全组**放通入方向 `8000` 端口（来源 `0.0.0.0/0`）。
3. 上传代码并构建运行：

```bash
# 在 ECS 上
git clone <你的仓库> classroom && cd classroom
# 或 scp 上传后用 unzip 解压
sudo docker build -t classroom .
sudo docker run -d --name classroom -p 8000:8000 \
  -e LLM_BASE_URL=https://api.deepseek.com/v1 \
  -e LLM_API_KEY=sk-你的key \
  -e LLM_MODEL=deepseek-chat \
  classroom
```

4. 访问 `http://<ECS 公网IP>:8000`，再访问 `/health` 确认 `status: ok`。

密钥写在 `-e` 里会进 shell 历史，正式提交时建议用 `--env-file .env`。

### 方式二：容器镜像服务 SWR + 云容器引擎 CCE

```bash
docker build -t classroom .
docker tag classroom swr.cn-north-4.myhuaweicloud.com/<组织>/classroom:1.0
docker login swr.cn-north-4.myhuaweicloud.com
docker push swr.cn-north-4.myhuaweicloud.com/<组织>/classroom:1.0
```

在 CCE 里创建工作负载：镜像填上面的地址，容器端口 `8000`，
环境变量填 `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`，
服务类型选 `LoadBalancer` 即可拿到公网地址。

### 方式三：Flexus 应用服务器 / 裸机直接跑

```bash
pip install -r requirements.txt
nohup uvicorn app.main:app --host 0.0.0.0 --port 8000 > app.log 2>&1 &
```

用 `nohup` 或 `systemd` 托管，避免 SSH 断开就停服。

### 部署检查清单

- [ ] `GET /health` 返回 `status: ok`、`kb_sources: 9`
- [ ] 首页能打开，样式正常（静态资源是本地 vendor，不依赖外网 CDN）
- [ ] 能完整跑完一节课，最后一个气泡是收尾语，总结面板出现在最后
- [ ] 总结里的「出处」有内容、「个人薄弱项」在没发言时显示为空提示
- [ ] 换个网络/手机 4G 也能打开（确认公网可达，不是只有本机能访问）

---

## 7. 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 健康检查 + 配置自检（云平台探活用，不含密钥） |
| POST | `/sessions` | 创建课堂，body `{"topic": "..."}` → `{"session_id": "..."}` |
| POST | `/sessions/{sid}/step` | 推进一回合。body 可选 `{"input": "学生发言"}`；课程结束返回 `{"done": true}` |
| POST | `/sessions/{sid}/end` | 提前下课：立刻进入 `ENDED`，之后不再产出回合（幂等） |
| GET | `/sessions/{sid}/summary` | 课堂总结（未结束返回 409，结果按会话缓存；已交小测则并入错题） |
| GET | `/sessions/{sid}/turns` | 课堂回放用：按顺序返回已发生的全部回合 |
| POST | `/sessions/{sid}/explain` | 「再讲细一点」：对当前知识点补一段讲解，不推进进度、不计回合 |
| GET | `/sessions/{sid}/source?name=` | 取某条来源的讲义原文（点击气泡下方徽章时用） |
| GET | `/sessions/{sid}/quiz` | 课后小测（3 题，未开始返回 409，按会话缓存） |
| POST | `/sessions/{sid}/quiz/submit` | 提交答案 `{"answers": [...]}` → 得分 / 逐题反馈 / 薄弱点 |
| POST | `/prepare/outline` | 关键词 → 教学大纲：body `{"topic","keywords","level","minutes"}` |
| POST | `/prepare/lesson` | 大纲 → 生成讲义并开课：返回 `session_id` 与生成的 Markdown |

错误约定：`404` 会话不存在、`422` 参数空白、`409` 课程未结束、`503` 模型侧故障（可重试）。

`AgentTurn` 结构：

```json
{"speaker": "LECTURER", "text": "...", "phase": "LECTURE",
 "sources": ["python/列表索引与切片"], "counted": true,
 "progress": "知识点 2/18 · 列表索引与切片（第 1/3 部分）"}
```

`progress` 只有主讲回合有值，前端据此显示「正在讲第几个知识点」；
其他角色为 `null`。

`Summary` 结构：

```json
{"knowledge_points": ["..."], "key_points": ["..."],
 "common_mistakes": ["..."], "weak_areas": ["..."],
 "sources": ["python/..."]}
```

---

## 8. 测试

```bash
pip install -r requirements-dev.txt
pytest -q
```

覆盖：讲义检索、LLM 客户端（重试/异常/JSON 解析）、阶段合法发言人、
单回合单发言人、讲解中插话合法性、总结出处子集、API 全流程与错误码、
句数截断（`` ` `` 代码块不占预算、句号+换行只算一句）。

以下是三个冒烟脚本（不在 pytest 里，因为都要起本地假模型服务或真实 HTTP 服务）：

```bash
python scripts/probe_e2e.py    # 假 LLM 跑完整节课：40 回合、句数、总结、薄弱项
python scripts/verify_live.py  # 真 LLM 跑一小节课：讲解质量、能否接住提问、总结是否编造
```

`probe_e2e.py` 不消耗任何 API 额度，改完状态机先跑它；
`verify_live.py` 才消耗真实额度（约 6 次调用），改完提示词跑它。

---

## 9. 常见问题

**启动日志提示缺少环境变量** —— `.env` 没建或 Key 没填，`/health` 的 `missing_env` 会列出缺哪些。

**第一次调用很慢** —— jieba 首次加载词典约 0.4 秒，之后正常。

**`IndentationError` / 中文乱码（Windows）** —— 控制台用 UTF-8：

```powershell
$env:PYTHONIOENCODING="utf-8"; $env:PYTHONUTF8="1"
```

**端口被占用** —— 换 `--port 8001`；云上记得同步改安全组。

**模型返回不是 JSON** —— `LLMClient.chat_json` 会抛 `LLMError`，接口转 `503`，
前端提示稍后重试；换更强模型或降低并发可缓解。

---

## 10. 后续规划

- [ ] 多学科知识库（把 `data/knowledge/*.md` 换成数学、英语即可复用）
- [ ] 学情分析：跨课程累计薄弱项，生成个人复习计划
- [ ] 测评出题 Agent + 自动批改
- [ ] 课堂录像回放与任意时刻插话
