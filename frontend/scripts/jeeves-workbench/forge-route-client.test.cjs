/** Source-only transport fixtures, not native or model qualification. */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const filename = path.resolve(__dirname, '../../src/product/gameFrontierAuthoringClient.ts');
const request = [{ scenario_id: 'Walk', layer: 'ground', start: [0, 0], goal: [1, 0], require_alternate: false }];
const fixture = { schema: 'skeleton.forge.route_playthrough_assurance.v1', project_id: 'owned-project',
  project_sha256: 'a'.repeat(64), source_version: 7, scenario_count: 1, passed_count: 1, failed_count: 0,
  scenarios: [{ ...request[0], source_layer_sha256: 'b'.repeat(64),
    primary: { reachable: true, steps: 1, path_sha256: 'c'.repeat(64), path_sample: [[0, 0], [1, 0]], sample_truncated: false },
    alternate: null, passed: true, failure: null }], receipt_sha256: 'd'.repeat(64),
  verified_against_authoritative_source: true, reference_source_replay: true,
  native_engine_executed: false, release_certified: false };
const code = ts.transpileModule(fs.readFileSync(filename, 'utf8'), { fileName: filename,
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS } }).outputText;
function client(change = () => {}, onPost = () => {}) {
  const response = structuredClone(fixture); change(response); const calls = [];
  const api = { post: async (route, body, options) => { calls.push({ route, body, options }); onPost(); return { ok: true, data: response }; } };
  const module = { exports: {} };
  class ProtocolError extends Error { constructor(message, fields) { super(message); Object.assign(this, fields); } }
  new Function('module', 'exports', 'require', code)(module, module.exports, name => {
    if (name === '../utils/apiClient') return { default: api };
    if (name === '../auth/gameforgeAuth') return { authHeaders: () => ({ Authorization: 'Bearer declared-fixture' }) };
    if (name === './chatErrors') return { ChatClientError: ProtocolError, chatApiError: (_response, message) => new Error(message) };
    if (name === './gameLearningClient') return {};
    if (name === '../features/Jeeves/forgeParameters/forgeQueuedSave') return {};
    throw new Error('Unexpected client dependency: ' + name);
  });
  return { api: module.exports, calls };
}
test('route audit preserves the authenticated pure endpoint, exact request and no retry', async () => {
  const h = client(); const result = await h.api.auditForgeRoutes('owned-project', request);
  assert.equal(result.native_engine_executed, false);
  assert.equal(h.calls[0].route, '/api/game-frontier-authoring/projects/owned-project/routes/audit');
  assert.deepEqual(h.calls[0].body, { scenarios: request });
  assert.equal(h.calls[0].options.headers.Authorization, 'Bearer declared-fixture');
  assert.equal(h.calls[0].options.retries, 0);
});
test('route audit validates malformed and oversized requests before transport', async () => {
  for (const cases of [null, [], [null], Array(101).fill(request[0]), [request[0], request[0]],
    [{ ...request[0], start: [256, 0] }], [{ ...request[0], require_alternate: 'yes' }]]) {
    const h = client(); await assert.rejects(h.api.auditForgeRoutes('owned-project', cases), /bounded source-route/);
    assert.equal(h.calls.length, 0);
  }
});
test('route audit binds source identity, scenario, counts and reachable witness semantics', async () => {
  for (const change of [r => { r.project_id = 'foreign'; }, r => { r.source_version = 0; },
    r => { r.passed_count = -1; r.failed_count = 2; }, r => { r.passed_count = 0; r.failed_count = 1; },
    r => { r.native_engine_executed = true; }, r => { r.reference_source_replay = false; },
    r => { r.scenarios[0] = null; }, r => { r.scenarios[0].start = null; },
    r => { r.scenarios[0].scenario_id = 'Different'; }, r => { r.scenarios[0].goal = [2, 0]; },
    r => { r.scenarios[0].primary.steps = 0; }, r => { r.scenarios[0].primary.path_sample = []; },
    r => { r.scenarios[0].primary.path_sha256 = null; }, r => { r.scenarios[0].passed = false; }]) {
    const h = client(change); await assert.rejects(h.api.auditForgeRoutes('owned-project', request), /inconsistent or unverified/);
  }
});
test('an unreachable route is an honestly failed source inspection', async () => {
  const h = client(r => { r.passed_count = 0; r.failed_count = 1; Object.assign(r.scenarios[0], {
    passed: false, failure: 'no_source_tile_path', primary: { reachable: false, steps: null,
      path_sha256: null, path_sample: [], sample_truncated: false } }); });
  assert.equal((await h.api.auditForgeRoutes('owned-project', request)).failed_count, 1);
});
test('caller mutation during transport cannot replace the original scenario binding', async () => {
  const editable = structuredClone(request); const h = client(() => {}, () => { editable[0].goal[0] = 8; });
  const result = await h.api.auditForgeRoutes('owned-project', editable);
  assert.deepEqual(result.scenarios[0].goal, [1, 0]);
  assert.deepEqual(h.calls[0].body.scenarios[0].goal, [1, 0]);
});
