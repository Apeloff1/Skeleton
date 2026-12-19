'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { auditLock, parseYarnV1 } = require('./audit-known-yarn-advisories.cjs');
const root = path.resolve(__dirname, '..');
const lock = fs.readFileSync(path.join(root, 'yarn.lock'), 'utf8');
const manifest = JSON.parse(fs.readFileSync(path.join(root, 'package.json'), 'utf8'));
const snapshot = require('./security/advisory-snapshot-20261211.json');
const entries = parseYarnV1(lock);
function smallLock(name, versions) {
  return '# yarn lockfile v1\n\n' + versions.map((v, i) =>
    name + '@fixture' + i + ':\n  version "' + v + '"\n').join('\n');
}

function reviewedMinimatch(installationRoot = root) {
  // Yarn legitimately hoists the unaffected legacy 3.x API. Exercise the
  // patched 11.x copy used by Expo's real fingerprint consumer instead.
  const expo = require.resolve('expo/package.json', { paths: [installationRoot] });
  const consumer = require.resolve('@expo/fingerprint/package.json', { paths: [path.dirname(expo)] });
  const search = { paths: [path.dirname(consumer)] };
  const metadata = require.resolve('minimatch/package.json', search);
  assert.equal(JSON.parse(fs.readFileSync(metadata, 'utf8')).version, '11.0.10',
    'Expo fingerprint must resolve the reviewed minimatch 11.0.10');
  const entry = require.resolve('minimatch', search);
  const relative = path.relative(path.dirname(metadata), entry);
  assert.ok(relative && !path.isAbsolute(relative) && !relative.startsWith('..'),
    'minimatch implementation must belong to the reviewed consumer package');
  const implementation = require(entry);
  assert.equal(typeof implementation.escape, 'function');
  assert.equal(typeof implementation.Minimatch, 'function');
  return { implementation, entry, consumer, metadata };
}

test('December advisory policy rejects every affected major and mixed vulnerable copy', () => {
  for (const [name, bad, fixed] of [
    ['cross-spawn', ['5.1.0', '6.0.6', '6.0.7', '7.0.6', '7.1.0', '8.0.0'], ['6.0.8', '7.1.1', '7.1.2']],
    ['ws', ['5.2.7', '6.2.6', '7.5.13', '8.22.1'], ['5.2.8', '6.2.7', '7.5.14', '8.23.0']],
    ['minimatch', ['11.0.1', '11.0.5', '11.0.6', '11.0.7', '11.0.8', '11.0.9'], ['3.1.5', '11.0.10']],
    ['semver', ['7.6.3', '7.7.3', '7.8.5'], ['6.3.2', '7.8.6']],
    ['glob', ['13.0.5', '14.0.2', '14.0.5'], ['14.0.6']],
    ['tar', ['7.5.21', '7.5.24', '8.0.0', '8.0.1'], ['8.0.2']],
  ]) {
    for (const version of bad) assert.ok(auditLock(smallLock(name, [version])).outstanding.includes(name), name + '@' + version);
    for (const version of fixed) assert.deepEqual(auditLock(smallLock(name, [version])).outstanding, [], name + '@' + version);
    assert.ok(auditLock(smallLock(name, [fixed.at(-1), bad[0]])).outstanding.includes(name));
  }
});

