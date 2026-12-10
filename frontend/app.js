/* 多智能体互动课堂 —— 前端逻辑
 * 导出函数：startSession / sendMessage / connectStream / renderTurn / renderSummary
 * 功能：回合制交互、用户输入响应、节奏控制（占位气泡 + 相邻间隔 + 淡入）、
 *       暂停/继续、Markdown 渲染 + 代码高亮 + 来源徽章
 */

/* Speaker 中文名映射 */
const SPEAKER_NAMES = {
  ORCHESTRATOR: '总控',
  LECTURER: '主讲老师',
  QUESTIONER: '提问老师',
  STUDENT_XUEBA: '学霸同学',
  STUDENT_WEAK: '基础薄弱同学',
  STUDENT_SKEPTIC: '质疑同学',
  SUMMARIZER: '课堂总结',
  USER: '我',
};

/* Speaker 头像 emoji 映射 */
const SPEAKER_EMOJI = {
  ORCHESTRATOR: '🎛️',
  LECTURER: '📚',
  QUESTIONER: '❓',
  STUDENT_XUEBA: '🧠',
  STUDENT_WEAK: '🌱',
  STUDENT_SKEPTIC: '🔍',
  SUMMARIZER: '📋',
  USER: '🙋',
};

/* 阶段中文名映射 */
const PHASE_NAMES = {
  INTRODUCTION: '开场',
  LECTURE: '授课',
  QUESTION: '提问',
  DISCUSSION: '讨论',
  SUMMARY: '总结',
  ENDED: '已结束',
};

/* 节奏控制参数 */
const PLACEHOLDER_MIN_MS = 800;  // 占位气泡最短停留
const PLACEHOLDER_MAX_MS = 1200; // 占位气泡最长停留
const MIN_GAP_MS = 1000;         // 相邻两条消息之间的最小间隔
const AUTO_PLAY_INTERVAL_MS = 1200; // 自动播放推进间隔

/* ---------- 基础工具 ---------- */

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

/* ---------- Markdown 渲染 ---------- */

/* marked 的代码块渲染器：把 ```python 围栏代码块直接渲染为
 * <pre><code class="language-python">…</code></pre>，并调 highlight.js 高亮。
 * 不用占位符，避免 ***CODEBLOCK_N*** 字面量泄漏到页面。
 *
 * 关键：marked v15 的 renderer.code 第一个参数是 token 对象
 * { type, raw, lang, text }，不是字符串！必须取 .text 才能拿到代码文本，
 * 否则直接拼接对象会产生 [object Object]。
 * 防御性处理：兼容 string（旧版 marked）和 object（v15）两种情况，
 * 任何异常都降级为转义纯文本，绝不让 [object Object] 进入 DOM。
 */
function makeMarkedRenderer() {
  const renderer = new window.marked.Renderer();
  renderer.code = function (code, language) {
    // marked v15: code 是 token 对象 { type, raw, lang, text }
    // 旧版 marked: code 是字符串
    let codeText;
    if (typeof code === 'string') {
      codeText = code;
    } else if (code && typeof code.text === 'string') {
      codeText = code.text;
    } else {
      codeText = String(code || '');
    }
    // 语言：优先用 language 参数（旧版），其次 token.lang（v15）
    let lang;
    if (typeof language === 'string' && language) {
      lang = language;
    } else if (code && typeof code.lang === 'string' && code.lang) {
      lang = code.lang;
    } else {
      lang = 'python';
    }
    let highlighted = '';
    if (window.hljs && typeof window.hljs.highlight === 'function') {
      try {
        const result = window.hljs.highlight(codeText, { language: lang });
        if (result && typeof result.value === 'string') {
          highlighted = result.value;
        } else {
          highlighted = escapeHtml(codeText);
        }
      } catch (e) {
        highlighted = escapeHtml(codeText);
      }
    } else {
      highlighted = escapeHtml(codeText);
    }
    if (typeof highlighted !== 'string') {
      highlighted = escapeHtml(codeText);
    }
    return '<pre><code class="hljs language-' + escapeHtml(lang) + '">' + highlighted + '</code></pre>';
  };
  return renderer;
}

/* 把 ```python 代码块渲染为 <pre><code>...</code>，调 highlight.js 高亮。
 * highlight.js 的 highlight() 返回对象，取 .value 字符串插入 DOM，
 * 避免把对象本身塞进页面导致 [object Object]。
 * 防御性处理：确保 .value 是字符串，任何异常都降级为转义纯文本。
 */
function renderCodeBlock(code) {
  const lang = 'python';
  // 降级路径中 code 来自正则匹配，应为字符串；但防御性处理对象情况
  const codeText = typeof code === 'string' ? code : (code && typeof code.text === 'string' ? code.text : String(code || ''));
  let highlighted = '';
  if (window.hljs && typeof window.hljs.highlight === 'function') {
    try {
      const result = window.hljs.highlight(codeText, { language: lang });
      if (result && typeof result.value === 'string') {
        highlighted = result.value;
      } else {
        highlighted = escapeHtml(codeText);
      }
    } catch (e) {
      highlighted = escapeHtml(codeText);
    }
  } else {
    highlighted = escapeHtml(codeText);
  }
  if (typeof highlighted !== 'string') {
    highlighted = escapeHtml(codeText);
  }
  return '<pre><code class="hljs language-' + lang + '">' + highlighted + '</code></pre>';
}

/* 把正文文本渲染为 HTML：
 * - marked 可用时解析 Markdown（breaks: true 让单换行也换行）
 *   代码块经 renderer.code 直接高亮，不经过占位符
 * - 行内 `code` 由 marked 生成 <code>，CSS 处理等宽 + 浅底
 * - marked 不可用时降级：代码块用 renderCodeBlock，其余纯文本 + white-space:pre-wrap
 * 来源不混入正文（由 renderTurn 单独渲染在气泡底部）
 */
function renderMarkdown(text) {
  if (!text) return '';
  const safe = String(text);
  let html = '';
  if (window.marked) {
    try {
      html = window.marked.parse(safe, {
        renderer: makeMarkedRenderer(),
        breaks: true,
        gfm: true,
      });
    } catch (e) {
      /* 降级 */
    }
  }
  // 防御：确保返回值是字符串（marked 可能返回非字符串的异常情况）
  if (typeof html !== 'string') {
    html = '';
  }
  if (!html) {
    // 降级：代码块用 renderCodeBlock 高亮，其余纯文本保留换行
    const codes = [];
    const noCode = safe.replace(/```([\s\S]*?)```/g, (m, code) => {
      const idx = codes.length;
      codes.push(code);
      return `___CODEBLOCK_${idx}___`;
    });
    html = escapeHtml(noCode);
    html = html.replace(/___CODEBLOCK_(\d+)___/g, (m, idx) =>
      renderCodeBlock(codes[parseInt(idx, 10)])
    );
  }
  return html;
}

/* ---------- 渲染 ---------- */

let currentPhase = 'INTRODUCTION';

