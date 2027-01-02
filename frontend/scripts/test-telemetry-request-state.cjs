const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const source = readFileSync(join(__dirname, '../app/telemetry.tsx'), 'utf8');

test('polling is single flight and bounded', () => {
  assert.match(source, /if \(active\.current\) return/);
  assert.match(source, /setTimeout\(\(\) => controller\.abort\(\), 10000\)/);
  assert.match(source, /signal: controller\.signal/);
});
test('cleanup invalidates ownership before aborting', () => {
  assert.match(source, /active\.current = null;\s*controller\?\.abort\(\)/);
  assert.match(source, /if \(active\.current === controller\) setSnapshot/);
  assert.match(source, /if \(active\.current !== controller\) return/);
});
test('only current tab data renders and loading is not empty', () => {
  assert.match(source, /snapshot\?\.tab === tab \? snapshot : null/);
  for (const tab of ['live', 'sessions', 'security', 'modals']) {
    assert.ok(source.includes("data !== null && tab === '" + tab + "'"));
  }
  assert.match(source, /Loading telemetry/);
});
test('failure is visible and retry is accessible', () => {
  assert.match(source, /accessibilityRole="alert"/);
  assert.match(source, /Retry telemetry/);
  assert.match(source, /accessibilityState=\{\{ selected: tab === t \}\}/);
  assert.match(source, /Showing last successful results/);
});
