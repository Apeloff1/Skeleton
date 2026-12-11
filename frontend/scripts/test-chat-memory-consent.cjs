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
  await client.startConversationTurn(owner, { message: 'Remember the verified result', idempotencyKey: 'consented', memoryPolicy: policy });
  assert.equal(posts[1].url, '/api/ai/chat');
  assert.deepEqual(posts[1].body.memory_policy, policy);
  assert.equal(posts[1].body.expected_thread_version, 17);
  assert.equal(posts[1].body.idempotency_key, 'consented');
  assert.equal(posts[1].options.retries, 0);
});

test('answer details show only references on the committed assistant message, never claims inside its prose', () => {
  const Details = load('src/features/Jeeves/ChatAnswerDetails.tsx', {
    react: { useState: () => [true, () => {}] }, 'react/jsx-runtime': jsx, 'react-native': native,
  }).default;
  const message = { author_type: 'assistant', content: 'I saved a memory://invented record',
    citation_refs: [], tool_receipt_refs: [], provider_receipt_refs: [] };
  assert.doesNotMatch(text(Details({ message })), /Memory record:/);
  assert.match(text(Details({ message: { ...message, memory_refs: ['memory://actual-owned-record'] } })), /Memory record: memory:\/\/actual-owned-record/);
  assert.equal(Details({ message: { ...message, author_type: 'user', memory_refs: ['memory://actual-owned-record'] } }), null);
});