function updatePhase(phase) {
  currentPhase = phase;
  document.body.dataset.phase = PHASE_NAMES[phase] ? phase : 'IDLE';
  const stages = Array.from(document.querySelectorAll('[data-stage]'));
  const active = phase === 'ENDED' ? stages.length : stages.findIndex(stage => stage.dataset.stage === phase);
  stages.forEach((stage, index) => {
    stage.classList.toggle('stage-done', index < active);
    if (index === active) stage.setAttribute('aria-current', 'step');
    else stage.removeAttribute('aria-current');
  });
  const phaseBadge = document.getElementById('phaseBadge');
  if (phaseBadge) {
    phaseBadge.textContent = PHASE_NAMES[phase] || phase || '未开始';
  }
}

function setClassroomTopic(topic) {
  const title = document.getElementById('classroomTopic');
  if (title) title.textContent = topic;
}

function renderWelcome() {
  const chat = document.getElementById('chat');
  const template = document.getElementById('welcomeTemplate');
  if (!chat || !template) return;
  const welcome = document.createElement('div');
  welcome.id = 'emptyHint';
  welcome.append(template.content.cloneNode(true));
  chat.replaceChildren(welcome);
}

/* 本节总结缓存，供「下载笔记」使用 */
let lastSummary = null;

/* 把总结拼成 Markdown 文本（学生可以存下来当复习笔记） */
function summaryToMarkdown(summary) {
  const lines = ['# 课堂总结 · 列表与循环', ''];
  const section = (title, items, emptyText) => {
    lines.push('## ' + title, '');
    const list = Array.isArray(items) ? items : [];
    if (list.length === 0) {
      lines.push('_' + (emptyText || '无') + '_');
    } else {
      for (const it of list) lines.push('- ' + it);
    }
    lines.push('');
  };
  section('知识点清单', summary.knowledge_points);
  section('重难点', summary.key_points);
  section('高频错题', summary.common_mistakes);
  section('个人薄弱项', summary.weak_areas, '暂无发言记录，无法评估个人薄弱项');
  section('来源', summary.sources);
  return lines.join('\n');
}

