'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const { compileFunction } = require('node:vm');
const ts = require('typescript');
const { load, render, h, text } = require('./harness.cjs');
const model = load('src/skeletonForge/sourceDraft.ts');
const q = load('src/skeletonForge/questionnaire.ts');
const { SourceSettingsEditor, default: Designer } = load('src/skeletonForge/components/SourceDraftPanel.tsx');

const project = { project_id: 'project-one', version: 5, tree_digest: 'b'.repeat(64), name: 'Custom game', console_id: 'forge:godot' };
const base = {
  vision: 'Compete against time across the old gardens', target: 'godot', answers: { pace: 'cabinet' },
  archetype: 'auto', era: 'soulslike', generation: 'console', operator_axes: { agency: 0.75, tempo: 0.3 },
  playable_content: true, playable_archetype: 'racing', playable_main_scene: true, playtest: 'require', include_files: true,
};
const draft = (vision = base.vision) => ({
  version: 5, updatedAt: 1760000000000, settings: model.sourceSettings(model.editSourceRequest({ ...base, vision })),
});
const sha = s => createHash('sha256').update(s).digest('hex');

function store() {
  const rows = new Map();
  const state = { epoch: 3, principalId: 'author@example.com', tenantId: 'team-A', token: 'active-test-account-credential' };
  const platform = {
    getItem: async key => rows.get(key) ?? null,
    setItem: async (key, value) => { rows.set(key, value); },
    removeItem: async key => { rows.delete(key); },
  };
  const deps = {
    '@react-native-async-storage/async-storage': platform,
    'expo-crypto': { CryptoDigestAlgorithm: { SHA256: 'sha256' }, digestStringAsync: async (_alg, value) => sha(value) },
    '../utils/OrderedCommitQueue': load('src/utils/OrderedCommitQueue.ts'),
    '../auth/gameforgeAuth': {
      getAuthEpoch: () => state.epoch, getAuthToken: () => state.token,
      resolveStorageTenantIdentity: async () => ({ principalId: state.principalId, tenantId: state.tenantId }),
    },
    './sourceDraft': model,
  };
  const code = fs.readFileSync(require.resolve('../../src/skeletonForge/sourceDraftStorage.ts'), 'utf8');
  const compiled = ts.transpileModule(code, { compilerOptions: {
    target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, esModuleInterop: true,
  } });
  const exports = {};
  compileFunction(compiled.outputText, ['require', 'exports'])(name => {
    assert.ok(Object.hasOwn(deps, name), 'Unexpected import ' + name);
    return deps[name];
  }, exports);
  const act = (change, owner = project, current = () => true) => exports.sourceDraftOperation(owner, state.epoch, current, change);
  return { rows, platform, state, act };
}

test('editing a copy retains all eight playable scenes, inputs and pinned world choices without carrying execution', () => {
  for (const scene of q.PLAYABLE_SLICES) {
    const request = { ...base, playable_archetype: scene.id };
    const editor = model.editSourceRequest(request);
    const run = q.buildRunRequest(model.sourceEditorState(model.sourceSettings(editor)));
    const { playtest, include_files, ...design } = request;
    assert.deepEqual(run, design);
    assert.equal(request.playtest, 'require');
  }
  assert.equal(q.PLAYABLE_SLICES.length, 8);
});

test('quest and playable startup remain mutually exclusive through save, reopen and subsequent editing', () => {
  const editor = model.editSourceRequest(base);
  const quest = q.questionnaireReducer(editor, { type: 'setQuestEnabled', value: true });
  assert.equal(quest.playable.launch, false);
  for (let n = 1; n <= 8; n++) {
    const edited = q.questionnaireReducer(quest, { type: 'setQuestLength', value: n });
    const raw = model.encodeSourceDraft(sha('author'), { ...draft(), settings: model.sourceSettings(edited) });
    const restored = model.decodeSourceDraft(sha('author'), raw);
    const run = q.buildRunRequest(model.sourceEditorState(restored.settings));
    assert.equal(run.quest_length, n);
    assert.equal(run.playable_main_scene, false);
    assert.equal(run.playable_archetype, 'racing');
    assert.ok(!/playtest|include_files|idempotency|approval|request_id|download_path/.test(raw));
  }
});

