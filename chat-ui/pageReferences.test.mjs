import test from 'node:test';
import assert from 'node:assert/strict';
import {annotationWarning, emptyDraft, updateReferences, readAnnotations, userMessageView, withReferences} from './pageReferences.mjs';
import {locateMarkers} from '../next-app/app/previewMarkers.mjs';

const pick = (state, selector, path = '/') => updateReferences(state, {
  type:'toggle', target:{tag:'button', text:'查看详情', path, selector}
});
const three = ['#tea', '#cup', '#tray'].reduce((state, id) => pick(state,id), emptyDraft);

test('remove one reference by identity and preserve numbers, even for identical labels', () => {
  const edited = updateReferences(three, {type:'remove', item:three.items[1]});
  assert.deepEqual(edited.items.map(x => [x.selector,x.number]), [['#tea',1],['#tray',3]]);
  const prompt = '把 #1 和 #3 左对齐\n第二行保持不变。';
  const message=withReferences({content:prompt},edited.items);
  assert.equal(message.content,prompt);
  assert.deepEqual(readAnnotations(message.content,message.metadata), {items:edited.items,instruction:prompt});
  assert.ok(!JSON.stringify(message).includes('#cup'));
});

test('repeat pick toggles only that path and selector, removing all sends plain text', () => {
  const other = pick(pick(emptyDraft, '#tea'), '#tea', '/other');
  assert.equal(other.items.length, 2);
  assert.equal(pick(other, '#tea').items[0].path, '/other');
  assert.deepEqual(withReferences({content:'原文'}, pick(pick(emptyDraft, '#tea'), '#tea').items), {content:'原文'});
});

test('delayed acceptance preserves a new pick, even if the same element was selected again', () => {
  const changed = pick(pick(three,'#cup'),'#cup');
  const next = updateReferences(changed, {type:'accepted', sent:three.items});
  assert.deepEqual(next.items.map(x=>x.number), [4]);
  assert.equal(updateReferences(next, {type:'accepted', sent:next.items}),emptyDraft);
  assert.equal(updateReferences(three, {type:'reset'}),emptyDraft);
});

test('a filtered card is still valid and its marker follows the remounted node', () => {
  const title = product => '#tea-'+product+' > div > h3 > button';
  const filtered = pick(pick(emptyDraft, title(3)), title(1));
  const old = {}, other = {}, replacement = {};
  const nodes = new Map([[title(3),old],[title(1),other]]);
  const root = {
    querySelectorAll:selector => nodes.has(selector) ? [nodes.get(selector)] : [],
    getElementById:() => null,
    querySelector:selector => selector === '[data-filtered-ids~="tea-3"]',
  };
  const locate = () => locateMarkers(filtered.items, '/', root, () => true);
  assert.equal(locate().targets.get(old), 1);
  nodes.delete(title(3));
  assert.deepEqual(locate(), {targets:new Map([[other,2]]), invalid:[]});
  nodes.set(title(3), replacement);
  assert.deepEqual(locate().targets, new Map([[replacement,1],[other,2]]));
  assert.equal(locate().targets.has(old), false);
  assert.deepEqual(pick(filtered,title(3)).items, [filtered.items[1]]);
});

test('a reload preserves numbering and requires stale references to be removed or revalidated', () => {
  const {items} = updateReferences(three, {type:'remove', item:three.items[1]});
  assert.ok(annotationWarning(items, null));
  const root = {querySelectorAll:selector => [{selector}]};
  const loaded = locateMarkers(items, '/', root, () => true);
  assert.equal(annotationWarning(items, loaded.invalid), '');
  assert.deepEqual(withReferences({content:'对齐 #1 和 #3'},items).metadata.pageReferences.map(x => x.number), [1,3]);
  const changed = locateMarkers(items, '/', root, item => item.number !== 3);
  const invalid = items.filter(item => changed.invalid.includes(item.number));
  assert.match(annotationWarning(items, invalid), /#3/);
  assert.equal(annotationWarning([items[0]], invalid), '');
  assert.deepEqual(locateMarkers(items, '/other', root, () => true).invalid, [1,3]);
});

test('a deleted cart row cannot transfer its marker to another product or size', () => {
  const ids = ['cart-1-50','cart-1-100','cart-2-50'];
  const items = ids.map((id,i) => ({number:i+1, selector:'#'+id+' > button', path:'/', text:'移除'}));
  const buttons = new Map(items.map(item => [item.selector, {text:'移除'}]));
  const root = {
    querySelectorAll:key => buttons.has(key) ? [buttons.get(key)] : [],
    getElementById:() => null, querySelector:() => null,
  };
  const locate = () => locateMarkers(items,'/',root,(item,node) => item.text===node.text);
  assert.deepEqual([...locate().targets.values()], [1,2,3]);
  buttons.delete(items[0].selector);
  assert.deepEqual([...locate().targets.values()], [2,3]);
  assert.deepEqual(locate().invalid, [1]);
});

test('an old preview invalidates only the original pick, even if a later draft reuses #1', () => {
  const first = pick(emptyDraft, '#tea');
  const invalid = first.items;
  const removed = updateReferences(first, {type:'remove', item:first.items[0]});
  const reset = updateReferences(removed, {type:'accepted', sent:[]});
  const next = pick(reset, '#tea');
  assert.equal(next.items[0].number, 1);
  assert.equal(annotationWarning(next.items, invalid), '');
  assert.match(annotationWarning(first.items, [], next.items), /已更改/);
});

test('copying an instruction never copies the collapsed document or page context', () => {
  const file = {type:'text',text:'[附件文件：需求.md]\n正文'};
  for (const prefix of ['', '【页面上下文】'+JSON.stringify(three.items)+'\n我的问题或修改：']) {
    const original = {content:[{type:'text', text:prefix+'修改主标题'},file]};
    const view = userMessageView(original);
    assert.equal(view.displayMessage.content,'修改主标题');
    assert.deepEqual(view.files,[{name:'需求.md',text:'正文'}]);
    assert.equal(original.content[1],file);
  }
});

test('legacy single reference is readable and malformed context remains literal text', () => {
  const legacy = '【页面上下文】{"tag":"h1","text":"春茶","path":"/","selector":"h1"}\n我的问题或修改：改标题';
  const parsed = readAnnotations(legacy);
  assert.equal(parsed.items[0].number, 1);
  assert.equal(parsed.instruction, '改标题');
  for(const text of ['普通消息','【页面上下文】[null]\n我的问题或修改：原文','【页面上下文】{\n我的问题或修改：原文']){
    assert.deepEqual(readAnnotations(text), {items:[],instruction:text});
  }
});
