'use strict';
// Executes actual route closures with deterministic hooks and delayed HTTP.
// This validates state/cancellation behavior, not native rendering or a DOM.
const assert = require('node:assert/strict'), { test } = require('node:test'), fs = require('node:fs'), path = require('node:path'), ts = require('typescript'), { compileFunction } = require('node:vm');
const root = path.resolve(__dirname, '..'), tick = () => new Promise(r => setImmediate(r));
function load(file, imports) { const x = ts.transpileModule(fs.readFileSync(path.join(root, file), 'utf8'), { fileName: file, reportDiagnostics: true, compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true } }); assert.equal(x.diagnostics.length, 0); const m = { exports: {} }; compileFunction(x.outputText, ['require', 'module', 'exports'])(id => { assert.ok(Object.hasOwn(imports, id), id); return imports[id]; }, m, m.exports); return m.exports; }
function deferred() { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; }
function nodes(n) { return !n || typeof n !== 'object' ? [] : Array.isArray(n) ? n.flatMap(nodes) : [n, ...nodes(n.props?.children)]; }
const find = (t, id) => nodes(t).find(n => n.props?.testID === id), content = n => !n ? '' : typeof n !== 'object' ? String(n) : Array.isArray(n) ? n.map(content).join(' ') : content(n.props?.children);
const response = (data, status = 200) => ({ ok: status < 400, status, json: async () => data }), spec = name => ({ name, geometry: [{ type: 'box' }], palette: ['#ffffff'], llm_enriched: false });
function fixture(kind) {
    let cursor = 0, params = kind === 'world' ? { game: 'game-a' } : { category: 'tree', build: 'game-a' };
    const slots = [], effects = [], writes = [], calls = [];
    const changed = (old, d) => !old || !d || d.some((v, i) => !Object.is(v, old.deps[i]));
    const React = { useState(initial) { const i = cursor++; if (!slots[i])
            slots[i] = { value: typeof initial === 'function' ? initial() : initial }; return [slots[i].value, v => { slots[i].value = typeof v === 'function' ? v(slots[i].value) : v; writes.push(i); }]; }, useRef(v) { const i = cursor++; if (!slots[i])
            slots[i] = { current: v }; return slots[i]; }, useCallback(fn, deps) { const i = cursor++; if (changed(slots[i], deps))
            slots[i] = { value: fn, deps }; return slots[i].value; }, useMemo(fn, deps) { const i = cursor++; if (changed(slots[i], deps))
            slots[i] = { value: fn(), deps }; return slots[i].value; }, useEffect(run, deps) { const i = cursor++, old = slots[i]; if (changed(old, deps)) {
            const next = { deps, cleanup: old?.cleanup };
            slots[i] = next;
            effects.push(() => { next.cleanup?.(); next.cleanup = run(); });
        } } };
    const wire = { request: async (url) => url.endsWith('/capacity') ? response({ forge: 0, capacity: 100000 }) : url.endsWith('/styles') ? response({ skin_styles: [], complexity: [], intricacy: [], detail_level: [] }) : url.includes('/asset?') ? response({ name: 'Variant', thumb_palette: ['#ffffff'] }) : response({}), get: async (url) => url.endsWith('/kb') ? { ok: true, data: { artifacts: [{ name: 'lore_graph', stage: 'world', present: true }], data: {} } } : url.includes('/systems/') ? { ok: true, data: { build_id: params.game, systems: [{ system: 'economy' }] } } : { ok: true, data: { game_id: params.game, title: 'Game', files: [], required_kinds: [], generated_kinds: [], missing_kinds: [] } }, post: async () => ({ ok: true, data: { job_id: 'job-1' } }), watch: async () => ({ phase: 'completed', message: 'Build completed.' }) };
    const element = (type, props, key) => ({ type, props: props || {}, key }), rn = Object.fromEntries(['View', 'Text', 'ScrollView', 'TouchableOpacity', 'ActivityIndicator', 'SafeAreaView', 'TextInput'].map(k => [k, k]));
    rn.StyleSheet = { create: v => v };
    rn.useWindowDimensions = () => ({ width: 390 });
    rn.Alert = { alert() { } };
    const imports = { react: { __esModule: true, default: React, ...React }, 'react/jsx-runtime': { jsx: element, jsxs: element, Fragment: 'Fragment' }, 'react-native': rn, 'expo-router': { useRouter: () => ({ back() { }, push() { } }), useLocalSearchParams: () => params } };
    if (kind === 'world') {
        imports['../src/utils/apiClient'] = { __esModule: true, default: { get: async (url, options) => { calls.push({ url, options }); return wire.get(url, options); }, post: async (url, body, options) => { calls.push({ url, body, options }); return wire.post(url, body, options); } } };
        imports['../src/product/buildJobLifecycle'] = { watchBuildJob: (...args) => wire.watch(...args) };
        imports['../src/product/worldWorkspace'] = load('src/product/worldWorkspace.ts', {});
    }
    else {
        imports['../src/utils/apiBase'] = { API_BASE: 'http://local.test' };
        imports['../src/utils/apiController'] = { apiFetch: async (url, options) => { calls.push({ url, options }); return wire.request(url, options); } };
        imports['react-native-safe-area-context'] = { SafeAreaView: 'SafeAreaView' };
        imports['@expo/vector-icons'] = { Ionicons: 'Ionicons' };
        imports['../src/utils/lazyMount'] = { lazyDefault: () => 'Construct3DView', LazyMount: 'LazyMount' };
        imports['expo-clipboard'] = { setStringAsync: async () => { } };
    }
    const Component = load(kind === 'world' ? 'app/world-workbench.tsx' : 'app/forge.tsx', imports).default, render = () => { cursor = 0; return Component(); }, flush = () => { while (effects.length)
        effects.shift()(); };
    return { wire, calls, writes, render, effects: flush, setParams(v) { params = v; }, unmount() { for (const s of slots)
            if (s?.cleanup) {
                s.cleanup();
                s.cleanup = undefined;
            } }, async settle() { render(); flush(); await tick(); render(); flush(); await tick(); return render(); } };
}
test('world refresh aborts earlier reads and clears evidence when the new read fails', async () => { const f = fixture('world'), tree = await f.settle(), a = deferred(), b = deferred(); let count = 0; f.wire.get = () => ++count <= 3 ? a.promise : b.promise; const refresh = find(tree, 'world-refresh').props.onPress, p = refresh(); assert.equal(find(f.render(), 'world-refresh'), undefined); const q = refresh(); assert.ok(f.calls.slice(-6, -3).every(c => c.options.signal.aborted)); b.resolve({ ok: false, data: { error: 'offline' } }); await tick(); a.resolve({ ok: true, data: { artifacts: [{ stage: 'world', present: true }] } }); await Promise.all([p, q]); await tick(); assert.ok(find(f.render(), 'world-read-error')); assert.equal(find(f.render(), 'world-refresh'), undefined); f.unmount(); });
test('world rejects malformed successful secondary evidence', async () => { const f = fixture('world'), get = f.wire.get; f.wire.get = url => url.endsWith('/kb') ? get(url) : Promise.resolve({ ok: true, data: { error: 'not found' } }); const tree = await f.settle(); assert.ok(find(tree, 'world-partial-evidence')); assert.match(content(tree), /Unavailable/); f.unmount(); });
test('world navigation clears busy stage and suppresses late submit', async () => { const f = fixture('world'), tree = await f.settle(), pending = deferred(); f.wire.post = () => pending.promise; let watched = 0; f.wire.watch = async () => { watched++; return { phase: 'completed', message: 'Old game' }; }; const job = find(tree, 'world-forge-stage').props.onPress(); await tick(); const call = f.calls.at(-1); f.setParams({ game: 'game-b' }); const next = await f.settle(); assert.ok(call.options.signal.aborted); assert.equal(find(next, 'world-forge-stage').props.disabled, false); pending.resolve({ ok: true, data: { job_id: 'old-job' } }); await job; assert.equal(watched, 0); f.unmount(); });
test('world unmount aborts manual refresh and prevents late state writes', async () => { const f = fixture('world'), tree = await f.settle(), pending = deferred(); f.wire.get = () => pending.promise; const p = find(tree, 'world-refresh').props.onPress(); f.unmount(); const n = f.writes.length; pending.resolve({ ok: true, data: { artifacts: [] } }); await p; assert.equal(f.writes.length, n); });
test('forge failed generation preserves the previous saved asset and identity', async () => { const f = fixture('forge'); await f.settle(); f.wire.request = async (url) => response(url.endsWith('/generate') ? spec('Saved oak') : { construct_id: 'con_original', saved: true }); await find(f.render(), 'uf-generate').props.onPress(); await find(f.render(), 'uf-save').props.onPress(); f.wire.request = async () => response({ detail: 'Unavailable' }, 503); await find(f.render(), 'uf-generate').props.onPress(); assert.match(content(find(f.render(), 'uf-status')), /Generate failed/); assert.match(content(f.render()), /Saved oak/); assert.match(content(find(f.render(), 'uf-save')), /Update saved asset/); f.unmount(); });
test('forge rejects malformed assets and incomplete save receipts', async () => { const f = fixture('forge'); await f.settle(); f.wire.request = async () => response({ name: 'Missing geometry', palette: [] }); await find(f.render(), 'uf-generate').props.onPress(); assert.equal(find(f.render(), 'uf-save'), undefined); f.wire.request = async () => response(spec('Tree')); await find(f.render(), 'uf-generate').props.onPress(); for (const r of [response({ detail: 'denied' }, 403), response({ construct_id: 'con_fake' }), response({ saved: true, construct_id: 42 })]) {
    f.wire.request = async () => r;
    await find(f.render(), 'uf-save').props.onPress();
    assert.match(content(find(f.render(), 'uf-status')), /Save failed/);
    assert.equal(find(f.render(), 'uf-build-id'), undefined);
} f.unmount(); });
test('forge is single-flight and cannot claim unconfirmed model enrichment', async () => { const f = fixture('forge'); await f.settle(); const pending = deferred(); f.wire.request = () => pending.promise; const press = find(f.render(), 'uf-generate').props.onPress, n = f.calls.length, p = press(); await press(); assert.equal(f.calls.length, n + 1); assert.equal(find(f.render(), 'uf-generate').props.accessibilityState.busy, true); pending.resolve(response(spec('Tree'))); await p; assert.match(content(find(f.render(), 'uf-status')), /AI enrichment was not confirmed/); f.unmount(); });
test('forge variant is a new asset and cannot overwrite the previous saved ID', async () => { const f = fixture('forge'); await f.settle(); f.wire.request = async (url) => response(url.endsWith('/save') ? { saved: true, construct_id: 'con_first' } : spec('Tree')); await find(f.render(), 'uf-generate').props.onPress(); await find(f.render(), 'uf-save').props.onPress(); await find(f.render(), 'uf-variant-3').props.onPress(); assert.match(content(find(f.render(), 'uf-save')), /Save asset/); await find(f.render(), 'uf-save').props.onPress(); assert.equal(JSON.parse(f.calls.filter(c => c.url.endsWith('/save')).at(-1).options.body).construct_id, null); f.unmount(); });
test('forge category change aborts observation and rejects a late old preview', async () => { const f = fixture('forge'); await f.settle(); const pending = deferred(); f.wire.request = () => pending.promise; const p = find(f.render(), 'uf-generate').props.onPress(), call = f.calls.at(-1); f.setParams({ category: 'stone' }); f.render(); f.effects(); assert.ok(call.options.signal.aborted); pending.resolve(response(spec('Old tree'))); await p; assert.doesNotMatch(content(f.render()), /Old tree/); f.unmount(); });
test('forge vault and style pack failures cannot report successful changes', async () => { const f = fixture('forge'); await f.settle(); f.wire.request = async (url) => response(url.endsWith('/save') ? { saved: true, construct_id: 'con_first' } : spec('Tree')); await find(f.render(), 'uf-generate').props.onPress(); await find(f.render(), 'uf-save').props.onPress(); for (const id of ['uf-mount', 'uf-gamefiles', 'uf-extract']) {
    f.wire.request = async () => response({ detail: 'Unavailable' }, 503);
    await find(f.render(), id).props.onPress();
    assert.match(content(find(f.render(), 'uf-status')), /failed/);
} f.wire.request = async () => response({}); await find(f.render(), 'uf-save-pack').props.onPress(); assert.match(content(find(f.render(), 'uf-status')), /Pack save failed/); f.unmount(); });
