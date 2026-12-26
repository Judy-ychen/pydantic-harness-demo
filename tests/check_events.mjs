// Standalone Node check. EventSource and fetch are in-memory fakes.
import assert from 'node:assert/strict';
import {watchWorkbench} from '../workbench/assets/state.mjs';

const listeners = {};
let socket, reconcile, resolveRead, current;
globalThis.window = {addEventListener: (name, fn) => { listeners[name] = fn; }};
globalThis.EventSource = window.EventSource = class {
  static OPEN = 1;
  static CLOSED = 2;
  constructor(url) {
    assert.equal(url, '/spike/events');
    this.readyState = 1;
    socket = this;
  }
  push(packet) { this.onmessage({data: JSON.stringify(packet)}); }
  close() { this.readyState = 2; }
};
globalThis.setInterval = (fn, ms) => {
  assert.ok(ms >= 30000);
  reconcile = fn;
};
globalThis.fetch = url => {
  assert.equal(url, '/spike/workbench-state');
  return new Promise(resolve => { resolveRead = data => resolve({ok:true, json:async () => data}); });
};
watchWorkbench(state => { current = state; }, () => assert.fail('Unexpected failure'));
const snapshot = {runs:[{id:'first', done:true}], files:['page.jsx'], active:null, pending:{}};
socket.push(snapshot);
socket.push({active:{id:'second', done:false}, pending:{}});
assert.deepEqual(current.runs.map(r => r.id), ['first', 'second']);
assert.deepEqual(current.files, snapshot.files);

const oldRequest = reconcile();
socket.push({active:{id:'second', done:true}, pending:{q:{questions:[]}}, files:['other.jsx']});
resolveRead(snapshot);
await oldRequest;
assert.deepEqual(current.runs, [...snapshot.runs, {id:'second', done:true}]);
assert.deepEqual(current.files, ['other.jsx']);
assert.ok(current.pending.q);

listeners.pagehide();
assert.equal(socket.readyState, 2);
listeners.pageshow({persisted:true});
socket.push(snapshot);
assert.deepEqual(current.runs, snapshot.runs);
assert.deepEqual(current.pending, {});
listeners.pagehide();
console.log('PASS: run upsert, slow fallback, file changes and authoritative reconnect');
