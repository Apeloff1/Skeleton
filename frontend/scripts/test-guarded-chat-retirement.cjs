'use strict';
// Run the actual clients and controller with isolated transport/platform seams.
const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const { compileFunction } = require('node:vm');
const ts = require('typescript');
const ROOT = path.resolve(__dirname, '..');
function load(relative, imports = {}) {
  const compiled = ts.transpileModule(fs.readFileSync(path.join(ROOT, relative), 'utf8'), {
    fileName: relative, reportDiagnostics: true,
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
  });
  assert.equal(compiled.diagnostics.length, 0, relative + ' must compile');
  const module = { exports: {} };
  compileFunction(compiled.outputText, ['require', 'module', 'exports'])(id => {
    assert.ok(Object.hasOwn(imports, id), relative + ': unexpected integration ' + id);
    return imports[id];
  }, module, module.exports);
  return module.exports;
}
const errors = load('src/product/chatErrors.ts');
const cooperation = load('src/product/chatCooperation.ts', { './chatErrors': errors });
const threadId = '11111111-1111-4111-8111-111111111111';
const otherId = '22222222-2222-4222-8222-222222222222';
const branchId = '33333333-3333-4333-8333-333333333333';
const turnKey = 'chat:original-request';
const tick = () => new Promise(resolve => setImmediate(resolve));
function deferred() { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; }
function thread(id = threadId, patch = {}) {
  return { schema_version: 1, thread_id: id, tenant_id: 'tenant-1', owner_id: 'actor-1',
    active_branch_id: branchId, created_at: '2026-12-03T12:00:00.000Z', updated_at: '2026-12-03T12:00:00.000Z',
    title: 'Saved conversation', state: 'active', version: 3, message_sequence: 2, data_class: 'internal', ...patch };
}
function message(sequence, role, id = threadId, patch = {}) {
  return { schema_version: 1, message_id: `00000000-0000-4000-8000-${String(sequence).padStart(12, '0')}`,
    thread_id: id, branch_id: branchId, sequence, author_type: role, created_at: '2026-12-03T12:00:00.000Z',
    idempotency_key: sequence === 3 ? turnKey : 'turn-' + sequence, content: 'Retained ' + role + ' content',
    attachment_refs: [], tool_receipt_refs: [], provider_receipt_refs: [], memory_refs: [], citation_refs: [], artifact_refs: [],
    data_class: 'internal', ...patch };
}
function acknowledgement(owner = thread()) {
  return { ok: true, status: 200, data: { complete: true, deletion_state: 'deleted', plan_id: 'plan-1',
    thread: { ...owner, state: 'deleted', title: 'Deleted conversation', message_sequence: 0, version: owner.version + 2 } } };
}
function clientFixture(api, auth = { authHeaders: headers => headers ?? {} }) {
  return load('src/product/governedConversationClient.ts', {
    'expo-crypto': {}, '../utils/apiClient': { __esModule: true, default: api }, './conversationProjection': {},
    '../auth/gameforgeAuth': auth, './chatErrors': errors, './chatCooperation': cooperation,
  });
}
function legacyClient(api, getAuthToken) {
  return load('src/product/chatSessionClient.ts', {
    'react-native': { Platform: { OS: 'web' } }, '@react-native-async-storage/async-storage': {},
    'expo-crypto': {}, '../utils/apiBase': {}, '../utils/apiClient': { __esModule: true, default: api },
    '../auth/gameforgeAuth': { authHeaders: () => ({}), getAuthToken }, './chatErrors': errors,
    './conversationProjection': {}, '../features/Jeeves/workspace': {}, './chatCooperation': cooperation, './chatModelCatalog': {},
  });
}

test('canonical deletion transport requires a complete exact owner and thread acknowledgement', async () => {
  const calls = [], owner = thread();
  const wire = { value: acknowledgement(owner) };
  const client = clientFixture({ async delete(url, options) { calls.push({ url, options }); return wire.value; } });
  const deleted = await client.requestConversationDeletion(owner);
  assert.equal(deleted.state, 'deleted');
  assert.equal(calls[0].url, '/api/v1/conversations/' + threadId + '?expected_thread_version=3');
  assert.equal(calls[0].options.retries, 0);
  for (const change of [
    result => { result.data.complete = false; }, result => { result.data.complete = 'true'; },
    result => { delete result.data.deletion_state; }, result => { result.data.deletion_state = 'pending'; },
    result => { result.data.thread.state = 'deleting'; }, result => { result.data.thread.thread_id = otherId; },
    result => { result.data.thread.tenant_id = 'neighbor'; }, result => { result.data.thread.owner_id = 'neighbor'; },
    result => { result.data.thread.version = owner.version - 1; },
  ]) {
    wire.value = acknowledgement(owner); change(wire.value);
    await assert.rejects(client.requestConversationDeletion(owner), error => error.code === 'invalid_conversation');
  }
});

test('deletion acknowledgement stays bound to the original request while callers change their view', async () => {
  const owner = thread(), pending = deferred();
  const client = clientFixture({ delete: () => pending.promise });
  const deleting = client.requestConversationDeletion(owner);
  owner.owner_id = 'neighbor'; owner.version = 50;
  pending.resolve(acknowledgement(thread()));
  assert.equal((await deleting).owner_id, 'actor-1');
});

