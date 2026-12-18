'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { verifyReviewedForgeRsa, EXPECTED_VERSION } = require('./node-forge-rsa-custody.cjs');

// Exercise the production install hook with real, independently pinned RSA
// bytes. The hook may observe them, but must never rewrite cryptographic code.
const script = fs.readFileSync(path.join(__dirname, 'patch-node-modules.js'), 'utf8');
const body = script.slice(script.indexOf('function patchNodeForgeNestedDigestAlgorithm()'),
  script.indexOf('function patchSprintfFormatBounds()'));
const canonical = fs.readFileSync(path.join(__dirname, '../node_modules/node-forge/lib/rsa.js'), 'utf8');
function fixture(version = EXPECTED_VERSION, source = canonical) {
  let writes = 0;
  const sandbox = {
    ROOT: '/fixture', path, skipped: 0,
    fs: {
      existsSync: () => true,
      readFileSync: file => file.endsWith('package.json') ? JSON.stringify({ version }) : source,
      writeFileSync: () => { writes++; throw new Error('RSA rewrite forbidden'); },
    },
    require: name => {
      assert.equal(name, './node-forge-rsa-custody.cjs');
      return { verifyReviewedForgeRsa };
    },
    console: { log() {} },
  };
  vm.createContext(sandbox);
  vm.runInContext(body, sandbox);
  return { run: () => vm.runInContext('patchNodeForgeNestedDigestAlgorithm()', sandbox),
    observations: () => ({ writes, skipped: sandbox.skipped }) };
}
test('the reviewed upstream parser remains unchanged across repeated install hooks', () => {
  const target = fixture();
  target.run(); target.run();
  assert.deepEqual(target.observations(), { writes: 0, skipped: 2 });
});
for (const version of ['1.4.0', '1.4.1', '1.4.2', '1.4.3', '1.4.4', '1.4.6', '1.5.0']) {
  test('unqualified node-forge ' + version + ' fails before any rewrite', () => {
    const target = fixture(version);
    assert.throws(target.run, /unreviewed/);
    assert.deepEqual(target.observations(), { writes: 0, skipped: 0 });
  });
}
test('changed, downgraded, mixed or truncated RSA implementation is never patched', () => {
  for (const source of [
    canonical + '\n// unexpected code',
    canonical.slice(0, -30),
    canonical.replace("capture.privateKeyVersion !== '\\x00'", 'false'),
    canonical + '\n// obj.value[0].value.length !== 2',
  ]) {
    const target = fixture(EXPECTED_VERSION, source);
    assert.throws(target.run, /source differs/);
    assert.deepEqual(target.observations(), { writes: 0, skipped: 0 });
  }
});
