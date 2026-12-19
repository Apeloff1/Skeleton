'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { compileFunction } = require('node:vm');
const ts = require('typescript');
const source = readFileSync(join(__dirname, '../src/features/deliveryHistory.ts'), 'utf8');
const js = ts.transpileModule(source, { compilerOptions: {
  module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true,
} }).outputText;
const time = '2026-08-10T12:05:03.032700Z';
const cursor = 'eyJzIjoiaWQifQ.1234567890abcdef';
const record = {
  object: 'delivery', id: 'dlv_' + 'a'.repeat(24), attempts: 2, status: 'failed', updated_at: time,
  next_attempt_at: time, last_error: 'network:PRIVATE', payload: 'PRIVATE', webhook_id: 'PRIVATE',
};
function fixture(data, status = 200) {
  const calls = [];
  const session = { epoch: 3, token: 'logged-in', pending: Promise.resolve() };
  const auth = {
    getAuthEpoch: () => session.epoch, initializeStoredToken: async () => {}, getAuthToken: () => session.token,
  };
  const api = { async get(path, opts) {
    calls.push({ path, opts });
    await session.pending;
    return { ok: status === 200, status, data };
  } };
  const output = {};
  compileFunction(js, ['exports', 'require'])(output, id => {
    if (id === '../auth/gameforgeAuth') return auth;
    if (id === '../utils/apiClient') return api;
    throw Error(id);
  });
  const controller = new AbortController();
  return { calls, session, controller, read: (filter = 'all', next = null) =>
    output.loadDeliveryHistory(filter, next, 3, controller.signal) };
}
test('history is manual, read-only and filters out sensitive response content', async () => {
  const f = fixture({ items: [record], next_cursor: cursor, has_more: true });
  assert.equal(f.calls.length, 0);
  const data = await f.read('retry');
  assert.equal(data.next, cursor);
  assert.equal(data.rows[0].reason, 'Connection failed');
  assert.equal(data.rows[0].due, Date.parse(time));
  assert.doesNotMatch(JSON.stringify(data), /PRIVATE/);
  assert.equal(f.calls[0].path, '/api/v1/core/deliveries?limit=8&status=failed');
  assert.equal(f.calls[0].opts.retries, 0);
  assert.equal(f.calls[0].opts.rejectRedirects, true);
  assert.equal(f.calls[0].opts.signal, f.controller.signal);
});
test('dead letters and delivery history use bounded independent cursor queries', async () => {
  const f = fixture({ items: [{ ...record, status: 'dead', next_attempt_at: null }], next_cursor: null, has_more: false });
  assert.equal((await f.read('dead', cursor)).kind, 'page');
  assert.equal(f.calls[0].path, '/api/v1/core/dlq?limit=8&cursor=' + cursor);
  assert.equal((await f.read()).kind, 'page');
  assert.equal(f.calls[1].path, '/api/v1/core/deliveries?limit=8');
  assert.equal((await f.read('all', cursor + '&admin=true')).kind, 'invalid');
  assert.equal((await f.read('foreign')).kind, 'invalid');
  assert.equal(f.calls.length, 2);
});
test('no data escapes after logout, cancellation, or a missing token', async () => {
  const f = fixture({ items: [], next_cursor: null, has_more: false });
  f.session.token = '';
  assert.equal((await f.read()).kind, 'login');
  assert.equal(f.calls.length, 0);
  f.session.token = 'account';
  let release;
  f.session.pending = new Promise(resolve => { release = resolve; });
  const pending = f.read();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.calls.length, 1);
  f.session.epoch++;
  release();
  assert.equal((await pending).kind, 'cancelled');
  const g = fixture(null);
  g.controller.abort();
  assert.equal((await g.read()).kind, 'cancelled');
  assert.equal(g.calls.length, 0);
});
test('typed failures distinguish missing session, restricted access and unavailable custody', async () => {
  for (const [status, kind] of [[401, 'login'], [403, 'forbidden'], [503, 'setup'], [500, 'unavailable']]) {
    assert.deepEqual(await fixture({ detail: 'PRIVATE' }, status).read(), { kind });
  }
});
test('invalid pages never appear as a successful empty history', async () => {
  const page = { items: [record], has_more: false, next_cursor: null };
  for (const raw of [null, {}, { ...page, items: [record, record] }, { ...page, has_more: true },
    { ...page, items: [{ ...record, next_attempt_at: null }] }, { ...page, items: [{ ...record, status: 'unknown' }] }]) {
    assert.equal((await fixture(raw).read()).kind, 'invalid');
  }
  assert.equal((await fixture(page).read('dead')).kind, 'invalid');
  assert.equal((await fixture({ ...page, next_cursor: cursor, has_more: true }).read('all', cursor)).kind, 'invalid');
});
