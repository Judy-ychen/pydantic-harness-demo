// One ordered list per draft. Numbers survive deletion so instructions such
// as "make #1 match #3" still refer to the same elements after removing #2.
export const emptyDraft = {items: [], next: 1};

export function annotationWarning(items, invalid, current = items) {
  if (!items.length) return '';
  if (items.some(item => !current.includes(item))) return '批注已更改，请核对草稿后重新发送。';
  if (invalid === null) return '批注尚未确认，请等待预览连接，或移除批注后发送。';
  const missing = items.filter(item => invalid.includes(item));
  return missing.length
    ? '无法确认批注 ' + missing.map(item => '#'+item.number).join('、') + ' 的位置，请移除或重新点选后发送。'
    : '';
}

export function updateReferences(state, action) {
  const {items, next} = state;
  switch (action.type) {
    case 'toggle': {
      const {target} = action;
      const existing = items.find(x => x.path === target.path && x.selector === target.selector);
      if (existing) return {...state, items: items.filter(x => x !== existing)};
      return {items: [...items, {...target, number: next}], next: next + 1};
    }
    case 'remove':
      return {...state, items: items.filter(x => x !== action.item)};
    case 'accepted': {
      // A slow acknowledgment must not erase anything picked after send.
      const remaining = items.filter(x => !action.sent.includes(x));
      return remaining.length ? {...state, items: remaining} : emptyDraft;
    }
    case 'reset':
      return emptyDraft;
    default:
      return state;
  }
}

const prefix = '【页面上下文】';
const divider = '\n我的问题或修改：';

export function withReferences(message, items) {
  return items.length ? {...message,metadata:{...message.metadata,pageReferences:items}} : message;
}

// Show file text in its own disclosure. CopilotKit copies all text parts of
// the display message, so only the instruction belongs there.
export function userMessageView(message) {
  const text = [], files = [], media = [];
  if (typeof message.content === 'string') text.push(message.content);
  else for (const part of message.content || []) {
    if (part.type !== 'text') { media.push(part); continue; }
    const file = part.text.match(/^\[附件文件：([^\n]+)\]\n([\s\S]*)$/);
    if (file) files.push({name:file[1], text:file[2]});
    else text.push(part.text);
  }
  const {items, instruction} = readAnnotations(text.join('\n'), message.metadata);
  if (!files.length && !items.length) return null;
  const content = media.length ? [{type:'text',text:instruction}, ...media] : instruction;
  return {items, instruction, files, displayMessage:{...message, content}};
}

export function readAnnotations(text, metadata) {
  // Optimistic UI shows the structured selection. Replayed messages retain
  // the exact context that the server rendered for the model.
  if (Array.isArray(metadata?.pageReferences)) return {items:metadata.pageReferences,instruction:text};
  const end = text.indexOf(divider);
  if (text.startsWith(prefix) && end > 0) {
    try {
      const value = JSON.parse(text.slice(prefix.length, end));
      // Historical single picks used a plain object without a number.
      const items = Array.isArray(value) ? value : [value];
      if (items.length && items.every(item => item &&
          ['tag', 'text', 'selector', 'path'].every(k => typeof item[k] === 'string'))) {
        return {
          items: items.map((item,i) => ({...item, number:
            Number.isSafeInteger(item.number) && item.number > 0 ? item.number : i+1})),
          instruction: text.slice(end + divider.length),
        };
      }
    } catch { /* Leave unrelated messages that share the prefix intact. */ }
  }
  return {items: [], instruction: text};
}
