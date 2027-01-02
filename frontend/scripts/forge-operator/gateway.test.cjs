/* global __dirname */
'use strict';
// Run the real operator, gateway and session transport, isolating only the
// device credential store, diagnostics and network.
const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const { compileFunction } = require('node:vm');
const ts = require('typescript');
const { Buffer } = require('node:buffer');
const { createHash } = require('node:crypto');

function load(relative, imports = {}) {
  const source = fs.readFileSync(path.resolve(__dirname, '../../src', relative), 'utf8');
  const out = ts.transpileModule(source, {
    fileName: relative, reportDiagnostics: true,
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
  });
  assert.deepEqual(out.diagnostics, []);
  const target = {};
  compileFunction(out.outputText, ['require', 'exports'])(id => {
    assert.ok(Object.hasOwn(imports, id), relative + ': unexpected import ' + id);
    return imports[id];
  }, target);
  return target;
}

const request = { vision: 'Reach the flag', answers: { genre: 'platformer' }, archetype: 'auto',
  target: 'json', playtest: 'off', repair_mode: 'suggest' };
const schema = 'skeleton.forge_gateway.v1';
const report = { succeeded: true, gateway: { schema, request_id: 'test-run' }, intake: { vision: 'Ice' } };
const policy = load('utils/requestRecoveryPolicy.ts');
const model = load('forgeGateway/model.ts');
const errors = load('forgeOperator/errors.ts');

function fixture(t, handler, engine = 'https://engine.test') {
  const calls = [], observers = new Set();
  const base = { API_BASE: 'https://app.test', SKELETON_API_BASE: engine };
  let epoch = 0;
  const api = load('utils/apiClient.ts', {
    './apiBase': base, './requestRecoveryPolicy': policy, './breadcrumbs': { trail: { add() {} } },
    './bootTracer': { traceStep: async () => {} }, '../foundation/queryCache': { appQueryCache: { clear() {} } },
    '../auth/gameforgeAuth': {
      getAuthToken: () => 'test-account', getAuthEpoch: () => epoch, initializeStoredToken: async () => {},
      subscribeAuthChanges: fn => observers.add(fn),
    },
  });
  const gateway = load('forgeGateway/client.ts', { '../utils/apiClient': api });
  const client = load('forgeOperator/client.ts', {
    '../utils/apiClient': api, '../utils/apiBase': base, '../forgeGateway/client': gateway,
    '../forgeGateway/model': model, './errors': errors,
    'expo-crypto': {
      CryptoDigestAlgorithm: { SHA256: 'sha256' },
      digestStringAsync: async (algo, value) => createHash(algo).update(value).digest('hex'),
    },
  });
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push({ url, ...init });
    return handler ? handler() : Response.json(report);
  });
  return { client, base, calls, changeAccount() { epoch++; observers.forEach(fn => fn()); } };
}

test('no explicit seal sends both operations only to the signed-in gateway', async t => {
  const { client, calls } = fixture(t);
  const options = { headers: { 'x-GF-SeAL': 'forged', 'x-Gf-Actor-Weight': '7', authorization: 'wrong-user',
    'X-Skeleton-Tenant': 'other', 'X-Request-ID': 'test-id', 'Idempotency-key': 'explicit-key' } };
  assert.equal((await client.engineRun(request, null, options)).ok, true);
  assert.equal((await client.engineIntake(request, { seal: '  ', actorWeight: 7 }, options)).ok, true);
  assert.equal(calls.length, 2);
  for (const [index, call] of calls.entries()) {
    assert.equal(call.url, 'https://app.test/api/forge-gateway/gameforge/' + (index ? 'intake' : 'run'));
    assert.equal(call.method, 'POST');
    assert.equal(call.redirect, 'error');
    assert.deepEqual(call.headers, { Authorization: 'Bearer test-account', 'Content-Type': 'application/json',
      'Idempotency-Key': 'explicit-key', 'X-Request-Id': 'test-id' });
    assert.deepEqual(JSON.parse(call.body), index ? client.buildIntakeBody(request) : client.buildRunBody(request));
  }
});

