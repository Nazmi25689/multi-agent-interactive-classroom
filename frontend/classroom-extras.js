const conceptMap = document.getElementById('conceptMap');
const conceptMapBtn = document.getElementById('conceptMapBtn');
const conceptStatus = document.getElementById('conceptStatus');
const conceptContent = document.getElementById('conceptContent');
const conceptNodes = document.getElementById('conceptNodes');

async function getClassroomVariant(path, body) {
  const options = body === undefined ? {} : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body)
  };
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '操作失败，请重试。');
  return result;
}

async function showConceptMap() {
  const sid = currentSessionId;
  if (!sid || conceptMap.open) return;
  conceptContent.hidden = true;
  conceptStatus.textContent = '正在读取本课讲义…';
  conceptMap.showModal();
  try {
    const map = await getClassroomVariant(`/sessions/${encodeURIComponent(sid)}/concept-map`);
    if (!conceptMap.open || currentSessionId !== sid) return;
    document.getElementById('conceptTopic').textContent = map.topic;
    conceptNodes.replaceChildren();
    for (const node of map.nodes) {
      const item = document.createElement('li');
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'btn';
      button.textContent = node.title;
      button.addEventListener('click', () => openSource(node.source, button));
      item.append(button);
      conceptNodes.append(item);
    }
    conceptContent.hidden = false;
    conceptStatus.textContent = map.nodes.length
      ? '选择一个知识点，查看对应讲义。'
      : '这节课还没有可显示的知识点。';
  } catch (error) {
    if (conceptMap.open && currentSessionId === sid) conceptStatus.textContent = error.message;
  }
}

conceptMapBtn.addEventListener('click', showConceptMap);
conceptMap.addEventListener('click', event => {
  if (event.target === conceptMap) conceptMap.close();
});

function renderPracticeCard(card, practice, base) {
  const fieldset = document.createElement('fieldset');
  const legend = document.createElement('legend');
  legend.textContent = practice.question;
  fieldset.append(legend);
  practice.options.forEach((option, index) => {
    const label = document.createElement('label');
    label.className = 'quiz-option';
    const radio = document.createElement('input');
    radio.type = 'radio';
    radio.name = 'answer';
    radio.value = String.fromCharCode(65 + index);
    radio.required = true;
    label.append(radio, document.createTextNode(option));
    fieldset.append(label);
  });
  const submit = document.createElement('button');
  submit.type = 'submit';
  submit.className = 'btn btn-primary btn-sm';
  submit.textContent = '提交再练';
  const feedback = document.createElement('p');
  feedback.className = 'practice-feedback';
  feedback.role = 'status';
  card.replaceChildren(fieldset, submit, feedback);
  card.addEventListener('submit', async event => {
    event.preventDefault();
    const answer = new FormData(card).get('answer');
    if (!answer || submit.disabled) return;
    submit.disabled = true;
    fieldset.disabled = true;
    feedback.textContent = '正在判分…';
    try {
      const result = await getClassroomVariant(`${base}/submit`, {
        practice_id: practice.practice_id,
        answer
      });
      feedback.textContent = result.feedback || (result.correct ? '答对了。' : '这次还差一点。');
    } catch (error) {
      feedback.textContent = error.message;
      submit.disabled = false;
      fieldset.disabled = false;
    }
  });
  legend.tabIndex = -1;
  legend.focus();
}

quizResult.addEventListener('click', async event => {
  const trigger = event.target.closest('.quiz-practice-trigger');
  const sid = currentSessionId;
  if (!trigger || trigger.disabled || !sid) return;
  const item = trigger.closest('.quiz-result-item');
  const existing = item.querySelector('.practice-card');
  if (existing) existing.remove();
  const base = `/sessions/${encodeURIComponent(sid)}/quiz/practice`;
  const card = document.createElement('form');
  card.className = 'practice-card';
  const status = document.createElement('p');
  status.role = 'status';
  status.textContent = '正在用当前讲义生成一道变式题…';
  card.append(status);
  item.append(card);
  trigger.disabled = true;
  try {
    const practice = await getClassroomVariant(base, { qid: trigger.dataset.question });
    if (!card.isConnected || currentSessionId !== sid) return;
    renderPracticeCard(card, practice, base);
  } catch (error) {
    if (card.isConnected) status.textContent = error.message;
  } finally {
    trigger.disabled = false;
  }
});