test('frozen pins cover all ws majors and minimatch copies; unused tar is absent', () => {
  assert.equal(manifest.resolutions['react-native/ws'], '6.2.7');
  assert.equal(manifest.resolutions['@react-native/dev-middleware/ws'], '6.2.7');
  assert.deepEqual(entries.filter(x => x.name === 'ws').map(x => x.version).sort(), ['6.2.7', '7.5.14', '8.23.0']);
  assert.deepEqual(entries.filter(x => x.name === 'minimatch').map(x => x.version).sort(), ['11.0.10', '3.1.5']);
  assert.equal(manifest.resolutions.tar, undefined);
  for (const field of ['dependencies', 'devDependencies', 'optionalDependencies']) assert.equal(manifest[field]?.tar, undefined);
  assert.deepEqual(entries.filter(x => x.name === 'tar' || x.dependencies.includes('tar')), []);
  assert.equal(auditLock(lock).advisory_snapshot, '2026-12-18');
  assert.deepEqual(auditLock(lock).outstanding, []);
  assert.equal(snapshot.reviewed_on, '2026-12-11');
  const current = require('./security/advisory-snapshot-20261218.json');
  assert.equal(current.reviewed_on, auditLock(lock).advisory_snapshot);
  const reviewed = { ...snapshot.reviewed_artifacts, ...current.reviewed_artifacts };
  for (const id of ['node-forge@1.4.5', 'minimatch@11.0.10', 'glob@14.0.6', 'semver@7.8.6', 'ws@6.2.7', 'ws@7.5.14', 'ws@8.23.0']) {
    const artifact = reviewed[id];
    const [name, version] = id.split('@');
    const matching = lock.split(/\n\s*\n/).find(s => s.startsWith(name + '@') && s.includes('  version "' + version + '"'));
    assert.ok(matching, id);
    assert.ok(matching.includes('  integrity ' + artifact.integrity), id + ' integrity');
    assert.ok(matching.includes('.tgz#' + artifact.sha1 + '"'), id + ' resolved identity');
  }
});

test('minimatch escapes literal negation, comments, braces and backslashes without widening', t => {
  const selected = reviewedMinimatch();
  t.diagnostic('reviewed minimatch consumer: ' + selected.consumer + '; implementation: ' + selected.entry);
  const { minimatch, escape } = selected.implementation;
  for (const options of [{}, { windowsPathsNoEscape: true }, { magicalBraces: true },
    { windowsPathsNoEscape: true, magicalBraces: true }]) {
    for (const literal of ['!secret.txt', '#notes.md', '[a]*?.txt']) {
      const pattern = escape(literal, options);
      assert.equal(minimatch(literal, pattern, options), true, JSON.stringify({ literal, options }));
      for (const other of ['passwd', 'secret.txt', 'notes.md', 'axxx.txt']) {
        assert.equal(minimatch(other, pattern, options), false, JSON.stringify({ literal, other, options }));
      }
    }
  }
  const options = { magicalBraces: true };
  const escaped = escape('x\\*', options) + '.{js,ts}';
  assert.equal(minimatch('x\\*.js', escaped, options), true);
  assert.equal(minimatch('x\\anything.js', escaped, options), false);
  const windows = { windowsPathsNoEscape: true, magicalBraces: true };
  const pattern = escape('x{a,b}', windows);
  assert.equal(minimatch('x{a,b}', pattern, windows), true);
  assert.equal(minimatch('xa', pattern, windows), false);
});

test('large wildcard patterns compile in a bounded child without quadratic blocking', () => {
  const selected = reviewedMinimatch();
  const result = spawnSync(process.execPath, ['-e', [
    'const {Minimatch}=require(process.argv[1]);',
    "const pattern=Array(24000).fill('*').join('/');",
    'const matcher=new Minimatch(pattern);',
    "if(!matcher.match(Array(24000).fill('a').join('/'))) process.exit(2);",
  ].join('\n'), selected.entry], { cwd: root, encoding: 'utf8', timeout: 5000, maxBuffer: 16384 });
  assert.equal(result.error, undefined, 'wildcard compile exceeded bounded child budget');
  assert.equal(result.status, 0, result.stderr);
});

test('actual ws receiver bounds automatic pongs and releases completed reservations', { timeout: 5000 }, async () => {
  const WS = require('ws');
  const server = new WS.Server({ host: '127.0.0.1', port: 0, maxPendingAutoPongs: 4 });
  let peer, client;
  try {
    await new Promise((resolve, reject) => { server.once('listening', resolve); server.once('error', reject); });
    const connection = new Promise((resolve, reject) => { server.once('connection', resolve); server.once('error', reject); });
    client = new WS('ws://127.0.0.1:' + server.address().port);
    client.on('error', () => {});
    peer = await connection;
    peer.on('error', () => {});
    const pending = [];
    let terminated = 0;
    const actualTerminate = peer.terminate.bind(peer);
    peer.pong = (_data, _mask, complete) => pending.push(complete);
    peer.terminate = () => { terminated++; actualTerminate(); };
    // Exercise the real installed receiver callback without allocating a real
    // OOM flood. Slow writes retain reservations until their actual callbacks.
    peer._receiver.emit('ping', Buffer.from('one'));
    pending.shift()();
    assert.equal(peer._pendingAutoPongs, 0);
    for (let n = 0; n < 1000; n++) peer._receiver.emit('ping', Buffer.from('bounded'));
    assert.equal(pending.length, 4);
    assert.equal(peer._pendingAutoPongs, 4);
    assert.equal(terminated, 1);
    while (pending.length) pending.shift()();
    assert.equal(peer._pendingAutoPongs, 0);
    actualTerminate();
  } finally {
    if (peer) WS.prototype.terminate.call(peer);
    if (client) client.terminate();
    await new Promise(resolve => server.close(resolve));
  }
});