test('explicit sealed requests retain the actor and never forward a product JWT, even on shared origins', async t => {
  const { client, calls, base } = fixture(t, () => Response.json({ succeeded: true, intake: report.intake }));
  const seal = { seal: '  operator-fixture  ', actorWeight: 3 };
  const opts = { headers: { Authorization: 'wrong', 'X-GF-Seal': 'bogus', 'x-skeleton-tenant': 'other' } };
  assert.equal((await client.engineRun(request, seal, opts)).ok, true);
  base.SKELETON_API_BASE = base.API_BASE;
  assert.equal((await client.engineIntake(request, seal, opts)).ok, true);
  assert.deepEqual(calls.map(c => c.url), ['https://engine.test/api/v1/gameforge/run', 'https://app.test/api/v1/gameforge/intake']);
  for (const call of calls) {
    assert.equal(call.redirect, 'error');
    assert.equal(call.headers['x-gf-seal'], 'operator-fixture');
    assert.equal(call.headers['x-gf-actor-weight'], '3');
    assert.equal(call.headers.Authorization, undefined);
    assert.equal(call.headers['x-skeleton-tenant'], undefined);
    assert.match(call.headers['Idempotency-Key'], /^[A-Za-z0-9._:-]{8,128}$/);
  }
  assert.notEqual(calls[0].headers['Idempotency-Key'], calls[1].headers['Idempotency-Key']);
});

test('invalid engine configuration cannot turn a sealed build into an app API request', async t => {
  const { client, calls, base } = fixture(t);
  for (const invalid of ['', '/relative', 'file:///a', 'https://user@engine.test', 'https://engine.test?redirect', 'https://engine.test/api']) {
    base.SKELETON_API_BASE = invalid;
    assert.equal((await client.engineRun(request, { seal: 'operator-fixture' })).error, 'engine_unconfigured');
  }
  assert.equal(calls.length, 0);
  assert.equal((await client.engineRun(request)).ok, true);
});

test('no replay or authority change after a refusal, timeout or ambiguous response', async t => {
  let status;
  const { client, calls } = fixture(t, () => {
    if (!status) throw new Error('socket closed after dispatch');
    return Response.json({ detail: 'private diagnostics' }, { status });
  });
  const cases = [[401, 'sign_in'], [403, 'editor_required'], [429, 'rate_limited'], [503, 'gateway_unavailable'],
    [504, 'outcome_unknown'], [0, 'outcome_unknown']];
  for (const [code, kind] of cases) {
    status = code;
    const result = await client.engineRun(request, null, { retries: 3 });
    const err = client.operatorErrorFromApi(result, { gateway: true });
    assert.equal(err.kind, kind);
    assert.doesNotMatch(err.hint + err.message, /seal|private diagnostics/i);
  }
  assert.equal(calls.length, cases.length);
  assert.ok(calls.every(call => call.url === 'https://app.test/api/forge-gateway/gameforge/run'));
  status = 401;
  const refused = await client.engineIntake(request, { seal: 'operator-fixture' }, { retries: 3 });
  assert.equal(refused.status, 401);
  assert.equal(calls.length, cases.length + 1);
  assert.equal(calls.at(-1).url, 'https://engine.test/api/v1/gameforge/intake');
  const denied = errors.toOperatorError({ status: 403, data: { detail: { error: 'charter_denied' } } }, { gateway: true });
  assert.equal(denied.kind, 'charter_denied');
});

test('a web shell or unconfirmed response is never a successful report, explicit failed reports are retained', async t => {
  let body;
  const { client } = fixture(t, () => Response.json(body));
  for (body of ['<html>app shell</html>', {}, { succeeded: true }, { ...report, intake: undefined }]) {
    const result = await client.engineIntake(request);
    assert.equal(result.ok, false);
    assert.equal(result.error, 'invalid_forge_report');
    assert.equal(result.data, null);
  }
  body = { ...report, succeeded: false };
  const result = await client.engineRun(request);
  assert.equal(result.ok, true);
  assert.equal(result.data.succeeded, false);
});