/* 点击「下载笔记」：把总结导出为 .md 文件 */
function downloadSummary() {
  if (!lastSummary) return;
  const blob = new Blob([summaryToMarkdown(lastSummary)], {
    type: 'text/markdown;charset=utf-8',
  });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = '课堂总结-列表与循环.md';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/* 渲染总结面板：知识点清单、重难点、高频错题、个人薄弱项、来源 */
function renderSummary(summary) {
  lastSummary = summary;
  const panel = document.getElementById('summaryPanel');
  if (!panel) return;
  const empty = document.getElementById('summaryEmpty');
  const content = document.getElementById('summaryContent');
  if (empty) empty.hidden = true;
  if (content) content.hidden = false;

  const fill = (id, items, emptyText) => {
    const ul = document.getElementById(id);
    if (!ul) return;
    ul.innerHTML = '';
    const list = Array.isArray(items) ? items : [];
    if (list.length === 0) {
      const li = document.createElement('li');
      li.textContent = emptyText || '（无）';
      li.style.color = 'var(--muted)';
      ul.appendChild(li);
      return;
    }
    for (const it of list) {
      const li = document.createElement('li');
      li.textContent = it;
      ul.appendChild(li);
    }
  };

  fill('knowledgePoints', summary.knowledge_points);
  fill('keyPoints', summary.key_points);
  fill('commonMistakes', summary.common_mistakes);
  // 个人薄弱项：空列表显示「暂无发言记录，无法评估」，而非「（无）」
  fill('weakAreas', summary.weak_areas, '暂无发言记录，无法评估个人薄弱项');
  fill('summarySources', summary.sources);
}

/* 渲染一条真实消息气泡（正文走 Markdown 渲染，CSS 淡入动画）
 * sources 渲染成气泡底部的小号灰色徽章，不混入正文
 */
function renderTurn(turn) {
  const chat = document.getElementById('chat');
  if (!chat) return;
  const emptyHint = document.getElementById('emptyHint');
  if (emptyHint) emptyHint.hidden = true;

  const name = SPEAKER_NAMES[turn.speaker] || turn.speaker;
  const emoji = SPEAKER_EMOJI[turn.speaker] || '💬';
  const phase = PHASE_NAMES[turn.phase] || turn.phase;
  const isUser = turn.speaker === 'USER';

  const msg = document.createElement('div');
  msg.className = 'msg' + (isUser ? ' user' : '');
  msg.dataset.speaker = turn.speaker;

  const avatar = document.createElement('div');
  avatar.className = 'avatar';
  avatar.textContent = emoji;

  const body = document.createElement('div');
  body.className = 'msg-body';

  const head = document.createElement('div');
  head.className = 'msg-head';
  const speaker = document.createElement('span');
  speaker.className = 'speaker';
  speaker.textContent = name;
  const phaseTag = document.createElement('span');
  phaseTag.className = 'phase-tag';
  phaseTag.textContent = phase;
  head.appendChild(speaker);
  head.appendChild(phaseTag);
  // 主讲回合带进度标签，让观众知道现在讲到第几个知识点
  if (turn.progress) {
    const progressTag = document.createElement('span');
    progressTag.className = 'progress-tag';
    progressTag.textContent = turn.progress;
    head.appendChild(progressTag);
  }

  const text = document.createElement('p');
  text.className = 'msg-text';
  text.innerHTML = renderMarkdown(turn.text || '');

  body.appendChild(head);
  body.appendChild(text);

  // 来源渲染成气泡底部的小号灰色徽章，不混入正文；点一下看讲义原文
  if (Array.isArray(turn.sources) && turn.sources.length > 0) {
    const sources = document.createElement('div');
    sources.className = 'sources';
    for (const s of turn.sources) {
      // 用 button 而不是 span：键盘可聚焦、读屏能识别，也方便自动化点按
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'source-chip';
      chip.textContent = s;
      chip.title = '点击查看这一段讲义原文';
      chip.addEventListener('click', function () {
        openSource(s, chip);
      });
      sources.appendChild(chip);
    }
    body.appendChild(sources);
  }

  // 主讲气泡给一个「再讲细一点」：学生听不懂时不用重开课
  if (turn.speaker === 'LECTURER') {
    const actions = document.createElement('div');
    actions.className = 'msg-actions';
    const explain = document.createElement('button');
    explain.className = 'btn btn-ghost btn-sm explain-btn';
    explain.type = 'button';
    explain.textContent = '再讲细一点';
    explain.addEventListener('click', function () {
      requestExplainMore(explain);
    });
    actions.appendChild(explain);
    body.appendChild(actions);
  }

  msg.appendChild(avatar);
  msg.appendChild(body);
  chat.appendChild(msg);
  chat.scrollTop = chat.scrollHeight;
}

/* 显示「正在输入…」占位气泡，返回元素引用 */
function showPlaceholder(turn) {
  const chat = document.getElementById('chat');
  if (!chat) return null;
  const emptyHint = document.getElementById('emptyHint');
  if (emptyHint) emptyHint.hidden = true;
  const name = SPEAKER_NAMES[turn.speaker] || turn.speaker;
  const emoji = SPEAKER_EMOJI[turn.speaker] || '💬';

  const msg = document.createElement('div');
  msg.className = 'msg placeholder';
  msg.dataset.placeholder = '1';

  const avatar = document.createElement('div');
  avatar.className = 'avatar';
  avatar.textContent = emoji;

  const body = document.createElement('div');
  body.className = 'msg-body';

  const head = document.createElement('div');
  head.className = 'msg-head';
  const speaker = document.createElement('span');
  speaker.className = 'speaker';
  speaker.textContent = name;
  const dots = document.createElement('span');
  dots.className = 'placeholder-dots';
  dots.innerHTML =
    '<span class="placeholder-dot"></span>' +
    '<span class="placeholder-dot"></span>' +
    '<span class="placeholder-dot"></span>';
  head.appendChild(speaker);
  head.appendChild(dots);
  body.appendChild(head);

  msg.appendChild(avatar);
  msg.appendChild(body);
  chat.appendChild(msg);
  chat.scrollTop = chat.scrollHeight;
  return msg;
}

function removePlaceholder(el) {
  if (el && el.parentNode) el.parentNode.removeChild(el);
}

/* ---------- 节奏控制 ---------- */

let currentSessionId = null;
let autoPlayTimer = null;
let isBusy = false;
let paused = false;
let renderQueue = [];      // 待渲染的 turn 队列
let isRendering = false;   // 渲染循环是否运行中
let lastRenderEndTs = 0;   // 上一次渲染结束时间戳
let summaryFetched = false; // 本节总结是否已拉取（防止重复渲染 / 重复请求）

const inputEl = document.getElementById('input');
const stepBtn = document.getElementById('stepBtn');

function updateStepLabel() {
  if (stepBtn) stepBtn.textContent = inputEl?.value.trim() ? '发送' : '下一步';
}
const startBtn = document.getElementById('startBtn');
const autoPlayEl = document.getElementById('autoPlay');
const pauseBtn = document.getElementById('pauseBtn');
const endBtn = document.getElementById('endBtn');

/* 节奏渲染一条 turn：先占位气泡停留 0.8~1.2s，再显示正文，保证相邻间隔 >= 1s */
async function renderTurnWithPacing(turn) {
  const now = Date.now();
  const elapsed = now - lastRenderEndTs;
  if (elapsed < MIN_GAP_MS) {
    await sleep(MIN_GAP_MS - elapsed);
  }
  const placeholder = showPlaceholder(turn);
  const holdMs =
    PLACEHOLDER_MIN_MS + Math.random() * (PLACEHOLDER_MAX_MS - PLACEHOLDER_MIN_MS);
  await sleep(holdMs);
  if (paused) {
    removePlaceholder(placeholder);
    return false;
  }
  removePlaceholder(placeholder);
  renderTurn(turn);
  lastRenderEndTs = Date.now();
  return true;
}

/* 渲染循环：从队列取 turn，逐条节奏渲染；暂停时停止，恢复时继续 */
async function renderLoop() {
  if (isRendering) return;
  isRendering = true;
  try {
    while (renderQueue.length > 0) {
      if (paused) {
        await sleep(200);
        continue;
      }
      const item = renderQueue[0];
      // 总结任务：只有排在它前面的所有对话回合都渲染完，才会走到这里，
      // 保证总结面板严格出现在所有回合之后
      if (item && item.__summary__ === true) {
        renderSummary(item.summary);
        renderQueue.shift();
        continue;
      }
      const done = await renderTurnWithPacing(item);
      if (done) renderQueue.shift();
      if (paused) break;
    }
  } finally {
    isRendering = false;
  }
}

/* 把 turn 入队并触发渲染循环 */
function enqueueTurn(turn) {
  renderQueue.push(turn);
  renderLoop();
}

/* 把总结排到渲染队列末尾：由于 done 之后不会再产生任何 turn，
 * 排在队尾的总结一定是最后出现的元素，之后不会再有新回合。 */
function enqueueSummary(summary) {
  renderQueue.push({ __summary__: true, summary: summary });
  renderLoop();
}

/* ---------- 交互逻辑（回合制） ---------- */

/* 拉取课堂总结 JSON */
async function fetchSummary(sessionId) {
  const resp = await fetch(`/sessions/${sessionId}/summary`);
  if (!resp.ok) return null;
  return resp.json();
}

/* ---------- 课后小测 ---------- */

let quizQuestions = [];
let quizSubmitted = false;

const quizPanel = document.getElementById('quizPanel');
const quizStartBtn = document.getElementById('quizStartBtn');
const quizForm = document.getElementById('quizForm');
const quizResult = document.getElementById('quizResult');
const quizHint = document.getElementById('quizHint');

/* 重置小测区域（每次「开始上课」调用） */
function resetQuizUI() {
  quizQuestions = [];
  quizSubmitted = false;
  if (quizPanel) quizPanel.hidden = true;
  if (quizForm) {
    quizForm.hidden = true;
    quizForm.innerHTML = '';
  }
  if (quizResult) {
    quizResult.hidden = true;
    quizResult.innerHTML = '';
  }
  if (quizStartBtn) {
    quizStartBtn.hidden = false;
    quizStartBtn.disabled = false;
    quizStartBtn.textContent = '开始小测';
  }
  if (quizHint) quizHint.textContent = '提交后查看得分，错题会记进个人薄弱项。';
}

/* 把题目渲染成表单：选择题是单选，填空/代码题是输入框 */
function renderQuiz(quiz) {
  quizQuestions = quiz.questions || [];
  if (!quizForm) return;
  quizForm.innerHTML = '';
  quizQuestions.forEach(function (q, index) {
    const wrap = document.createElement('div');
    wrap.className = 'quiz-item';
    const label = document.createElement('p');
    label.className = 'quiz-question';
    label.textContent = `${index + 1}. ${q.question}`;
    wrap.appendChild(label);

    if (q.kind === 'choice' && q.options.length) {
      q.options.forEach(function (option, optIndex) {
        const row = document.createElement('label');
        row.className = 'quiz-option';
        const radio = document.createElement('input');
        radio.type = 'radio';
        radio.name = `q_${index}`;
        radio.value = String.fromCharCode(65 + optIndex);
        row.appendChild(radio);
        row.appendChild(document.createTextNode(' ' + option));
        wrap.appendChild(row);
      });
    } else {
      const field = document.createElement('textarea');
      field.className = 'input quiz-answer';
      field.name = `q_${index}`;
      field.rows = q.kind === 'code' ? 4 : 2;
      field.placeholder = q.kind === 'code' ? '写下你的代码…' : '写下你的答案…';
      wrap.appendChild(field);
    }
    quizForm.appendChild(wrap);
  });

  const submit = document.createElement('button');
  submit.type = 'submit';
  submit.className = 'btn btn-primary quiz-submit';
  submit.textContent = '提交，看判分';
  quizForm.appendChild(submit);

  quizForm.hidden = false;
  quizStartBtn.hidden = true;
  if (quizHint) quizHint.textContent = '提交后，错题会记进个人薄弱项。';
}

/* 收集作答：按题目顺序返回文本数组 */
function collectQuizAnswers() {
  return quizQuestions.map(function (_q, index) {
    const chosen = quizForm.querySelector(`input[name="q_${index}"]:checked`);
    if (chosen) return chosen.value;
    const typed = quizForm.querySelector(`[name="q_${index}"]`);
    return typed ? typed.value : '';
  });
}

/* 判分结果渲染：总分 + 每题对错 + 一句反馈；错题额外显示知识点与可点击讲义来源 */
function renderQuizResult(result) {
  if (!quizResult) return;
  const wrongPoints = result.weak_points || [];
  const head = `<p class="quiz-score">得分 ${result.score} / ${result.total}</p>`;
  const list = (result.items || [])
    .map(function (item, index) {
      const ok = item.correct ? 'quiz-ok' : 'quiz-bad';
      const mark = item.correct ? '✓' : '✗';
      const expected =
        item.correct || !item.expected || item.feedback === `参考答案：${item.expected}`
          ? ''
          : `<span class="quiz-expected">参考答案：${escapeHtml(item.expected)}</span>`;
      // 错题讲义复习：显示知识点 + 可点击来源（复用来源弹层 openSource）。
      // 字段缺失（旧结果无 point/source）或匹配不到来源时，对应入口不显示。
      let review = '';
      if (!item.correct) {
        const pointHtml = item.point
          ? `<span class="quiz-point">知识点：${escapeHtml(item.point)}</span>`
          : '';
        const srcHtml = item.source
          ? `<button type="button" class="source-chip quiz-source" data-source="${escapeHtml(
              item.source
            )}" aria-label="查看讲义：${escapeHtml(item.source)}">查看讲义</button>`
          : '';
        const practice = item.id
          ? `<button type="button" class="btn btn-ghost btn-sm quiz-practice-trigger" data-question="${escapeHtml(item.id)}">再练一道</button>`
          : '';
        review = `<div class="quiz-review">${pointHtml}${srcHtml}${practice}</div>`;
      }
      return (
        `<li class="quiz-result-item ${ok}">${mark} 第 ${index + 1} 题 ` +
        `<span class="quiz-feedback">${escapeHtml(item.feedback || '')}</span>` +
        expected +
        review +
        '</li>'
      );
    })
    .join('');
  const weak = wrongPoints.length
    ? `<p class="quiz-weak">这次错的点：${wrongPoints
        .map(escapeHtml)
        .join('、')}（已写入个人薄弱项）</p>`
    : '<p class="quiz-weak">全对，可以下课了。</p>';
  quizResult.innerHTML = head + `<ul class="quiz-result-list">${list}</ul>` + weak;
  quizResult.hidden = false;
  // 事件委托：点错题的「看讲义」徽章 → 复用 openSource 打开讲义原文弹层
  if (!quizResult.dataset.reviewBound) {
    quizResult.dataset.reviewBound = '1';
    quizResult.addEventListener('click', function (ev) {
      const chip =
        ev.target && ev.target.closest ? ev.target.closest('.quiz-source') : null;
      if (chip) {
        const src = chip.getAttribute('data-source');
        if (src) openSource(src, chip);
      }
    });
  }
  if (quizHint) quizHint.textContent = wrongPoints.length ? '错题可以查看讲义，再做一道变式题。' : '';
}

/* 出题：GET /sessions/{sid}/quiz（后端缓存，刷新不换题） */
async function loadQuiz() {
  if (!currentSessionId) return;
  if (quizStartBtn) {
    quizStartBtn.disabled = true;
    quizStartBtn.textContent = '出题中…';
  }
  try {
    const resp = await fetch(`/sessions/${currentSessionId}/quiz`);
    if (!resp.ok) throw new Error(`出题失败（${resp.status}）`);
    renderQuiz(await resp.json());
  } catch (e) {
    showToast(e.message, loadQuiz);
    if (quizStartBtn) {
      quizStartBtn.disabled = false;
      quizStartBtn.textContent = '出 3 道题练练';
    }
  }
}

/* 交卷：POST 答案 → 展示判分 → 重新拉总结（错题会并入薄弱项） */
async function submitQuiz(event) {
  if (event) event.preventDefault();
  if (!currentSessionId || quizSubmitted) return;
  const answers = collectQuizAnswers();
  if (!answers.some((a) => a.trim())) {
    showToast('先写点什么再交卷');
    return;
  }
  try {
    const resp = await fetch(`/sessions/${currentSessionId}/quiz/submit`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answers: answers }),
    });
    if (!resp.ok) throw new Error(`判分失败（${resp.status}）`);
    const result = await resp.json();
    quizSubmitted = true;
    renderQuizResult(result);
    if (quizForm) quizForm.hidden = true;
    // 后端在判分后让总结缓存失效：重新取一次，错题就会出现在薄弱项里
    summaryFetched = true;
    const summary = await fetchSummary(currentSessionId);
    if (summary) renderSummary(summary);
  } catch (e) {
    showToast(e.message, function () {
      quizSubmitted = false;
      submitQuiz(null);
    });
  }
}

