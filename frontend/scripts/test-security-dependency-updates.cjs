'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { createRequire } = require('node:module');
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
    ['glob', ['7.2.3', '13.0.5', '14.0.2', '14.0.5'], ['14.0.6']],
    ['domutils', ['1.0.0', '2.8.0', '3.2.2', '4.0.2'], ['4.1.2']],
    ['css-what', ['2.0.0', '6.2.2', '7.0.0', '8.0.0', '8.0.1'], ['8.1.0']],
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
  assert.equal(auditLock(lock).advisory_snapshot, '2026-12-27');
  assert.deepEqual(auditLock(lock).outstanding, []);
  assert.equal(snapshot.reviewed_on, '2026-12-11');
  const previous = require('./security/advisory-snapshot-20261218.json');
  const selectors = require('./security/advisory-snapshot-20261219.json');
  const current = require('./security/advisory-snapshot-20261227.json');
  assert.equal(current.reviewed_on, auditLock(lock).advisory_snapshot);
  const reviewed = { ...snapshot.reviewed_artifacts, ...previous.reviewed_artifacts, ...selectors.reviewed_artifacts, ...current.reviewed_artifacts };
  for (const [name, version] of [['glob', '14.0.7'], ['css-what', '8.1.1'], ['domutils', '4.1.3']]) {
    assert.deepEqual(auditLock(smallLock(name, [version])).outstanding, [name]);
  }
  for (const id of ['node-forge@1.4.5', 'minimatch@11.0.10', 'glob@14.0.6', 'css-what@8.1.0', 'domutils@4.1.2', 'semver@7.8.6', 'ws@6.2.7', 'ws@7.5.14', 'ws@8.23.0']) {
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

test('Expo and all native tooling resolve the single reviewed glob package', () => {
  assert.deepEqual(entries.filter(x => x.name === 'glob').map(x => x.version), ['14.0.6']);
  for (const name of ['@expo/cli', '@expo/config-plugins', '@expo/config',
    '@expo/fingerprint', '@expo/metro-config', '@react-native/codegen', 'react-native',
    'rimraf', 'test-exclude']) {
    const from = createRequire(require.resolve(name + '/package.json'));
    assert.equal(from('glob/package.json').version, '14.0.6', name);
    assert.ok(from('glob').sync('app/*layout.tsx', { cwd: root, posix: true }).includes('app/_layout.tsx'), name);
  }
});

test('React Native finds the SVG podspec and generates the registered component schemas', () => {
  const rn = path.dirname(require.resolve('react-native/package.json'));
  const { generateSchemaInfos } = require(path.join(rn, 'scripts/codegen/generate-artifacts-executor/generateSchemaInfos.js'));
  const libraryPath = path.dirname(require.resolve('react-native-svg/package.json'));
  const config = require('react-native-svg/package.json').codegenConfig;
  const [info] = generateSchemaInfos([{ libraryPath, config }]);
  assert.equal(info.supportedApplePlatforms.ios, true);
  for (const component of Object.keys(config.ios.componentProvider)) {
    assert.equal(info.schema.modules[component]?.type, 'Component', component);
  }
});

function sampleFiles(t, prefix, names) {
  const dir = fs.mkdtempSync(path.join(require('node:os').tmpdir(), prefix));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  for (const name of names) fs.writeFileSync(path.join(dir, name), 'fixture');
  return dir;
}

test('rooted glob ignores remain effective in literal brace directories', async t => {
  const cwd = sampleFiles(t, 'assets-{draft,final}-', ['scene.svg', 'private.svg']);
  const from = createRequire(require.resolve('@expo/cli/package.json'));
  const { glob, globSync } = from('glob');
  const opts = { cwd, root: cwd, ignore: '/private.svg' };
  assert.deepEqual(globSync('*.svg', opts), ['scene.svg']);
  assert.deepEqual(await glob('*.svg', opts), ['scene.svg']);
});

test('coverage tooling retains synchronous and asynchronous exclusions', async t => {
  const TestExclude = require('test-exclude');
  const cwd = sampleFiles(t, 'coverage-', ['app.js', 'app.test.js', 'README.md']);
  const files = new TestExclude({ cwd, extension: ['.js'], exclude: ['**/*.test.js'] });
  assert.deepEqual(files.globSync(), ['app.js']);
  assert.deepEqual(await files.glob(), ['app.js']);
});

test('rimraf callback and sync preserve brace expansion, literal preference and unmatched files', { timeout: 5000 }, async t => {
  const rimraf = require('rimraf');
  const remove = require('node:util').promisify(rimraf);
  const cwd = sampleFiles(t, 'cleanup-', ['{one,two}.js', 'one.js', 'two.js', 'temp.css', 'keep.txt']);
  const pattern = name => path.join(cwd, name).split(path.sep).join('/');
  await remove(pattern('{one,two}.js'));
  assert.deepEqual(fs.readdirSync(cwd).sort(), ['keep.txt', 'one.js', 'temp.css', 'two.js']);
  rimraf.sync(pattern('{one,two}.js'));
  await remove(pattern('*.css'));
  await remove(pattern('*.missing'));
  assert.deepEqual(fs.readdirSync(cwd), ['keep.txt']);
});

test('compatibility hook is idempotent and rejects changed consumer sources and bindings', t => {
  const cwd = sampleFiles(t, 'glob-adapter-', []);
  const hook = path.join(cwd, 'scripts/patch-node-modules.js');
  fs.mkdirSync(path.dirname(hook));
  fs.copyFileSync(path.join(__dirname, 'patch-node-modules.js'), hook);
  const run = () => spawnSync(process.execPath, [hook], { cwd, encoding: 'utf8', timeout: 5000 });
  const copy = module => {
    const dest = path.join(cwd, 'node_modules', module);
    fs.mkdirSync(path.dirname(dest), { recursive: true });
    fs.copyFileSync(require.resolve(module), dest);
    return dest;
  };
  const meta = copy('glob/package.json');
  for (const module of ['rimraf', 'test-exclude']) copy(module + '/package.json');
  const targets = [copy('rimraf/rimraf.js'), copy('test-exclude/index.js')];
  const current = run();
  assert.equal(current.status, 0, current.stderr);
  assert.match(current.stdout, /done: 0 patched/);
  for (const file of targets) {
    const source = fs.readFileSync(file);
    fs.appendFileSync(file, '\n// edited');
    const result = run();
    assert.notEqual(result.status, 0);
    assert.match(result.stderr, /glob adapter source changed/);
    assert.match(fs.readFileSync(file, 'utf8'), /edited$/);
    fs.writeFileSync(file, source);
  }
  fs.writeFileSync(meta, JSON.stringify({ name: 'glob', version: '7.2.3' }));
  const downgraded = run();
  assert.notEqual(downgraded.status, 0);
  assert.match(downgraded.stderr, /glob binding requires compatibility review/);
});

test('SVG selectors resolve through css-select and preserve class, attribute and pseudo behavior', () => {
  const svg = createRequire(require.resolve('react-native-svg/package.json'));
  const select = svg('css-select').default;
  const from = createRequire(svg.resolve('css-select'));
  assert.deepEqual(entries.filter(x => x.name === 'css-what').map(x => x.version), ['8.1.0']);
  assert.equal(from('css-what/package.json').version, '8.1.0');
  const { Element } = from('domhandler');
  const path1 = new Element('path', { class: 'tile', fill: '#fff' });
  const path2 = new Element('path', { class: 'tile disabled', fill: '#fff' });
  const group = new Element('g', { id: 'icons' }, [path1, path2]);
  path1.parent = path2.parent = group;
  path1.next = path2;
  path2.prev = path1;
  assert.deepEqual(select('g#icons > path.tile[fill="#fff"]:not(.disabled)', group), [path1]);
  assert.equal(manifest.resolutions['**/css-select/domutils'], '4.1.2');
  assert.deepEqual(entries.filter(x => x.name === 'domutils').map(x => x.version), ['4.1.2']);
  const { findOne, existsOne, removeSubsets } = from('domutils');
  assert.equal(findOne(node => node === path2, [group]), path2);
  assert.ok(existsOne(node => node === path1, [group]));
  assert.deepEqual(removeSubsets([path1, group, path2]), [group]);
  const { parse, stringify } = from('css-what');
  assert.throws(() => parse('.icon{display:block}'), /Unmatched selector/);
  const literal = String.raw`.icon\{hot\}`;
  assert.equal(stringify(parse(literal)), literal);
  const nested = ':is('.repeat(8192) + 'path' + ')'.repeat(8192);
  assert.equal(stringify(parse(nested)), nested);
});

test('router and animation packages resolve the reviewed semver release', () => {
  for (const name of ['expo-router', 'react-native-reanimated', 'react-native-worklets']) {
    const from = createRequire(require.resolve(name + '/package.json'));
    assert.equal(from('semver/package.json').version, '7.8.6', name);
    assert.ok(from('semver').satisfies('0.83.10', '^0.83.0'), name);
  }
});