test('cancelled requests never dispatch and account changes fence late reports', async t => {
  let release, entered;
  const started = new Promise(resolve => { entered = resolve; });
  const { client, changeAccount, calls } = fixture(t, () => {
    entered();
    return new Promise(resolve => { release = resolve; });
  });
  const stop = new AbortController();
  stop.abort();
  assert.equal((await client.engineRun(request, null, { signal: stop.signal })).error, 'aborted');
  assert.equal(calls.length, 0);
  const response = client.engineIntake(request);
  await started;
  changeAccount();
  release(Response.json(report));
  const result = await response;
  assert.equal(result.error, 'aborted');
  assert.equal(result.data, null);
  assert.equal(calls.length, 1);
});

test('one dispatch owns the run slot until settlement and cancelled reports cannot replace a newer run', async t => {
  const pending = [];
  const { client, calls } = fixture(t, () => new Promise(resolve => pending.push(resolve)));
  let state;
  const hooks = load('forgeOperator/hooks.ts', {
    react: {
      useState(initial) {
        state = initial;
        return [state, value => { state = typeof value === 'function' ? value(state) : value; }];
      },
      useCallback: fn => fn, useEffect: () => {}, useRef: current => ({ current }),
    },
    './client': client, './errors': errors, './commands': {}, './cockpitSummary': {},
  });
  const run = hooks.useOperatorRun();
  const input = { ...request, target: 'godot' };
  const first = run.startEngine(input);
  const duplicate = run.startIntake(request);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.length, 1);
  await duplicate;
  run.cancel();
  const second = run.startIntake(input);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.length, 2);
  pending[0](Response.json({ ...report, succeeded: false }));
  await first;
  assert.equal(state.phase, 'running');
  pending[1](Response.json(report));
  await second;
  assert.equal(state.source, 'intake');
  assert.equal(state.phase, 'done');
  assert.equal(state.enginePayload.succeeded, true);
  assert.equal(state.sealAttached, false);
  const third = run.startEngine({ ...input, seal: { seal: 'operator-fixture' } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.length, 3);
  pending[2](Response.json(report));
  await third;
  assert.equal(state.sealAttached, true);
  assert.doesNotMatch(JSON.stringify(state), /operator-fixture/);
});

test('JSON and YAML are available only as one bounded verified data file for this target', async t => {
  let result;
  const { client, calls } = fixture(t, () => Response.json(result));
  for (const target of ['json', 'yaml']) {
    const path = 'blueprint.' + target;
    const text = target === 'json' ? '{"name":"星"}' : 'name: 星\n';
    const data = {
      ...report, files: { [path]: text }, file_names: [path],
      structured_export: { target, path, bytes: Buffer.byteLength(text), sha256: createHash('sha256').update(text).digest('hex') },
      run: { succeeded: true, stages: [{ name: 'seal', status: 'SUCCEEDED' }] },
      ledger: { valid: true }, forge: { verification: { accepted: true } },
    };
    result = data;
    const input = { ...request, target, include_files: true };
    for (const method of ['engineRun', 'engineIntake']) {
      assert.equal((await client[method](input)).data.files[path], text);
      assert.equal(JSON.parse(calls.at(-1).body).include_files, true);
    }
    for (const corrupt of [
      row => { row.files[path] += ' '; },
      row => { row.files['other.json'] = '{}'; },
      row => { row.structured_export.sha256 = 'f'.repeat(64); },
      row => { row.structured_export.bytes++; },
      row => { row.structured_export.path = '../' + path; },
      row => { row.structured_export.target = 'godot'; },
      row => { row.forge.verification.accepted = false; },
      row => { row.ledger.valid = false; },
      row => { row.run.stages = []; },
      row => { row.run.stages = 'untrusted'; },
    ]) {
      result = structuredClone(data);
      corrupt(result);
      const failed = await client.engineRun(input);
      assert.equal(failed.error, 'invalid_blueprint');
      assert.equal(failed.data, null);
    }
  }
});