if (quizStartBtn) quizStartBtn.addEventListener('click', loadQuiz);
if (quizForm) quizForm.addEventListener('submit', submitQuiz);

/* ---------- 来源原文弹层 ---------- */

const sourceModal = document.getElementById('sourceModal');
const sourceModalTitle = document.getElementById('sourceModalTitle');
const sourceModalMeta = document.getElementById('sourceModalMeta');
const sourceModalBody = document.getElementById('sourceModalBody');
const sourceModalClose = document.getElementById('sourceModalClose');

/* 点来源徽章：把这一段讲义原文调出来，回答「你凭什么这么讲」 */
let sourceTrigger = null;

async function openSource(name, trigger) {
  if (!currentSessionId || !sourceModal) return;
  const sid = currentSessionId;
  try {
    const resp = await fetch(
      `/sessions/${sid}/source?name=${encodeURIComponent(name)}`
    );
    if (!resp.ok) throw new Error(`讲义原文读取失败（${resp.status}）`);
    const data = await resp.json();
    if (currentSessionId !== sid || sourceModal.open) return;
    if (sourceModalTitle) sourceModalTitle.textContent = data.title || name;
    if (sourceModalMeta) {
      sourceModalMeta.textContent =
        `${data.source} · 难度：${data.difficulty || '未标注'}`;
    }
    if (sourceModalBody) sourceModalBody.innerHTML = renderMarkdown(data.text || '');
    sourceTrigger = trigger;
    sourceModal.showModal();
  } catch (e) {
    showToast(e.message);
  }
}

function closeSourceModal() {
  if (sourceModal?.open) sourceModal.close();
}

