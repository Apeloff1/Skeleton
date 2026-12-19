'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const { compileFunction } = require('node:vm');

function load(name, imports = {}) {
  const file = path.resolve(__dirname, '../../src', name);
  const src = ts.transpileModule(fs.readFileSync(file, 'utf8'), { fileName: file,
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } });
  const exports = {};
  compileFunction(src.outputText, ['require', 'exports'])(id => {
    assert.ok(Object.hasOwn(imports, id), 'Unexpected dependency ' + id);
    return imports[id];
  }, exports);
  return exports;
}

const manual = load('product/manualPlaytest.ts');
const catalog = {
  schema_version: 'skeleton.jeeves.manual_playtest.v1',
  observer_notes: ['Where did the player hesitate?'], evidence_to_capture: ['timestamped notes'],
  tracks: [{ key: 'stage', title: 'Level design', checks: [
    { criterion: 'Entry orients', guidance: ['single clear affordance'] },
    { criterion: 'Every gate has a visible clue', guidance: ['Each gate has a visible clue before it'] },
    { criterion: 'Intensity has releases', guidance: ['No two highs without a release'] },
  ] }],
};

function fixture(api = {}) {
  let epoch = 4;
  const auth = { getAuthEpoch: () => epoch, getAuthToken: () => 'test' };
  const client = load('product/projectNoteClient.ts', {
    'expo-crypto': { randomUUID: () => crypto.randomUUID() }, '../utils/apiClient': { default: api },
    '../auth/gameforgeAuth': auth, './manualPlaytest': manual,
  });
  const signal = new AbortController();
  return { client, signal, auth, session: client.projectNoteClient('private-project', epoch, signal.signal),
    expire: () => { ++epoch; } };
}

test('playtest guide requests carry no project, report or query and are fenced by the current account', async () => {
  const calls = [];
  let change = () => {};
  const h = fixture({ get: async (url, options) => {
    calls.push({ url, options });
    change();
    return { ok: true, status: 200, data: catalog };
  } });
  assert.deepEqual(await h.session.playtest(), catalog);
  assert.deepEqual(calls[0], { url: '/api/game-studio-tools/playtest', options: {
    signal: h.signal.signal, rejectRedirects: true, maxResponseChars: 65536, timeoutMs: 30000, retries: 0,
  } });
  change = h.expire;
  await assert.rejects(h.session.playtest(), { status: 401 });
  await assert.rejects(h.session.playtest(), { status: 401 });
  assert.equal(calls.length, 2);
});

test('duplicate, malformed and oversized checklists never render', async () => {
  for (const alter of [
    c => { c.tracks = []; }, c => { c.tracks.push(c.tracks[0]); },
    c => { c.tracks[0].checks.push(c.tracks[0].checks[0]); },
    c => { c.tracks[0].checks[0].criterion = 'Forged\n[Works]'; },
    c => { c.tracks[0].checks[1].guidance = []; },
    c => { c.tracks[0].checks[2].guidance[0] = 'x'.repeat(181); },
    c => { c.schema_version = 'other'; }, c => { c.tracks[0] = null; },
  ]) {
    const data = structuredClone(catalog);
    alter(data);
    const h = fixture({ get: async () => ({ ok: true, status: 200, data }) });
    await assert.rejects(h.session.playtest(), /guides are unavailable/);
  }
});

test('human-readable reports bind the previous build to each exact check and reject stale reports', () => {
  const first = manual.newPlaytest(catalog.tracks[0]);
  first.build = 'Fjord 09';
  first.findings[0] = { outcome: 'Fix', observation: 'Missed the arrow at 0:24 🧭' };
  first.findings[1].outcome = 'Works';
  const report = manual.reviewReport(first);
  assert.deepEqual(manual.readPlaytest(catalog, report), first);
  for (const changed of [report.replace('Entry orients', 'New revision'), report.replace('Fjord 09', ' '),
    report.replace('Fix', 'Certified'), report.split('\n').slice(0, -1).join('\n'), report + '\n[Fix] Extra']) {
    assert.equal(manual.readPlaytest(catalog, changed), null);
  }
  const second = manual.newPlaytest(first.track);
  second.build = 'Fjord 10';
  assert.equal(manual.playtestProgress(second, first).awaitingRetest, 1);
  second.findings[0].outcome = 'Works';
  second.findings[1].outcome = 'Fix';
  assert.deepEqual(manual.playtestProgress(second, first), {
    working: 1, fixes: 1, untested: 1, resolved: 1, regressions: 1, awaitingRetest: 0,
  });
  assert.equal(manual.reviewReport(first), report);
});

