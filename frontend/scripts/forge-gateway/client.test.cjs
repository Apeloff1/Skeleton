'use strict';
// The gateway client only talks to /api/forge-gateway and never sends an engine seal.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { compileFunction } = require('node:vm');
const ts = require('typescript');

const ROOT = path.resolve(__dirname, '..', '..');
function load(relative, imports) {
  const output = ts.transpileModule(fs.readFileSync(path.join(ROOT, relative), 'utf8'), {
    fileName: relative, reportDiagnostics: true,
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
  });
  assert.equal(output.diagnostics.length, 0);
  const module = { exports: {} };
  compileFunction(output.outputText, ['require', 'module', 'exports'])((id) => {
    assert.ok(Object.hasOwn(imports, id), `${relative}: unexpected dependency ${id}`);
    return imports[id];
  }, module, module.exports);
  return module.exports;
}

const calls = [];
const fakeApi = {
  post: async (url, body, opts) => { calls.push({ method: 'POST', url, body, opts }); return { ok: true, status: 202, data: { execution_id: 'job_1', status: 'queued', status_ref: '/api/forge-gateway/game/build/job_1' }, error: null, rid: 'r' }; },
  get: async (url, opts) => { calls.push({ method: 'GET', url, opts }); return { ok: true, status: 200, data: { execution_id: 'job_1', status: 'running' }, error: null, rid: 'r' }; },
};
const client = load('src/forgeGateway/client.ts', { '../utils/apiClient': { __esModule: true, default: fakeApi } });

test('startGameBuild posts a trimmed brief with an idempotency key and no seal', async () => {
  const res = await client.startGameBuild({ brief: '  A small platformer  ', playtest: 'require', idempotencyKey: 'ng-test-0001' });
  assert.equal(res.data.execution_id, 'job_1');
  const call = calls.at(-1);
  assert.equal(call.url, '/api/forge-gateway/game/build');
  assert.deepEqual(call.body, { brief: 'A small platformer', playtest: 'require' });
  assert.equal(call.opts.idempotencyKey, 'ng-test-0001');
  assert.equal(call.opts.serverDedupeVerified, true, 'engine dedupes keyed builds, so a retried POST is safe');
  assert.equal(call.opts.headers, undefined, 'no custom headers, so no seal can leak');
});

test('getGameBuild encodes ids and refuses malformed ids without a request', async () => {
  const before = calls.length;
  for (const bad of ['../admin', '', 'a/b', 'x'.repeat(200)]) {
    const res = await client.getGameBuild(bad);
    assert.equal(res.ok, false);
    assert.equal(res.status, 404);
  }
  assert.equal(calls.length, before);
  await client.getGameBuild('job_1');
  assert.equal(calls.at(-1).url, '/api/forge-gateway/game/build/job_1');
});

test('no engine seal header name appears anywhere in the client source', () => {
  const src = fs.readFileSync(path.join(ROOT, 'src/forgeGateway/client.ts'), 'utf8');
  assert.doesNotMatch(src.replace(/^\s*\*.*$/gm, '').replace(/\/\/.*$/gm, ''), /x-gf-seal/i);
});

test('source-enabled game builds are submitted once, then resumed with GET only', async () => {
  const before = calls.length;
  await client.startGameBuild({ brief: 'Jump on the bridge', playtest: 'auto', includeFiles: true, idempotencyKey: 'ng-source-01' });
  await client.getGameBuild('job_1');
  await client.getGameBuild('job_1');
  const requests = calls.slice(before);
  assert.deepEqual(requests.map(row => row.method), ['POST', 'GET', 'GET']);
  assert.equal(requests[0].body.include_files, true);
  assert.ok(requests.every(row => row.opts.rejectRedirects));
});