if (sourceModalClose) sourceModalClose.addEventListener('click', closeSourceModal);
if (sourceModal) {
  sourceModal.addEventListener('click', function (event) {
    if (event.target === sourceModal) closeSourceModal();
  });
  sourceModal.addEventListener('close', function () {
    sourceTrigger?.focus();
    sourceTrigger = null;
  });
}

/* ---------- 再讲细一点 ---------- */

/* 让主讲针对当前知识点补充一遍，不推进课堂进度 */
async function requestExplainMore(btn) {
  if (!currentSessionId) {
    showToast('请先点击「开始上课」');
    return;
  }
  if (btn) {
    btn.disabled = true;
    btn.textContent = '正在补充…';
  }
  try {
    const resp = await fetch(`/sessions/${currentSessionId}/explain`, {
      method: 'POST',
    });
    if (!resp.ok) throw new Error(`补充讲解失败（${resp.status}）`);
    enqueueTurn(await resp.json());
  } catch (e) {
    showToast(e.message, function () {
      requestExplainMore(btn);
    });
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = '再讲细一点';
    }
  }
}

/* 点击「开始上课」：创建会话，重置界面与渲染状态。
 * 传 existingSessionId 时直接用这个会话（备课流程生成好的课）。 */
async function handleStart(existingSessionId) {
  try {
    // 注意：这个函数同时被按钮 click 事件调用，此时第一个参数是 MouseEvent/PointerEvent。
    // 只有字符串才算「沿用已有会话」，否则一律新建，避免把事件对象当 session_id
    // 拼进 URL（曾导致 POST /sessions/[object PointerEvent]/step 404）。
    const reuseId =
      typeof existingSessionId === 'string' && existingSessionId.trim()
        ? existingSessionId.trim()
        : '';
    currentSessionId = reuseId || (await startSession('列表与循环'));
    setClassroomTopic(reuseId ? pendingTopic : '列表与循环');
    updatePhase('INTRODUCTION');
    if (inputEl) inputEl.value = '';
    updateStepLabel();
    const chat = document.getElementById('chat');
    if (chat) {
      chat.innerHTML =
        '<div class="empty-hint" id="emptyHint">课堂已开始，点击「下一步」推进，或在输入框发言后回车。</div>';
    }
    const summaryEmpty = document.getElementById('summaryEmpty');
    if (summaryEmpty) summaryEmpty.hidden = false;
    const summaryContent = document.getElementById('summaryContent');
    if (summaryContent) summaryContent.hidden = true;
    // 重置渲染状态
    renderQueue = [];
    paused = false;
    lastRenderEndTs = 0;
    isRendering = false;
    summaryFetched = false;
    lastSummary = null;
    if (endBtn) endBtn.disabled = false;
    setEndedUI(false);
    resetQuizUI();
    stopAutoPlay();
    return true;
  } catch (e) {
    showToast('开始上课失败：' + e.message, handleStart);
    return false;
  }
}

/* 轻量提示条：替代 alert（alert 会阻塞自动播放，演示时体验很差）。
 * 传 retry 时显示「重试」按钮，失败的操作可以直接再试一次。 */
let toastTimer = null;
function showToast(message, retry) {
  let el = document.getElementById('toastBar');
  if (!el) {
    el = document.createElement('div');
    el.id = 'toastBar';
    el.className = 'toast';
    document.body.appendChild(el);
  }
  el.innerHTML = '';
  const text = document.createElement('span');
  text.className = 'toast-text';
  text.textContent = message;
  el.appendChild(text);
  if (typeof retry === 'function') {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'toast-btn';
    btn.textContent = '重试';
    btn.addEventListener('click', () => {
      hideToast();
      retry();
    });
    el.appendChild(btn);
  }
  const close = document.createElement('button');
  close.type = 'button';
  close.className = 'toast-close';
  close.setAttribute('aria-label', '关闭提示');
  close.textContent = '×';
  close.addEventListener('click', hideToast);
  el.appendChild(close);
  el.hidden = false;
  if (toastTimer) clearTimeout(toastTimer);
  if (typeof retry !== 'function') {
    toastTimer = setTimeout(hideToast, 6000);
  }
}

function hideToast() {
  const el = document.getElementById('toastBar');
  if (el) el.hidden = true;
  if (toastTimer) {
    clearTimeout(toastTimer);
    toastTimer = null;
  }
}

/* 下课后禁用输入与推进按钮：避免观众以为课堂还在继续；
 * 点「开始上课」重新开始时恢复。 */
function setEndedUI(ended) {
  if (inputEl) {
    inputEl.disabled = ended;
    inputEl.placeholder = ended
      ? '本课已结束，点「开始上课」可重新开始'
      : '输入你的发言（留空则让总控推进）…';
  }
  if (stepBtn) stepBtn.disabled = ended;
  if (pauseBtn && ended) pauseBtn.disabled = true;
  if (autoPlayEl) autoPlayEl.disabled = ended;
  // 下课后才露出小测，课上不打扰
  if (quizPanel) quizPanel.hidden = !ended;
}

/* 点击「下一步」：推进一个回合（不带 input）；返回 done 时拉取总结并结束 */
async function handleStep() {
  if (!currentSessionId) {
    showToast('请先点击「开始上课」');
    return;
  }
  if (isBusy) return; // 防并发
  isBusy = true;
  try {
    const result = await sendMessage(currentSessionId, '');
    if (result && result.done) {
      // 明确的结束信号：先 clearInterval 停止推进，之后不再有任何回合
      stopAutoPlay();
      updatePhase('ENDED');
      if (endBtn) endBtn.disabled = true;
      setEndedUI(true);
      // 拉取总结，并排到渲染队列末尾，保证所有对话回合先依次出现
      try {
        if (!summaryFetched) {
          summaryFetched = true;
          const summary = await fetchSummary(currentSessionId);
          if (summary) enqueueSummary(summary);
        }
      } catch (e) {
        /* 总结拉取失败不阻塞课堂结束 */
      }
      return;
    }
    enqueueTurn(result);
    updatePhase(result.phase);
  } catch (e) {
    showToast('推进失败：' + e.message, handleStep);
  } finally {
    isBusy = false;
  }
}

/* 用户输入回车：先本地渲染 USER 气泡，再调 step 带 input，渲染 AI 回应 */
async function handleSend() {
  if (!currentSessionId) {
    showToast('请先点击「开始上课」');
    return;
  }
  const text = inputEl ? inputEl.value : '';
  if (!text.trim()) return;
  if (isBusy) return;
  isBusy = true;
  try {
    // 一旦用户输入，立即停止自动播放
    stopAutoPlay();
    if (autoPlayEl) autoPlayEl.checked = false;
    // 先本地渲染用户自己的气泡
    renderTurn({ speaker: 'USER', text: text, phase: currentPhase, sources: [] });
    // 调 step 带 input，后端返回 AI 回应
    const result = await sendMessage(currentSessionId, text);
    if (result && result.done) {
      // 明确的结束信号：停止推进，总结排到渲染队列末尾
      stopAutoPlay();
      if (autoPlayEl) autoPlayEl.checked = false;
      updatePhase('ENDED');
      if (endBtn) endBtn.disabled = true;
      setEndedUI(true);
      try {
        if (!summaryFetched) {
          summaryFetched = true;
          const summary = await fetchSummary(currentSessionId);
          if (summary) enqueueSummary(summary);
        }
      } catch (e) {
        /* 总结拉取失败不阻塞课堂结束 */
      }
      return;
    }
    // 渲染 AI 回应
    enqueueTurn(result);
    updatePhase(result.phase);
    if (inputEl) inputEl.value = '';
    updateStepLabel();
  } catch (e) {
    showToast('发送失败：' + e.message, handleSend);
  } finally {
    isBusy = false;
  }
}

