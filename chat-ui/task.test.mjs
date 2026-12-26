import test from 'node:test';
import assert from 'node:assert/strict';
import {confirmTarget, loadChat, standalonePoll, steeringSender, stopRequest, transcriptSync} from './task.mjs';

const running = id => ({active:{id, status:'running', done:false}});
const idle = {active:null};

test('a supplement cannot change runs or turn into a fresh prompt during refresh', async () => {
  const shown = running('A');
  assert.equal((await confirmTarget(shown, async () => running('A'))).runId, 'A');
  await assert.rejects(confirmTarget(shown, async () => idle), /消息尚未发送/);
  await assert.rejects(confirmTarget(idle, async () => running('B')), /消息尚未发送/);
  await assert.rejects(confirmTarget(shown, async () => {
    shown.active.id = 'B';
    return shown;
  }), /消息尚未发送/);
});

test('stop targets the displayed run or the owner of the restored question', () => {
  const restored = {active:null, pending:{q:{}}, pending_run_id:'A'};
  assert.deepEqual(stopRequest(restored), {runId:'A'});
  assert.deepEqual(stopRequest({...restored, ...running('B')}), {runId:'B'});
  assert.deepEqual(stopRequest({...restored, pending_run_id:null}), {});
  assert.equal(stopRequest({...restored, workspace:{busy:true}}), null);
  assert.equal(stopRequest(idle), null);
});

test('initialization can retry after either history or status fails', async () => {
  const fail = async () => { throw Error('offline'); };
  const ok = async () => {};
  assert.equal(await loadChat(fail, ok), 'failed');
  assert.equal(await loadChat(ok, fail), 'failed');
  assert.equal(await loadChat(ok, ok), 'ready');
});

test('out-of-order transcripts cannot overwrite a newer history or a live response', async () => {
  const reads = [], displayed = [];
  const client = {setMessages:items => displayed.push(items)};
  const sync = transcriptSync(client, () => new Promise(resolve => reads.push(resolve)));
  const first = sync(), second = sync();
  reads[1](['A','B']);
  assert.equal(await second, true);
  reads[0](['A']);
  assert.equal(await first, false);
  const third = sync();
  client.isRunning = true;
  reads[2](['A','B','C']);
  assert.equal(await third, false);
  assert.deepEqual(displayed, [['A','B']]);
});

test('standalone chat retries a missed completion and fetches each new question once', async () => {
  const state = {last_completed:null};
  let reads = 0;
  const poll = standalonePoll(async () => state, async () => ++reads > 1);
  await poll();
  assert.equal(reads,0);
  state.last_completed = {id:'A',status:'waiting'};
  for (let i=0;i<6;i++) await poll();
  assert.equal(reads,2);
  state.last_completed = {id:'B',status:'waiting'};
  await poll();
  assert.equal(reads,3);
});

test('uncertain supplements reuse their ID exactly until acknowledged', async () => {
  const ids = [];
  const post = steeringSender(async message => {
    ids.push(message.id);
    if (ids.length === 1) throw TypeError('lost response');
    if (ids.length === 2) throw Object.assign(Error(),{status:503});
  });
  const draft = id => ({id,content:'调整字号',metadata:{pageReferences:[{number:1}]}});
  await assert.rejects(post('A',draft('first')), /原样重试/);
  await assert.rejects(post('A',draft('second')), /原样重试/);
  assert.equal((await post('A',draft('third'))).id,'first');
  await post('A',draft('fresh'));
  assert.deepEqual(ids,['first','first','first','fresh']);
});

test('a retry cannot jump runs and editing the selection creates a new submission', async () => {
  const ids = [];
  const post = steeringSender(async message => { ids.push(message.id); throw TypeError('offline'); });
  const draft = {id:'first',content:'改颜色'};
  await assert.rejects(post('A',draft));
  await assert.rejects(post('A',{...draft,id:'edited',metadata:{pageReferences:[{number:2}]}}));
  await assert.rejects(post('A',draft));
  await assert.rejects(post(null,draft),/原任务已变化/);
  assert.deepEqual(ids,['first','edited','first']);
});