test('legacy canonical client rejects incomplete or foreign deletion acknowledgements', async () => {
  let result = acknowledgement();
  const client = legacyClient({ get: async () => ({ ok: true, status: 200, data: { thread: thread() } }), delete: async () => result }, () => 'account-1');
  await client.deleteCanonicalChat(threadId);
  for (const patch of [{ complete: false }, { deletion_state: 'pending' },
    { thread: { ...acknowledgement().data.thread, owner_id: 'neighbor' } }]) {
    result = acknowledgement(); Object.assign(result.data, patch);
    await assert.rejects(client.deleteCanonicalChat(threadId), error => error.kind === 'protocol');
  }
});

function controllerFixture({ pending = false } = {}) {
  let token = 'account-1';
  const disk = new Map(), storageKey = 'canonical-chat-ui:v1:tenant-1:actor-1';
  const users = [message(1, 'user'), message(2, 'assistant', threadId,
    { causal_user_message_id: message(1, 'user').message_id })];
  if (pending) users.push(message(3, 'user'));
  const owner = thread(threadId, pending ? { version: 4, message_sequence: 3 } : {});
  if (pending) disk.set(storageKey, JSON.stringify({ schema_version: 1, activeThreadId: threadId,
    selectedModelId: 'model-1', pendingTurns: [{ threadId, idempotencyKey: turnKey, lastEventId: 2 }] }));
  const calls = { deletes: [], follows: [], opens: [], resume: 0, submit: 0 };
  const wire = {
    identity: async () => ({ tenantId: 'tenant-1', principalId: 'actor-1' }),
    delete: async () => acknowledgement(owner),
    page: async () => ({ threads: [owner, thread(otherId)], nextCursor: null }),
    open: async id => ({ thread: id === threadId ? owner : thread(id, { message_sequence: 0 }), messages: id === threadId ? users : [] }),
    follow: deferred(), rename: async () => ({ ...owner, title: 'Renamed', version: owner.version + 1 }),
    export: async () => ({ filename: 'conversation.md', content: 'Old exported conversation' }),
  };
  const realClient = clientFixture({ delete: async (url, options) => { calls.deletes.push({ url, options }); return wire.delete(url, options); } });
  const conversation = { ...realClient,
    listConversationPage: (...args) => wire.page(...args),
    reconstructConversation: async (id, options) => { calls.opens.push({ id, options }); return wire.open(id, options); },
    getConversationRecovery: async () => ({ pending_turn: null, regeneration_requests: [] }),
    getConversationTurn: async id => pending
      ? { success: false, accepted: true, terminal: false, state: 'running', thread: owner, user_message: users[2], operation_id: 'operation-1', engine_execution_id: 'execution-1' }
      : { success: true, accepted: true, terminal: true, state: 'completed', thread: owner, user_message: users[0], assistant_message: users[1] },
    renameConversation: (...args) => wire.rename(...args), getConversationExport: (...args) => wire.export(...args),
    resumeConversationTurn: async () => { calls.resume++; throw new Error('Deletion must never resume a turn'); },
  };
  const ai = {
    getChatModels: async () => ({ models: [{ id: 'model-1', available: true, selectable: true, active: true }] }),
    validateChatTurn: value => value,
    followChatTurn: (id, key, options) => { calls.follows.push({ id, key, options }); return wire.follow.promise; },
    submitChatTurn: async () => { calls.submit++; throw new Error('Deletion must not submit a turn'); },
  };
  const { ChatController } = load('src/product/chatController.ts', {
    '@react-native-async-storage/async-storage': { getItem: async key => disk.get(key) ?? null, setItem: async (key, value) => { disk.set(key, value); } },
    '../auth/gameforgeAuth': { getAuthToken: () => token, resolveStorageTenantIdentity: () => wire.identity() },
    './governedConversationClient': conversation, './aiChatClient': ai, './chatErrors': errors, './chatCooperation': cooperation,
  });
  return { controller: new ChatController(), wire, calls, disk, storageKey, owner, users, setToken(value) { token = value; } };
}

test('pending or incomplete deletion retains populated history and exact unresolved turn for explicit retry', async t => {
  const f = controllerFixture({ pending: true }); t.after(() => f.controller.dispose());
  await f.controller.initialize(); const before = f.controller.getSnapshot();
  for (const response of [
    { ok: false, status: 503, error: 'unavailable', data: { detail: { code: 'conversation_delete_pending' } } },
    { ...acknowledgement(f.owner), data: { ...acknowledgement(f.owner).data, complete: false } },
  ]) {
    f.wire.delete = async () => response;
    await assert.rejects(f.controller.remove());
    const after = f.controller.getSnapshot();
    assert.deepEqual(after.messages, before.messages); assert.equal(after.activeThread.thread_id, threadId);
    assert.deepEqual(after.pending, before.pending); assert.equal(after.pending.idempotencyKey, turnKey);
  }
  assert.equal(f.calls.resume, 0); assert.equal(f.calls.submit, 0);
  f.wire.delete = async () => acknowledgement(f.owner);
  await f.controller.remove();
  assert.equal(f.controller.getSnapshot().activeThread, null); assert.deepEqual(f.controller.getSnapshot().messages, []);
  assert.equal(f.controller.getSnapshot().pending, null);
  f.controller.dispose(); await tick();
  assert.deepEqual(JSON.parse(f.disk.get(f.storageKey)).pendingTurns, []);
});