/* 点击「提前下课」：立刻结束课程，总结只基于已经发生的回合生成（不编造没讲过的内容）。
   演示/试讲时用来跳过剩下的讲解与讨论。 */
async function handleEnd() {
  if (!currentSessionId) {
    showToast('请先点击「开始上课」');
    return;
  }
  if (isBusy) return;
  isBusy = true;
  try {
    stopAutoPlay();
    if (autoPlayEl) autoPlayEl.checked = false;
    const resp = await fetch(`/sessions/${currentSessionId}/end`, { method: 'POST' });
    if (!resp.ok) throw new Error(`下课失败: ${resp.status}`);
    if (endBtn) endBtn.disabled = true;
    updatePhase('ENDED');
    setEndedUI(true);
    if (!summaryFetched) {
      summaryFetched = true;
      const summary = await fetchSummary(currentSessionId);
      if (summary) enqueueSummary(summary);
    }
  } catch (e) {
    showToast('提前下课失败：' + e.message, handleEnd);
  } finally {
    isBusy = false;
  }
}

/* 自动播放：setInterval 每隔约 1.2s 调一次 /step 推进；用户输入时立即停止 */
function startAutoPlay() {
  stopAutoPlay();
  if (pauseBtn) {
    pauseBtn.disabled = false;
    pauseBtn.textContent = '暂停';
  }
  autoPlayTimer = setInterval(() => {
    if (!currentSessionId) {
      stopAutoPlay();
      return;
    }
    if (paused) return;
    if (isBusy) return;
    handleStep();
  }, AUTO_PLAY_INTERVAL_MS);
}

function stopAutoPlay() {
  if (autoPlayTimer) {
    clearInterval(autoPlayTimer);
    autoPlayTimer = null;
  }
  if (pauseBtn) {
    pauseBtn.disabled = true;
    pauseBtn.textContent = '暂停';
  }
}

/* 暂停/继续：暂停时停止渲染后续 turn，恢复时继续 */
function togglePause() {
  paused = !paused;
  if (pauseBtn) {
    pauseBtn.textContent = paused ? '继续' : '暂停';
  }
  if (!paused) {
    renderLoop();
  }
}

/* 绑定 DOM 事件 */
if (startBtn) startBtn.addEventListener('click', handleStart);
if (stepBtn) {
  stepBtn.addEventListener('click', function () {
    if (inputEl?.value.trim()) handleSend();
    else handleStep();
  });
}
if (inputEl) {
  inputEl.addEventListener('input', updateStepLabel);
  inputEl.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      handleSend();
    }
  });
}
if (autoPlayEl) {
  autoPlayEl.addEventListener('change', () => {
    if (autoPlayEl.checked) startAutoPlay();
    else stopAutoPlay();
  });
}
if (pauseBtn) pauseBtn.addEventListener('click', togglePause);
if (endBtn) endBtn.addEventListener('click', handleEnd);
const downloadBtn = document.getElementById('downloadBtn');
if (downloadBtn) downloadBtn.addEventListener('click', downloadSummary);

/* ---------- 备课视图：关键词 → 大纲 → 上课 ---------- */

const prepView = document.getElementById('prepView');
const prepTopicEl = document.getElementById('prepTopic');
const prepKeywordsEl = document.getElementById('prepKeywords');
const prepLevelEl = document.getElementById('prepLevel');
const prepMinutesEl = document.getElementById('prepMinutes');
const prepBtn = document.getElementById('prepBtn');
const prepStatus = document.getElementById('prepStatus');
const prepToggle = document.getElementById('prepToggle');
const outlinePanel = document.getElementById('outlinePanel');
const outlineMeta = document.getElementById('outlineMeta');
const outlineList = document.getElementById('outlineList');
const outlineBack = document.getElementById('outlineBack');
const startLessonBtn = document.getElementById('startLessonBtn');

const DIFFICULTY_PARTS = { '简单': 1, '中等': 2, '困难': 3 };
let pendingTopic = '';

/* 在「备课」和「课堂」两套界面之间切换 */
function setPrepMode(on) {
  if (prepView) prepView.hidden = !on;
  if (on && historyView) historyView.hidden = true;
  const main = document.querySelector('.main');
  const bottom = document.querySelector('.bottombar');
  if (main) main.hidden = on;
  if (bottom) bottom.hidden = on;
  if (on && prepTopicEl) prepTopicEl.focus();
}

function outlineItemFromLi(li) {
  const title = li.querySelector('.outline-title').value.trim();
  const difficulty = li.querySelector('.outline-difficulty').value;
  return { title, difficulty, points: [] };
}

function collectOutline() {
  if (!outlineList) return [];
  return Array.from(outlineList.querySelectorAll('.outline-item'))
    .map(outlineItemFromLi)
    .filter((item) => item.title);
}

function refreshOutlineMeta() {
  const items = collectOutline();
  const parts = items.reduce(
    (sum, item) => sum + (DIFFICULTY_PARTS[item.difficulty] || 2),
    0
  );
  if (outlineMeta) {
    const minutes = Math.max(1, Math.round((parts * 4 + 16) / 60));
    outlineMeta.textContent = `共 ${items.length} 个知识点 · 约 ${parts} 段讲解 · 预计 ${minutes} 分钟`;
  }
}

function renderOutline(data) {
  if (!outlineList) return;
  outlineList.innerHTML = '';
  (data.outline || []).forEach((item) => {
    const li = document.createElement('li');
    li.className = 'outline-item';

    const index = document.createElement('span');
    index.className = 'outline-index';
    index.textContent = String(outlineList.children.length + 1);

    const title = document.createElement('input');
    title.className = 'outline-title';
    title.value = item.title || '';
    title.addEventListener('input', refreshOutlineMeta);

    const difficulty = document.createElement('select');
    difficulty.className = 'outline-difficulty';
    ['简单', '中等', '困难'].forEach((level) => {
      const opt = document.createElement('option');
      opt.value = level;
      opt.textContent = level;
      difficulty.appendChild(opt);
    });
    difficulty.value = item.difficulty || '中等';
    difficulty.addEventListener('change', refreshOutlineMeta);

    const del = document.createElement('button');
    del.type = 'button';
    del.className = 'outline-del';
    del.textContent = '删除';
    del.addEventListener('click', () => {
      li.remove();
      Array.from(outlineList.children).forEach((el, i) => {
        const idx = el.querySelector('.outline-index');
        if (idx) idx.textContent = String(i + 1);
      });
      refreshOutlineMeta();
    });

    li.append(index, title, difficulty, del);
    outlineList.appendChild(li);
  });
  refreshOutlineMeta();
}

