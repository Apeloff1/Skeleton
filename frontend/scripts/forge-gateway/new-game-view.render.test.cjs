'use strict';
// Server-render tests for the new-game flow component. Run: yarn test:forge-gateway
const test = require('node:test');
const assert = require('node:assert/strict');
const { h, load, render, text, attrs } = require('../skeleton-forge/harness.cjs');

const { NewGameView } = load('src/forgeGateway/NewGameView.tsx');
const { summarise } = load('src/forgeGateway/model.ts');
const noop = () => {};
const base = { brief: '', playtest: 'auto', onBriefChange: noop, onPlaytestChange: noop, onSubmit: noop, onReset: noop };

test('form: heading, labelled field, examples and an accessible radio group', () => {
  const html = render(h(NewGameView, { ...base, state: { kind: 'idle' } }));
  assert.match(html, /role="heading"[^>]*>New game</);
  assert.ok(attrs(html, 'aria-label').includes('Describe your game'));
  assert.match(html, /role="radiogroup"/);
  const radios = html.match(/role="radio"/g) || [];
  assert.equal(radios.length, 3);
  assert.equal((html.match(/aria-checked="true"/g) || []).length, 1);
  assert.ok(attrs(html, 'aria-label').some((label) => label.startsWith('If available.')));
  for (const label of ['Use the Platformer example', 'Use the Top-down shooter example', 'Use the Roguelike RPG example', 'Build game']) {
    assert.ok(attrs(html, 'aria-label').includes(label), label);
  }
  assert.match(text(html), /0 \/ 4000 characters/);
});

test('form: validation and server errors are alerts; unavailable server disables submit', () => {
  const invalid = render(h(NewGameView, { ...base, state: { kind: 'idle' }, validationError: 'Describe the game you want to build.' }));
  assert.match(invalid, /role="alert"[\s\S]*Describe the game you want to build\./);
  assert.match(invalid, /aria-invalid="true"/);
  const failed = render(h(NewGameView, { ...base, state: { kind: 'error', status: 429, retryable: true, message: 'Too many builds started.' } }));
  assert.match(failed, /data-testid="new-game-error"/);
  assert.match(text(failed), /Try again/);
  const off = render(h(NewGameView, { ...base, state: { kind: 'idle' }, unavailableReason: 'Game building is not configured on this server yet.' }));
  assert.match(off, /role="alert"[\s\S]*not configured/);
  assert.match(off, /aria-disabled="true"[^>]*aria-label="Build game"|aria-label="Build game"[^>]*aria-disabled="true"/);
});

test('tracking: progressbar exposes its value and a polite live status', () => {
  const summary = summarise({ execution_id: 'e', status: 'running', progress: 0.5, message: 'playtesting' });
  const html = render(h(NewGameView, { ...base, state: { kind: 'tracking', executionId: 'e', summary, transientError: null } }));
  assert.match(html, /role="progressbar"/);
  assert.match(html, /aria-valuenow="50"/);
  assert.match(html, /aria-live="polite"/);
  assert.match(text(html), /Building your game.*50% · playtesting/);
});

test('done: success shows proof and next steps; failure is an alert with recovery', () => {
  const ok = summarise({ execution_id: 'e', status: 'succeeded', result: { ok: true, spec: { title: 'Fox Roofs', genre: 'platformer' }, proof: 'CORE_LOOP_OK' } });
  const success = render(h(NewGameView, { ...base, onOpenBuilds: noop, state: { kind: 'done', executionId: 'e', summary: ok, view: {} } }));
  assert.match(text(success), /Fox Roofs is ready.*Genre: platformer.*Proof: CORE_LOOP_OK/);
  assert.ok(attrs(success, 'aria-label').includes('Open my builds'));
  const bad = summarise({ execution_id: 'e', status: 'failed', error: 'deadline exceeded' });
  const failure = render(h(NewGameView, { ...base, state: { kind: 'done', executionId: 'e', summary: bad, view: {} } }));
  assert.match(failure, /role="alert"[\s\S]*deadline exceeded/);
  assert.ok(attrs(failure, 'aria-label').includes('Edit and try again'));
});

test('source receipt exposes the exact local action and reports an unavailable or failed export', () => {
  const summary = summarise({ execution_id: 'exec-1', status: 'succeeded', result: { ok: true } });
  const state = { kind: 'done', executionId: 'exec-1', summary, view: {} };
  const done = render(h(NewGameView, { ...base, state, download: { onExport: noop, exportError: 'Checksum failed' } }));
  assert.match(text(done), /Build receipt · exec-1/);
  assert.match(text(done), /project.godot/);
  assert.ok(attrs(done, 'aria-label').includes('Save or share Godot ZIP'));
  assert.match(done, /role="alert"[\s\S]*Checksum failed/);
  const absent = render(h(NewGameView, { ...base, state }));
  assert.doesNotMatch(absent, /new-game-source-download/);
  assert.match(text(absent), /Source unavailable/);
  assert.equal(summarise({ status: 'succeeded', result: {} }).phase, 'failed');
});

test('lost observation of an admitted execution can only check its original status or leave', () => {
  const state = { kind: 'error', executionId: 'exec-7', status: 502, message: 'Receipt unavailable', retryable: true };
  const html = render(h(NewGameView, { ...base, state, onCheckBuild: noop, onOpenBuilds: noop }));
  assert.match(text(html), /exec-7.*Receipt unavailable/);
  assert.ok(attrs(html, 'aria-label').includes('Check original build'));
  assert.doesNotMatch(html, /new-game-submit|Build game/);
});

test('operator Godot controls suppress export for a sealed direct call or failed build', () => {
  const Report = load('src/forgeOperator/components/RunReportPanel.tsx').default;
  const payload = { succeeded: true, source_export: { status: 'ready', file_count: 3, manifest_sha256: 'c'.repeat(64) } };
  const props = { payload, request: { target: 'godot', include_files: true }, download: { onExport: noop } };
  const valid = render(h(Report, props));
  assert.match(valid, /operator-godot-download/);
  assert.match(text(valid), /Godot source ZIP · 3 files/);
  assert.doesNotMatch(render(h(Report, { ...props, sealAttached: true })), /operator-godot-download/);
  assert.doesNotMatch(render(h(Report, { ...props, payload: { ...payload, succeeded: false } })), /operator-godot-download/);
});

test('blueprints report data verification without claiming Godot script checks', () => {
  const Report = load('src/forgeOperator/components/RunReportPanel.tsx').default;
  for (const target of ['json', 'yaml']) {
    const request = { target, playtest: 'off', include_files: true };
    const path = 'blueprint.' + target;
    const payload = { succeeded: true, files: { [path]: '{}' }, structured_export: { target, path, bytes: 2, sha256: 'a'.repeat(64) } };
    const result = render(h(Report, { payload, request }));
    assert.match(result, /operator-report-data/);
    assert.match(text(result), /Review the blueprint/);
    assert.doesNotMatch(result, /operator-report-playtest|GDScript|operator-godot-download/);
  }
});

test('successful downloads lead with play instructions and keep every reported limitation visible', () => {
  const summary = summarise({ status: 'succeeded', result: { ok: true, stubbed: ['Original sprites', 'Audio'] } });
  const state = { kind: 'done', executionId: 'exec-2', summary, view: {} };
  const copy = text(render(h(NewGameView, { ...base, state, download: { onExport: noop } })));
  assert.match(copy, /No engine playtest.*Play on your computer.*project.godot.*F5.*Build details.*exec-2.*Original sprites.*Audio/);
});
