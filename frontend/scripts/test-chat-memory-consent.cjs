'use strict';
const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const { compileFunction } = require('node:vm');
const ts = require('typescript');
const ROOT = path.resolve(__dirname, '..');
function load(relative, imports = {}) {
  const output = ts.transpileModule(fs.readFileSync(path.join(ROOT, relative), 'utf8'), {
    fileName: relative, reportDiagnostics: true,
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  });
  assert.equal(output.diagnostics.length, 0);
  const module = { exports: {} };
  compileFunction(output.outputText, ['require', 'module', 'exports'])(id => {
    assert.ok(Object.hasOwn(imports, id), `Unexpected dependency: ${id}`);
    return imports[id];
  }, module, module.exports);
  return module.exports;
}
const node = (type, props) => typeof type === 'function' ? type(props) : { type, props: props ?? {} };
const native = { StyleSheet: { create: value => value }, Text: 'Text', View: 'View', TouchableOpacity: 'TouchableOpacity' };
const jsx = { jsx: node, jsxs: node };
function memoryClient(api = {}, getToken = () => 'account-1') {
  const errors = load('src/product/chatErrors.ts');
  const cooperation = load('src/product/chatCooperation.ts', { './chatErrors': errors });
  return load('src/product/governedConversationClient.ts', {
    'expo-crypto': {}, '../utils/apiClient': { __esModule: true, default: api }, './conversationProjection': {},
    '../auth/gameforgeAuth': { authHeaders: value => value ?? {}, getAuthToken: getToken },
    './chatErrors': errors, './chatCooperation': cooperation,
  });
}
function find(value, label) {
  if (!value || typeof value !== 'object') return undefined;
  if (Array.isArray(value)) return value.map(child => find(child, label)).find(Boolean);
  return value.props?.accessibilityLabel === label ? value : find(value.props?.children, label);
}
function text(value) {
  if (typeof value === 'string' || typeof value === 'number') return String(value);
  if (Array.isArray(value)) return value.map(text).join('');
  return value && typeof value === 'object' ? text(value.props?.children) : '';
}

test('actual memory checkbox requires explicit consent and cannot change pending or unavailable work', () => {
  const Control = load('src/features/Jeeves/ChatMemoryControl.tsx', {
    react: {}, 'react/jsx-runtime': jsx, 'react-native': native,
  }).default;
  let enabled = false;
  const render = (available = true, disabled = false) => Control({ enabled, available, disabled, change: value => { enabled = value; } });
  let tree = render();
  assert.equal(find(tree, 'Remember verified replies').props.accessibilityState.checked, false);
  assert.match(text(tree), /Off by default/);
  find(tree, 'Remember verified replies').props.onPress();
  assert.equal(enabled, true);
  assert.match(text(render()), /sending alone does not/);
  assert.match(text(render()), /separate from conversation deletion/);
  tree = render(true, true);
  assert.equal(find(tree, 'Remember verified replies').props.disabled, true);
  find(tree, 'Remember verified replies').props.onPress();
  assert.equal(enabled, true);
  find(render(false), 'Remember verified replies').props.onPress();
  assert.equal(enabled, false, 'withdraw consent even if readiness disappears');
  find(render(false), 'Remember verified replies').props.onPress();
  assert.equal(enabled, false, 'unavailable work cannot opt in');
});

test('actual canonical transport binds explicit memory consent to the original turn without implicit retries', async () => {
  const errors = load('src/product/chatErrors.ts');
  const cooperation = load('src/product/chatCooperation.ts', { './chatErrors': errors });
  const posts = [];
  const client = load('src/product/governedConversationClient.ts', {
    'expo-crypto': {}, '../utils/apiClient': { __esModule: true, default: {
      async post(url, body, options) { posts.push({ url, body, options }); return { ok: true, data: { success: false, accepted: true, terminal: false } }; },
    } }, './conversationProjection': {}, '../auth/gameforgeAuth': { authHeaders: value => value ?? {} },
    './chatErrors': errors, './chatCooperation': cooperation,
  });
  const owner = { thread_id: 'owned-thread', version: 17 };
  await client.startConversationTurn(owner, { message: 'Ordinary conversation', idempotencyKey: 'off' });
  assert.equal(posts[0].body.memory_policy, undefined);
  const policy = { persist_verified_response: true, kind: 'semantic', namespace: 'assistant' };
  await client.startConversationTurn(owner, { message: 'Remember the verified result', idempotencyKey: 'consented', memoryPolicy: policy,
    memoryReferences: [{ memory_id: '11111111-1111-4111-8111-111111111111', namespace: 'assistant' }] });
  assert.equal(posts[1].url, '/api/ai/chat');
  assert.deepEqual(posts[1].body.memory_policy, policy);
  assert.deepEqual(posts[1].body.memory_references, [{ memory_id: '11111111-1111-4111-8111-111111111111', namespace: 'assistant' }]);
  assert.equal(posts[1].body.expected_thread_version, 17);
  assert.equal(posts[1].body.idempotency_key, 'consented');
  assert.equal(posts[1].options.retries, 0);
  const selected = { memory_id: '11111111-1111-4111-8111-111111111111', namespace: 'assistant' };
  for (const memoryReferences of [[selected, selected], [{ ...selected, namespace: ' assistant' }],
    [{ ...selected, memory_id: 'invented' }], Array.from({ length: 9 }, () => selected)]) {
    await assert.rejects(client.startConversationTurn(owner, { message: 'Invalid selection', idempotencyKey: 'invalid', memoryReferences }));
  }
  assert.equal(posts.length, 2, 'invalid selections never dispatch');
});