/* 第一阶段：生成大纲 */
async function generateOutline() {
  const topic = (prepTopicEl && prepTopicEl.value.trim()) || '';
  if (!topic) {
    prepStatus.textContent = '先告诉我你想学什么～';
    if (prepTopicEl) prepTopicEl.focus();
    return;
  }
  pendingTopic = topic;
  prepBtn.disabled = true;
  prepStatus.textContent = '正在规划教学大纲…（约 3~5 秒）';
  try {
    const resp = await fetch('/prepare/outline', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        topic,
        keywords: (prepKeywordsEl && prepKeywordsEl.value.trim()) || '',
        level: (prepLevelEl && prepLevelEl.value) || '零基础',
        minutes: Number((prepMinutesEl && prepMinutesEl.value) || 20),
      }),
    });
    if (!resp.ok) throw new Error(`生成大纲失败（${resp.status}）`);
    const data = await resp.json();
    renderOutline(data);
    prepStatus.textContent = '';
    const card = prepView && prepView.querySelector('.prep-card');
    if (card) card.hidden = true;
    if (outlinePanel) outlinePanel.hidden = false;
  } catch (e) {
    prepStatus.textContent = e.message + '，可以再试一次。';
  } finally {
    prepBtn.disabled = false;
  }
}

/* 第二阶段：按确认的大纲生成讲义并直接开课 */
async function startGeneratedLesson() {
  const outline = collectOutline();
  if (!outline.length) {
    prepStatus.textContent = '至少要留一个知识点。';
    return;
  }
  startLessonBtn.disabled = true;
  if (outlineMeta) outlineMeta.textContent = '正在生成讲义并备课…（约 10 秒，期间会调用 6~12 次模型）';
  try {
    const resp = await fetch('/prepare/lesson', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        topic: pendingTopic,
        outline,
        level: (prepLevelEl && prepLevelEl.value) || '零基础',
      }),
    });
    if (!resp.ok) throw new Error(`生成讲义失败（${resp.status}）`);
    const data = await resp.json();
    document.title = `多智能体互动课堂 · ${pendingTopic}`;
    setPrepMode(false);
    if (outlinePanel) outlinePanel.hidden = true;
    const card = prepView && prepView.querySelector('.prep-card');
    if (card) card.hidden = false;
    prepStatus.textContent = '';
    await handleStart(data.session_id);
    if (typeof handleStep === 'function') await handleStep();
  } catch (e) {
    if (outlineMeta) outlineMeta.textContent = '生成失败：' + e.message + '，可以再试一次。';
  } finally {
    startLessonBtn.disabled = false;
  }
}

if (prepToggle) {
  prepToggle.addEventListener('click', () => {
    const showing = prepView && !prepView.hidden;
    setPrepMode(!showing);
  });
}
if (prepBtn) prepBtn.addEventListener('click', generateOutline);
if (outlineBack) {
  outlineBack.addEventListener('click', () => {
    if (outlinePanel) outlinePanel.hidden = true;
    const card = prepView && prepView.querySelector('.prep-card');
    if (card) card.hidden = false;
    if (prepTopicEl) prepTopicEl.focus();
  });
}
if (startLessonBtn) startLessonBtn.addEventListener('click', startGeneratedLesson);
if (prepTopicEl) {
  prepTopicEl.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') generateOutline();
  });
}

/* ---------- API 函数（导出） ---------- */

/* 创建课堂会话，返回 session_id */
async function startSession(topic) {
  const resp = await fetch('/sessions', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ topic }),
  });
  if (!resp.ok) {
    throw new Error(`创建会话失败: ${resp.status}`);
  }
  const data = await resp.json();
  return data.session_id;
}

/* 推进一个回合；text 非空时带 {"input": text}，否则空 body */
async function sendMessage(sessionId, text) {
  const hasInput = text && text.trim().length > 0;
  const resp = await fetch(`/sessions/${sessionId}/step`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: hasInput ? JSON.stringify({ input: text }) : undefined,
  });
  if (!resp.ok) {
    throw new Error(`推进失败: ${resp.status}`);
  }
  return resp.json();
}

/* ---------- 课堂回放 ---------- */

/* 把已经发生的回合按原顺序重放一遍，用来复盘或给评委演示。
   数据来自 GET /sessions/{id}/turns：只重放已有内容，不请求模型、不花钱。 */
const replayBtn = document.getElementById('replayBtn');
const replayStatus = document.getElementById('replayStatus');
let replayTimer = null;

function clearReplay() {
  if (replayTimer) {
    clearTimeout(replayTimer);
    replayTimer = null;
  }
  if (replayBtn) {
    replayBtn.disabled = false;
    replayBtn.textContent = '回放';
  }
  document.body.classList.remove('replaying');
}

/* 回放期间不让「下一步 / 输入」干扰，回放结束再放开 */
function setReplayUI(on) {
  [stepBtn, startBtn, endBtn].forEach(function (btn) {
    if (!btn) return;
    if (on) {
      btn.dataset.replayDisabled = btn.disabled ? '1' : '0';
      btn.disabled = true;
    } else if (btn.dataset.replayDisabled === '0') {
      btn.disabled = false;
    }
  });
  if (inputEl) inputEl.disabled = on;
}

async function startReplay() {
  if (!currentSessionId) {
    showToast('请先点击「开始上课」');
    return;
  }
  if (replayTimer) return;
  try {
    const resp = await fetch(`/sessions/${currentSessionId}/turns`);
    if (!resp.ok) throw new Error(`读取课堂记录失败（${resp.status}）`);
    const data = await resp.json();
    const turns = Array.isArray(data.turns) ? data.turns : [];
    if (turns.length === 0) {
      showToast('这节课还没有内容可以回放');
      return;
    }
    stopAutoPlay();
    const chat = document.getElementById('chat');
    if (chat) chat.innerHTML = '';
    const emptyHint = document.getElementById('emptyHint');
    if (emptyHint) emptyHint.hidden = true;
    setReplayUI(true);
    if (replayBtn) {
      replayBtn.disabled = true;
      replayBtn.textContent = '回放中…';
    }
    document.body.classList.add('replaying');
    let index = 0;
    const tick = () => {
      if (index >= turns.length) {
        if (replayStatus) {
          replayStatus.textContent = `回放结束（共 ${turns.length} 条）`;
        }
        setReplayUI(false);
        clearReplay();
        return;
      }
      renderTurn(turns[index]);
      index += 1;
      if (replayStatus) replayStatus.textContent = `回放 ${index}/${turns.length}`;
      const chatNow = document.getElementById('chat');
      if (chatNow) chatNow.scrollTop = chatNow.scrollHeight;
      replayTimer = setTimeout(tick, 650);
    };
    tick();
  } catch (e) {
    showToast(e.message, startReplay);
    clearReplay();
  }
}