// Run both production components, the note client and worksheet logic. Only the
// native controls, hook scheduler and HTTP replies are supplied by this harness.
function panel(role) {
  const posts = [], copies = [], slots = [];
  const { auth, client } = fixture({
    get: async () => ({ ok: true, status: 200, data: catalog }),
    post: async (url, body) => {
      posts.push({ url, body });
      return { ok: true, status: 200, data: { ...body, indexed: posts.length > 1,
        timestamp: '2026-12-10T10:00:00Z', session_id: 'a'.repeat(64) } };
    },
  });
  let cursor;
  function useState(initial) {
    const i = cursor++;
    if (!(i in slots)) slots[i] = typeof initial === 'function' ? initial() : initial;
    return [slots[i], next => { slots[i] = typeof next === 'function' ? next(slots[i]) : next; }];
  }
  const jsx = (type, props) => typeof type === 'function' ? type(props) : { type, props };
  const Panel = load('features/Jeeves/ProjectNotesPanel.tsx', {
    react: { useState, useRef: val => useState({ current: val })[0], useEffect: () => {} },
    'react/jsx-runtime': { jsx, jsxs: jsx },
    'react-native': { ScrollView: 'ScrollView', StyleSheet: { create: x => x }, Text: 'Text',
      TextInput: 'TextInput', TouchableOpacity: 'Button', View: 'View' },
    'expo-clipboard': { setStringAsync: async text => { copies.push(text); return true; } },
    '../../product/manualPlaytest': manual, '../../product/projectNoteClient': client,
    '../../auth/gameforgeAuth': auth, '../../auth/StudioLoginGate': { useStudioAuth: () => ({ role }) },
    './ChatWorkspace.styles': { default: {}, colors: {} },
  }).default;
  const text = x => Array.isArray(x) ? x.map(text).join('') : x?.props ? text(x.props.children) :
    typeof x === 'number' || typeof x === 'string' ? String(x) : '';
  function render() { cursor = 0; const view = Panel({ epoch: 4 }); slots.length = cursor; return view; }
  function find(label, tree = render()) {
    if (Array.isArray(tree)) return tree.map(x => x === undefined ? null : find(label, x)).find(Boolean);
    if (!tree?.props) return;
    if (tree.props.accessibilityLabel === label || (tree.type === 'Button' && text(tree) === label)) return tree.props;
    if (tree.props.children !== undefined) return find(label, tree.props.children);
  }
  return { posts, copies, find, text: () => text(render()),
    write: (label, value) => find(label).onChangeText(value),
    async press(label) {
      const button = find(label);
      assert.ok(button?.onPress && !button.disabled, label);
      button.onPress();
      await new Promise(resolve => setImmediate(resolve));
      render();
    } };
}

test('an editor can record an issue, inspect guidance, preview, retry the exact save and retest from scratch', async () => {
  const ui = panel('editor');
  await ui.press('Playtest');
  await ui.press('Level design');
  assert.ok(ui.find('Preview report').disabled);
  ui.write('Build name or version', 'Grove 1');
  assert.ok(ui.find('Preview report').disabled);
  await ui.press('Works');
  await ui.press('Next');
  await ui.press('Fix');
  await ui.press('Jeeves guide');
  assert.match(ui.text(), /Each gate has a visible clue before it/);
  ui.write('Observation for this check', 'Key is hidden\nbehind foliage');
  await ui.press('Preview report');
  assert.match(ui.text(), /\[Untested\] Intensity/);
  assert.equal(ui.posts.length + ui.copies.length, 0);
  await ui.press('Copy report');
  assert.match(ui.copies[0], /Key is hidden behind foliage/);
  await ui.press('Save playtest');
  assert.match(ui.text(), /indexing is pending/);
  await ui.press('Retry same save');
  assert.deepEqual(ui.posts[0], ui.posts[1]);
  assert.equal(ui.posts[0].url, '/api/memory-engine/context');
  assert.equal(ui.posts[0].body.context, ui.copies[0]);
  assert.equal(ui.posts[0].body.pipeline, 'game-builder');
  await ui.press('Retest build');
  assert.match(ui.text(), /Check 2 of 3/);
  assert.match(ui.text(), /3 untested/);
  assert.match(ui.text(), /Key is hidden behind foliage/);
  assert.equal(ui.find('Build name or version').value, '');
  assert.equal(ui.find('Observation for this check').value, '');
  await ui.press('Works');
  assert.match(ui.text(), /1 fixed/);
  assert.equal(ui.posts.length, 2);
});

test('a viewer can collect observations and copy them without access to private writes', async () => {
  const ui = panel('viewer');
  await ui.press('Playtest');
  await ui.press('Level design');
  ui.write('Build name or version', 'Grove 2');
  await ui.press('Fix');
  await ui.press('Preview report');
  assert.equal(ui.find('Save playtest'), undefined);
  await ui.press('Copy report');
  assert.ok(ui.copies[0].includes('Grove 2'));
  assert.equal(ui.posts.length, 0);
});