test('answer details show only references on the committed assistant message, never claims inside its prose', () => {
  const Details = load('src/features/Jeeves/ChatAnswerDetails.tsx', {
    react: { useState: () => [true, () => {}] }, 'react/jsx-runtime': jsx, 'react-native': native,
    '../../product/governedConversationClient': memoryClient(),
  }).default;
  const message = { author_type: 'assistant', content: 'I saved a memory://invented record',
    citation_refs: [], tool_receipt_refs: [], provider_receipt_refs: [] };
  assert.doesNotMatch(text(Details({ message })), /Memory record:/);
  assert.match(text(Details({ message: { ...message, memory_refs: ['memory://actual-owned-record'] } })), /Memory record: memory:\/\/actual-owned-record/);
  assert.equal(Details({ message: { ...message, author_type: 'user', memory_refs: ['memory://actual-owned-record'] } }), null);
});

const memoryId = '11111111-1111-4111-8111-111111111111';
const activeGuard = () => ({ schema: 'skeleton.canonical-memory-retirement-guard.v1', memory_id: memoryId,
  namespace: 'assistant', version: 2, source_epoch: 6, state: 'active', expires_at: null });

test('selection requires real owned active metadata and cannot cross an account change', async () => {
  const requests = []; let guard = activeGuard(); let token = 'account-1';
  const client = memoryClient({ get: async (url, options) => { requests.push({ url, options }); return { ok: true, data: guard }; } }, () => token);
  assert.deepEqual(await client.resolveAssistantMemoryReference('memory:' + memoryId), { memory_id: memoryId, namespace: 'assistant' });
  assert.equal(requests[0].url, '/api/ai/memory/' + memoryId + '/retirement?namespace=assistant');
  assert.equal(requests[0].options.retries, 0);
  for (const change of [value => { value.memory_id = '22222222-2222-4222-8222-222222222222'; },
    value => { value.namespace = 'other'; }, value => { value.state = 'tombstoned'; },
    value => { value.source_epoch = 7; }, value => { value.version = 0; },
    value => { value.expires_at = '2000-01-01T00:00:00Z'; }]) {
    guard = activeGuard(); change(guard);
    await assert.rejects(client.resolveAssistantMemoryReference('memory:' + memoryId), error => error.code === 'invalid_memory_reference');
  }
  const before = requests.length;
  for (const reference of ['memory://invented', 'memory:ABCDEFAB-1111-4111-8111-111111111111', 'prose memory:' + memoryId]) {
    await assert.rejects(client.resolveAssistantMemoryReference(reference));
  }
  assert.equal(requests.length, before);
  const switched = memoryClient({ get: async () => { token = 'account-2'; return { ok: true, data: activeGuard() }; } }, () => token);
  await assert.rejects(switched.resolveAssistantMemoryReference('memory:' + memoryId), error => error.kind === 'authorization');
});

test('saved-answer selection action ignores prose and cannot operate during a pending turn', () => {
  const Details = load('src/features/Jeeves/ChatAnswerDetails.tsx', {
    react: { useState: () => [true, () => {}] }, 'react/jsx-runtime': jsx, 'react-native': native,
    '../../product/governedConversationClient': memoryClient(),
  }).default;
  const selected = [];
  const message = { author_type: 'assistant', content: 'memory:' + memoryId,
    citation_refs: [], tool_receipt_refs: [], provider_receipt_refs: [], memory_refs: ['memory://invented', 'memory:' + memoryId] };
  find(Details({ message, onUseMemory: reference => selected.push(reference) }), 'Use saved memory in next message').props.onPress();
  assert.deepEqual(selected, ['memory:' + memoryId]);
  find(Details({ message, disabled: true, onUseMemory: reference => selected.push(reference) }), 'Use saved memory in next message').props.onPress();
  assert.equal(selected.length, 1);
  assert.equal(find(Details({ message: { ...message, memory_refs: [] }, onUseMemory: reference => selected.push(reference) }), 'Use saved memory in next message'), undefined);
});