test('Expo, RN debugger and ESLint resolve the reviewed cross-spawn artifact', () => {
  const finding = auditLock(lock).findings.find(item => item.name === 'cross-spawn');
  assert.deepEqual(finding.versions, ['7.1.2']);
  assert.equal(finding.status, 'patched_in_lock');
  const stanza = lock.split(/\n\s*\n/).find(row => row.startsWith('cross-spawn@'));
  assert.ok(stanza.includes('cross-spawn-7.1.2.tgz#3e2739b30512a074fd9d40681f087ec1dc961f43"'));
  assert.ok(stanza.includes('  integrity sha512-8BPK2r+sKWC8sDinRwLwrFMq2lXTBBwzYYEB9LiCznfMurOi4FOvQflq3XOLGG+HPdMSVpe+k/s96+AtDEOgPg=='));
  for (const consumer of ['@expo/spawn-async', '@react-native/debugger-shell', 'eslint']) {
    const consumerEntry = require.resolve(consumer, { paths: [root] });
    const search = { paths: [path.dirname(consumerEntry)] };
    const metadata = require.resolve('cross-spawn/package.json', search);
    assert.equal(require(metadata).version, '7.1.2', consumer);
    assert.equal(path.dirname(require.resolve('cross-spawn', search)), path.dirname(metadata));
  }
});

test('Expo preserves quoted arguments and rejects multiline Windows batch arguments', async () => {
  const spawnAsync = require('@expo/spawn-async');
  const args = ['Sample Project', 'Æøå', 'review "draft"', 'folder\\', '100% done', ''];
  const result = await spawnAsync(process.execPath, [
    '-e', 'process.stdout.write(JSON.stringify(process.argv.slice(1)))', ...args,
  ], { timeout: 5000 });
  assert.deepEqual(JSON.parse(result.stdout), args);
  // Test the Windows batch encoder directly on every CI platform. No cmd.exe is launched.
  const consumer = require.resolve('@expo/spawn-async');
  const escape = require(require.resolve('cross-spawn/lib/util/escape', {
    paths: [path.dirname(consumer)],
  }));
  assert.equal(escape.batchArgument('review "draft"'), '"review ""draft"""');
  for (const encode of [escape.command, escape.argument, escape.batchCommand, escape.batchArgument]) {
    for (const separator of ['\r', '\n', '\r\n']) {
      assert.throws(() => encode('line one' + separator + 'line two'), /line breaks/);
    }
  }
});

test('Expo resolves patched glob while native codegen keeps its callback API', () => {
  const { createRequire } = require('node:module');
  for (const name of ['@expo/cli', '@expo/config-plugins', '@expo/config',
    '@expo/fingerprint', '@expo/metro-config']) {
    const from = createRequire(require.resolve(name + '/package.json'));
    assert.equal(from('glob/package.json').version, '14.0.6', name);
    assert.ok(from('glob').globSync('app/*layout.tsx', { cwd: root }).includes('app/_layout.tsx'), name);
  }
  for (const name of ['@react-native/codegen', 'react-native', 'rimraf', 'test-exclude']) {
    const from = createRequire(require.resolve(name + '/package.json'));
    assert.equal(typeof from('glob'), 'function', name);
  }
});

test('router and animation packages resolve the reviewed semver release', () => {
  const { createRequire } = require('node:module');
  for (const name of ['expo-router', 'react-native-reanimated', 'react-native-worklets']) {
    const from = createRequire(require.resolve(name + '/package.json'));
    assert.equal(from('semver/package.json').version, '7.8.6', name);
    assert.ok(from('semver').satisfies('0.83.10', '^0.83.0'), name);
  }
});