test('non-representable requests stay with the exact-brief action, and malformed draft settings are refused', () => {
  for (const item of [{ target: 'yaml' }, { blend: ['a', 'b'] }, { project_root: '/app' }, { overwrite: true },
    { quest_content: true }, { playable_content: false }, { playable_archetype: 'invented' }, { quest_length: 9 },
    { operator_axes: { tempo: NaN } }, { answers: { pace: 'a'.repeat(81) } }]) {
    assert.throws(() => model.editSourceRequest({ ...base, ...item }));
  }
  for (const vision of ['Bearer unit-test-account', 'api_key=redacted', 'password: no', 'https://name:pass@host/']) {
    assert.throws(() => draft(vision));
  }
});

test('the editor displays eight playable choices, quest steps, scene-specific tuning and native scope', () => {
  const editor = model.editSourceRequest(base);
  const html = render(h(SourceSettingsEditor, { editor, dispatch() {}, disabled: false }));
  for (const scene of q.PLAYABLE_SLICES) assert.ok(html.includes('forge-draft-scene-' + scene.id));
  assert.match(text(html), /Checkpoints|checkpoints/);
  assert.match(text(html), /Progression depth: laps/);
  const quest = q.questionnaireReducer(editor, { type: 'setQuestEnabled', value: true });
  const qHtml = render(h(SourceSettingsEditor, { editor: quest, dispatch() {}, disabled: false }));
  for (let i = 1; i <= 8; i++) assert.ok(qHtml.includes('forge-draft-quest-' + i));
  const panel = render(h(Designer, { epoch: 3, project, request: base, busy: '', blocked: false, onSubmit() { assert.fail(); } }));
  assert.match(text(panel), /Edit a copy/);
  assert.match(text(panel), /Run the game and native tests separately/);
  assert.match(panel, /aria-checked="false"/);
  assert.match(panel, /aria-disabled="true"/);
});

test('source review expires on every scope or content change, including the same project ID with a different tree', () => {
  const signature = model.sourceReviewKey(project, 3, base);
  assert.ok(model.matchesSourceReview(project, { ...project }));
  for (const patch of [{ project_id: 'other' }, { version: 6 }, { tree_digest: 'd'.repeat(64) }]) {
    assert.ok(!model.matchesSourceReview(project, { ...project, ...patch }));
    assert.notEqual(model.sourceReviewKey({ ...project, ...patch }, 3, base), signature);
  }
  for (const patch of [{ operator_axes: { tempo: 0.4 } }, { quest_length: 8 }, { playable_main_scene: false },
    { vision: 'Edited' }, { generation: null }, { answers: { pace: 'frantic' } }]) {
    assert.notEqual(model.sourceReviewKey(project, 3, { ...base, ...patch }), signature);
  }
  assert.notEqual(model.sourceReviewKey(project, 4, base), signature);
});

test('reopening, editing and removing a local draft bind to the verified project, version and tree', async () => {
  const f = store();
  assert.equal((await f.act()).status, 'empty');
  const first = await f.act({ revision: null, draft: draft() });
  assert.equal(first.status, 'ready');
  assert.equal((await f.act()).draft.settings.vision, base.vision);
  const [key] = f.rows.keys();
  assert.match(key, /^forge-source:draft:v1:[a-f0-9]{64}$/);
  assert.doesNotMatch(key + f.rows.get(key), /author@example|team-A|active-test-account-credential|project-one/);
  for (const patch of [{ project_id: 'project-two' }, { version: 6 }, { tree_digest: 'c'.repeat(64) }]) {
    assert.equal((await f.act(undefined, { ...project, ...patch })).status, 'empty');
  }
  await assert.rejects(f.act({ revision: null, draft: draft() }, { ...project, version: 6 }), /version/);
  const next = await f.act({ revision: first.revision, draft: draft('Edited project') });
  assert.equal(next.draft.settings.vision, 'Edited project');
  assert.notEqual(next.revision, first.revision);
  assert.equal((await f.act({ revision: next.revision, draft: null })).status, 'empty');
  assert.equal(f.rows.size, 0);
});

test('only the verified tenant and user can reopen the draft, including after their token rotates', async () => {
  const f = store();
  const saved = await f.act({ revision: null, draft: draft() });
  f.state.principalId = 'other@example.com';
  assert.equal((await f.act()).status, 'empty');
  f.state.principalId = 'author@example.com'; f.state.tenantId = 'team-B';
  assert.equal((await f.act()).status, 'empty');
  f.state.tenantId = 'team-A'; f.state.token = 'replacement-token'; f.state.epoch++;
  assert.deepEqual(await f.act(), saved);
  await assert.rejects(f.act({ revision: saved.revision, draft: draft('Reject ' + f.state.token) }), /credentials/);
  f.state.principalId = 'anonymous'; await assert.rejects(f.act(), /Sign in/);
  f.state.principalId = 'author@example.com'; f.state.token = ''; await assert.rejects(f.act(), /Sign in/);
  await assert.rejects(f.act(undefined, project, () => false), /changed/);
});