test('recent receipts isolate tenants and users, bound storage, reject account rotation, and retain no sensitive fields', async () => {
  const saved = new Map();
  const storage = {
    getItem: async key => saved.get(key) ?? null,
    setItem: async (key, value) => { saved.set(key, value); },
  };
  let epoch = 1;
  let identity = { tenantId: 'tenant-1', principalId: 'editor@example.invalid' };
  const { gatewayHistory } = load('src/forgeGateway/history.ts', {
    '@react-native-async-storage/async-storage': storage,
    '../utils/OrderedCommitQueue': load('src/utils/OrderedCommitQueue.ts', {}),
    '../auth/gameforgeAuth': { getAuthEpoch: () => epoch, resolveStorageTenantIdentity: async () => identity },
    'expo-crypto': {
      CryptoDigestAlgorithm: { SHA256: 'sha256' },
      digestStringAsync: async (alg, txt) => require('node:crypto').createHash(alg).update(txt).digest('hex'),
    },
  });
  await Promise.all(Array.from({ length: 30 }, (_, i) => gatewayHistory(epoch, 'exec-' + i)));
  const rows = await gatewayHistory(epoch, 'exec-25');
  assert.equal(rows.length, 24);
  assert.equal(rows[0].id, 'exec-29');
  assert.equal(rows.at(-1).id, 'exec-6');
  assert.ok(rows.every(row => Object.keys(row).sort().join(',') === 'at,id'));
  assert.doesNotMatch(JSON.stringify([...saved]), /tenant-1|editor@|brief|files|token|authorization/i);
  await assert.rejects(gatewayHistory(epoch, '../invalid'), /Invalid/);
  const retired = gatewayHistory(epoch, 'retired');
  epoch++;
  await assert.rejects(retired, /account changed/);
  identity = { ...identity, tenantId: 'tenant-2' };
  assert.deepEqual(await gatewayHistory(epoch), []);
  identity = { tenantId: 'tenant-1', principalId: 'different@example.invalid' };
  assert.deepEqual(await gatewayHistory(epoch), []);
  identity = { ...identity, principalId: 'anonymous' };
  await assert.rejects(gatewayHistory(epoch), /Sign in/);
  identity = { ...identity, principalId: 'editor@example.invalid' };
  const owner = [...saved.keys()][0];
  saved.set(owner, '[{"id":"exec-15","at":1,"brief":"do not read"}]');
  await assert.rejects(gatewayHistory(epoch, 'new'), /Invalid/);
  assert.match(saved.get(owner), /do not read/);
});

test('Godot ZIP delivery rechecks source integrity, cancellation and exact manifest before any browser output', async () => {
  const hash = text => require('node:crypto').createHash('sha256').update(text).digest('hex');
  const { shareGodotSourceArchive } = load('src/skeletonForge/shareSourceArchive.ts', {
    './sourceArchive': load('src/skeletonForge/sourceArchive.ts', {}),
    'expo-crypto': { CryptoDigestAlgorithm: { SHA256: 'sha256' }, digestStringAsync: async (_, text) => hash(text) },
    // Deliberately omit native and web APIs. A failed verification must stop before either import.
  });
  const files = { 'project.godot': 'original' };
  const inventory = { 'project.godot': hash('original') };
  const digest = hash(JSON.stringify(inventory));
  const payload = {
    succeeded: true, files,
    source_manifest: { schema: 'skeleton.forge.source_manifest.v1', sha256: digest, files: inventory, file_count: 1 },
    source_export: { status: 'ready', manifest_sha256: digest, file_count: 1, bytes: 8 },
  };
  await assert.rejects(shareGodotSourceArchive({ ...payload, files: { 'project.godot': 'tampered' } }), /file checksum mismatch/);
  await assert.rejects(shareGodotSourceArchive(payload, () => false), /account changed/);
  const bad = 'a'.repeat(64);
  await assert.rejects(shareGodotSourceArchive({
    ...payload, source_manifest: { ...payload.source_manifest, sha256: bad },
    source_export: { ...payload.source_export, manifest_sha256: bad },
  }), /manifest checksum mismatch/);
});