test('late streamed text and terminal result cannot restore a retired conversation', async t => {
  const f = controllerFixture({ pending: true }); t.after(() => f.controller.dispose());
  await f.controller.initialize(); const observer = f.calls.follows[0];
  await f.controller.remove();
  assert.equal(observer.options.signal.aborted, true);
  observer.options.onText('Late old answer');
  f.wire.follow.resolve({ success: true, terminal: true, thread: f.owner,
    user_message: f.users[2], assistant_message: message(4, 'assistant') });
  await tick();
  assert.equal(f.controller.getSnapshot().activeThread, null); assert.deepEqual(f.controller.getSnapshot().messages, []);
  assert.equal(f.controller.getSnapshot().threads.some(value => value.thread_id === threadId), false);
});

test('a transcript read already started by terminal reconciliation cannot win after deletion acknowledgement', async t => {
  const f = controllerFixture({ pending: true }); t.after(() => f.controller.dispose());
  await f.controller.initialize(); const late = deferred(), entered = deferred();
  f.wire.open = () => { entered.resolve(); return late.promise; };
  f.wire.follow.resolve({ success: true, terminal: true, thread: f.owner,
    user_message: f.users[2], assistant_message: message(4, 'assistant') });
  await entered.promise; await f.controller.remove();
  late.resolve({ thread: f.owner, messages: f.users }); await tick();
  assert.equal(f.controller.getSnapshot().activeThread, null); assert.deepEqual(f.controller.getSnapshot().messages, []);
});

test('late list and rename responses cannot restore a deleted header', async t => {
  const f = controllerFixture(); t.after(() => f.controller.dispose()); await f.controller.initialize();
  const page = deferred(), renamed = deferred();
  f.wire.page = () => page.promise; f.wire.rename = () => renamed.promise;
  const listing = f.controller.refreshThreads(), renaming = f.controller.rename('New title'); await tick();
  await f.controller.remove();
  page.resolve({ threads: [f.owner], nextCursor: null }); renamed.resolve({ ...f.owner, title: 'Late title' });
  await Promise.all([listing, renaming]);
  assert.equal(f.controller.getSnapshot().activeThread, null);
  assert.equal(f.controller.getSnapshot().threads.some(value => value.thread_id === threadId), false);
});

test('account or selected-thread changes during identity verification admit no deletion request', async t => {
  for (const change of ['account', 'selection']) {
    const f = controllerFixture(); t.after(() => f.controller.dispose()); await f.controller.initialize();
    const identity = deferred(); f.wire.identity = () => identity.promise;
    const removing = f.controller.remove();
    let opening;
    if (change === 'account') f.setToken('account-2'); else opening = f.controller.openConversation(otherId);
    identity.resolve({ tenantId: 'tenant-1', principalId: 'actor-1' });
    await assert.rejects(removing, error => error.kind === (change === 'account' ? 'authorization' : 'cancelled'));
    if (opening) await opening;
    assert.equal(f.calls.deletes.length, 0);
  }
});

test('deleting one conversation does not clear another conversation opened while the acknowledgement is pending', async t => {
  const f = controllerFixture(); t.after(() => f.controller.dispose()); await f.controller.initialize();
  const response = deferred(); f.wire.delete = () => response.promise;
  const removing = f.controller.remove(); await tick(); await f.controller.openConversation(otherId);
  response.resolve(acknowledgement(f.owner)); await removing;
  assert.equal(f.controller.getSnapshot().activeThread.thread_id, otherId);
  assert.equal(f.controller.getSnapshot().threads.some(value => value.thread_id === threadId), false);
});

test('an export awaiting its response cannot release old content after deletion acknowledgement', async t => {
  const f = controllerFixture(); t.after(() => f.controller.dispose()); await f.controller.initialize();
  const document = deferred(); f.wire.export = () => document.promise;
  const exporting = f.controller.exportConversation('markdown'); await tick(); await f.controller.remove();
  document.resolve({ filename: 'old.md', content: 'Old private conversation' });
  await assert.rejects(exporting, error => error.kind === 'cancelled');
});

test('a duplicate Delete call stays pending instead of returning an invented completion', async t => {
  const f = controllerFixture(); t.after(() => f.controller.dispose()); await f.controller.initialize();
  const response = deferred(); f.wire.delete = () => response.promise;
  const first = f.controller.remove(); await tick();
  await assert.rejects(f.controller.remove(), error => error.code === 'conversation_delete_pending');
  assert.equal(f.calls.deletes.length, 1); assert.equal(f.controller.getSnapshot().messages.length, 2);
  response.resolve(acknowledgement(f.owner)); await first;
  assert.deepEqual(f.controller.getSnapshot().messages, []);
});
