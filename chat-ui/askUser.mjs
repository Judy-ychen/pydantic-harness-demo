// One form spans every deferred tool call. Headers are unique only within a call.
export function pendingQuestions(task) {
  if (task?.active && !task.active.done) return [];
  return Object.entries(task?.pending || {}).flatMap(([callId, args]) =>
    args.questions.map(q => ({
      ...q, callId, header:q.header.trim(),
      options:q.options.map(o => ({...o, label:o.label.trim()})),
    })));
}

export function selected(choices, q) {
  const labels = choices[q.callId]?.[q.header];
  return Array.isArray(labels) ? labels : [];
}

export function inactiveQuestionLabel(active, result, messages, callId) {
  if (result) return '已回答或已取消。';
  // A saved, unanswered call stays interrupted when a later task starts.
  const generating = active?.status === 'running' && !active.done;
  if (generating && !messages.some(m => m.metadata?.createdAt != null &&
      m.toolCalls?.some(call => call.id === callId))) return '正在准备选项…';
  return '追问已中断，无需回答。';
}

export function pick(choices, q, label) {
  const current = selected(choices, q);
  const labels = !q.multi_select ? [label] :
    current.includes(label) ? current.filter(x => x !== label) : [...current, label];
  return {...choices, [q.callId]:{...choices[q.callId], [q.header]:labels}};
}

// Only the submission's answers cross the wire. The displayed summary is never
// parsed, so a label may itself contain any punctuation used by the summary.
export function choiceAnswer(questions, choices) {
  if (!questions.length || questions.some(q => !selected(choices,q).length)) return null;
  const multiCard = questions.some(q => q.callId !== questions[0].callId);
  const text = questions.map(q => {
    const prefix = questions.length === 1 ? '' : multiCard ? q.question + ' ' : q.header + '：';
    return prefix + selected(choices,q).join('、');
  }).join('\n');
  return {text, askUser:choices};
}

export function composerProps(questions) {
  if (!questions.length) return {};
  if (questions.length > 1) return null;
  const {callId,header} = questions[0];
  return {askUser:{[callId]:{[header]:null}}};
}

export function currentTurn(body) {
  const {askUser, expectedPendingRunId} = body.forwardedProps || {};
  const forwardedProps = askUser ? {askUser} : {};
  // Explicit null binds an ordinary message to a view with no pending question.
  if (expectedPendingRunId !== undefined) forwardedProps.expectedPendingRunId = expectedPendingRunId;
  return {...body, messages:body.messages.slice(-1), tools:[], context:[], state:{}, forwardedProps};
}