if (replayBtn) replayBtn.addEventListener('click', startReplay);

/* ---------- 课程历史：上过的课留在这里，随时翻回来复习 ---------- */

const historyBtn = document.getElementById('historyBtn');
const historyView = document.getElementById('historyView');
const historyList = document.getElementById('historyList');
const historyStatus = document.getElementById('historyStatus');

/* 相对时间：今天 / 昨天 / 具体日期，列表里比 ISO 时间戳好读 */
function relativeTime(iso) {
  if (!iso) return '';
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return '';
  const diff = Date.now() - t;
  const day = 24 * 3600 * 1000;
  if (diff < 60 * 1000) return '刚刚';
  if (diff < 3600 * 1000) return `${Math.floor(diff / 60000)} 分钟前`;
  if (diff < day && new Date(t).getDate() === new Date().getDate()) return '今天';
  if (diff < 2 * day && new Date(t).getDate() === new Date(Date.now() - day).getDate()) return '昨天';
  const d = new Date(t);
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日`;
}

/* 备课视图 → 历史列表，两者互斥；课堂区在两者打开时都隐藏 */
function setHistoryMode(on) {
  if (historyView) historyView.hidden = !on;
  if (on) setPrepMode(false);
  const main = document.querySelector('.main');
  const bottom = document.querySelector('.bottombar');
  if (main) main.hidden = on;
  if (bottom) bottom.hidden = on;
}

function renderHistory(items) {
  if (!historyList) return;
  historyList.innerHTML = '';
  if (!items.length) {
    if (historyStatus) historyStatus.textContent = '还没有上过课，先点「换个话题」开一节吧。';
    return;
  }
  if (historyStatus) historyStatus.textContent = `共 ${items.length} 节课`;
  items.forEach((item) => {
    const li = document.createElement('li');
    li.className = 'history-item';

    const main = document.createElement('div');
    main.className = 'history-item-main';
    const title = document.createElement('p');
    title.className = 'history-item-title';
    title.textContent = item.topic || '未命名课程';
    const meta = document.createElement('p');
    meta.className = 'history-item-meta';
    const state = item.ended ? '已下课' : '进行中';
    const kind = item.generated ? 'AI 备课' : '内置讲义';
    meta.textContent = `${state} · ${kind} · ${item.turn_count} 条发言 · ${relativeTime(item.updated_at)}`;
    main.appendChild(title);
    main.appendChild(meta);

    const actions = document.createElement('div');
    actions.className = 'history-item-actions';
    const openBtn = document.createElement('button');
    openBtn.type = 'button';
    openBtn.className = 'btn btn-ghost btn-sm';
    openBtn.textContent = item.ended ? '回顾' : '接着上';
    openBtn.addEventListener('click', () => openHistoryCourse(item.id));
    const delBtn = document.createElement('button');
    delBtn.type = 'button';
    delBtn.className = 'btn btn-ghost btn-sm history-del';
    delBtn.textContent = '删除';
    delBtn.addEventListener('click', () => deleteHistoryCourse(item.id, item.topic));
    actions.appendChild(openBtn);
    actions.appendChild(delBtn);

    li.appendChild(main);
    li.appendChild(actions);
    historyList.appendChild(li);
  });
}

async function loadHistory() {
  if (historyStatus) historyStatus.textContent = '加载中…';
  try {
    const resp = await fetch('/history');
    if (!resp.ok) throw new Error(`读取课程列表失败（${resp.status}）`);
    const data = await resp.json();
    renderHistory(Array.isArray(data.items) ? data.items : []);
  } catch (e) {
    if (historyStatus) historyStatus.textContent = '加载失败：' + e.message;
  }
}

/* 打开一节历史课：把回合一次性铺回聊天区，总结也一并还原 */
async function openHistoryCourse(sid) {
  try {
    const resp = await fetch(`/history/${encodeURIComponent(sid)}`);
    if (!resp.ok) throw new Error(`读取课程失败（${resp.status}）`);
    const data = await resp.json();

    stopAutoPlay();
    clearReplay();
    resetQuizUI();
    currentSessionId = sid;
    if (inputEl) inputEl.value = '';
    updateStepLabel();
    summaryFetched = false;
    lastSummary = null;
    document.getElementById('summaryContent').hidden = true;
    document.getElementById('summaryEmpty').hidden = false;
    const chat = document.getElementById('chat');
    if (chat) chat.innerHTML = '';
    const emptyHint = document.getElementById('emptyHint');
    if (emptyHint) emptyHint.hidden = true;
    (data.turns || []).forEach((turn) => renderTurn(turn));

    document.title = `多智能体互动课堂 · ${data.topic || ''}`;
    setClassroomTopic(data.topic || '未命名课程');
    updatePhase(data.phase || 'ENDED');
    setHistoryMode(false);
    if (data.summary) {
      renderSummary(data.summary);
      summaryFetched = true;
    }
    const ended = data.phase === 'ENDED';
    setEndedUI(ended);
    if (ended && data.quiz_result) {
      quizSubmitted = true;
      if (quizStartBtn) quizStartBtn.hidden = true;
      renderQuizResult(data.quiz_result);
      if (quizHint) quizHint.textContent = '';
    }
    const chatNow = document.getElementById('chat');
    if (chatNow) chatNow.scrollTop = chatNow.scrollHeight;
  } catch (e) {
    showToast(e.message, () => openHistoryCourse(sid));
  }
}

async function deleteHistoryCourse(sid, topic) {
  if (!window.confirm(`删除「${topic || '这节课'}」的记录？删了就找不回来了。`)) return;
  try {
    const resp = await fetch(`/history/${encodeURIComponent(sid)}`, { method: 'DELETE' });
    if (!resp.ok) throw new Error(`删除失败（${resp.status}）`);
    if (currentSessionId === sid) {
      currentSessionId = null;
      renderWelcome();
      updatePhase('未开始');
    }
    loadHistory();
  } catch (e) {
    showToast(e.message);
  }
}

if (historyBtn) {
  historyBtn.addEventListener('click', async () => {
    const showing = historyView && !historyView.hidden;
    if (showing) {
      setHistoryMode(false);
      const main = document.querySelector('.main');
      const bottom = document.querySelector('.bottombar');
      if (main) main.hidden = false;
      if (bottom) bottom.hidden = false;
      return;
    }
    setHistoryMode(true);
    await loadHistory();
  });
}

/* 导出供 HTML 内联脚本使用（浏览器环境） */
if (typeof module === 'undefined') {
  renderWelcome();
  document.getElementById('chat')?.addEventListener('click', async (event) => {
    const action = event.target.closest('[data-welcome]');
    if (!action) return;
    if (action.dataset.welcome === 'prepare') {
      setPrepMode(true);
    } else {
      action.disabled = true;
      if (await handleStart()) await handleStep();
      action.disabled = false;
    }
  });
  window.startSession = startSession;
  window.sendMessage = sendMessage;
  window.renderTurn = renderTurn;
  window.renderSummary = renderSummary;
  window.loadHistory = loadHistory;
}