test('a damaged or transplanted record cannot be replayed or overwritten until explicitly removed', async () => {
  const f = store();
  await f.act({ revision: null, draft: draft() });
  const [key, raw] = [...f.rows][0];
  const body = raw.slice(65);
  const tampered = JSON.stringify({ ...JSON.parse(body), reviewed: true });
  for (const poison of [raw + ' ', sha(tampered) + ':' + tampered, 'invalid', sha(body + ' ') + ':' + body + ' ']) {
    f.rows.set(key, poison);
    const damaged = await f.act();
    assert.equal(damaged.status, 'damaged');
    await assert.rejects(f.act({ revision: damaged.revision, draft: draft() }), /damaged/);
    assert.equal(f.rows.get(key), poison);
    await f.act({ revision: damaged.revision, draft: null });
    assert.equal(f.rows.size, 0);
  }
  f.state.principalId = 'other@example.com';
  await f.act({ revision: null, draft: draft() });
  const [other] = f.rows.keys();
  f.rows.set(other, raw);
  assert.equal((await f.act()).status, 'damaged');
});

test('competing editors cannot silently overwrite a newer draft or delete it by a stale revision', async () => {
  const f = store();
  const previous = await f.act({ revision: null, draft: draft() });
  const results = await Promise.allSettled(['first', 'second'].map(vision => f.act({ revision: previous.revision, draft: draft(vision) })));
  assert.deepEqual(results.map(item => item.status), ['fulfilled', 'rejected']);
  await assert.rejects(f.act({ revision: previous.revision, draft: null }), /changed/);
  assert.equal((await f.act()).draft.settings.vision, 'first');
});

test('account changes during a device write restore the old content and stale views never publish it', async () => {
  const f = store();
  const previous = await f.act({ revision: null, draft: draft() });
  const write = f.platform.setItem;
  f.platform.setItem = async (k, v) => {
    await write(k, v);
    f.state.epoch++;
    f.platform.setItem = write;
  };
  await assert.rejects(f.act({ revision: previous.revision, draft: draft('Discard this') }), /changed/);
  assert.deepEqual(await f.act(), previous);
  f.platform.setItem = async () => {};
  await assert.rejects(f.act({ revision: previous.revision, draft: draft('Disk unavailable') }), /verified/);
  assert.deepEqual(await f.act(), previous);
});

test('switching saved briefs replaces the editor and review even within one project version', () => {
  const selected = { job_id: 'build-one', request_digest: sha('first') };
  const mounted = model.sourceEditorKey(project, 3, selected);
  assert.equal(mounted, model.sourceEditorKey({ ...project }, 3, { ...selected }));
  assert.notEqual(mounted, model.sourceEditorKey(project, 3, null));
  assert.notEqual(mounted, model.sourceEditorKey(project, 4, selected));
  assert.notEqual(mounted, model.sourceEditorKey({ ...project, version: 6 }, 3, selected));
  assert.notEqual(mounted, model.sourceEditorKey(project, 3, { ...selected, job_id: 'build-two' }));
  assert.notEqual(mounted, model.sourceEditorKey(project, 3, { ...selected, request_digest: sha('second') }));
});

test('oversize drafts support confirmed deletion only against their complete current contents', async () => {
  const f = store();
  await f.act({ revision: null, draft: draft() });
  const [key] = f.rows.keys();
  const prefix = 'x'.repeat(model.SOURCE_DRAFT_LIMIT * 2);
  f.rows.set(key, prefix + 'a');
  const stale = await f.act();
  assert.equal(stale.status, 'damaged');
  assert.match(stale.revision, /^[a-f0-9]{64}$/);
  await assert.rejects(f.act({ revision: stale.revision, draft: draft() }), /damaged/);
  f.rows.set(key, prefix + 'b');
  await assert.rejects(f.act({ revision: stale.revision, draft: null }), /changed/);
  assert.equal(f.rows.get(key), prefix + 'b');
  const current = await f.act();
  assert.equal(current.status, 'damaged');
  assert.notEqual(current.revision, stale.revision);
  assert.equal((await f.act({ revision: current.revision, draft: null })).status, 'empty');
  assert.equal(f.rows.size, 0);
  assert.equal((await f.act({ revision: null, draft: draft() })).status, 'ready');
});
