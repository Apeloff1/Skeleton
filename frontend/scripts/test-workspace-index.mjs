import assert from 'node:assert/strict';
import test from 'node:test';
import { INSTALLED_SURFACES } from '../src/product/surfaceAtlas.ts';
import { PRODUCT_CAPABILITIES, actionById } from '../src/product/productCatalog.ts';
import { MAIN_DESKS, WORKSPACE_TOOLS, findTools } from '../src/product/workspaceIndex.ts';
import { ROUTE_REGISTRY } from '../src/utils/routeRegistry.ts';

const all = { pinned: [], hidden: [], collab: true, audit: true };
const urls = new Set(WORKSPACE_TOOLS.map(item => item.href));
const reserved = ['/', '/operation', '/capability', '/gate/[stage]'];

test('each installed page has one registered path and independent pin identity', () => {
  const pages = INSTALLED_SURFACES.map(item => item.href);
  assert.deepEqual(ROUTE_REGISTRY.map(item => item.path).sort(), [...pages, '/gate/[stage]'].sort());
  assert.equal(new Set(WORKSPACE_TOOLS.map(row => row.id)).size, WORKSPACE_TOOLS.length);
  assert.equal(urls.size, WORKSPACE_TOOLS.length);
  for (const path of pages) assert.equal(urls.has(path), !reserved.includes(path), path);
  for (const { href, title } of MAIN_DESKS) {
    assert.ok(findTools(title, all).some(row => row.href === href.split('?')[0]), title);
  }
});

test('only concrete capability and action review links extend the static routes', () => {
  const links = INSTALLED_SURFACES.map(row => row.href).filter(path => !reserved.includes(path));
  for (const cap of PRODUCT_CAPABILITIES) {
    links.push(cap.href);
    for (const action of cap.actions) {
      if (!action.operation) continue;
      const href = '/operation?' + new URLSearchParams({ capability: cap.id, action: action.id });
      const row = WORKSPACE_TOOLS.find(tool => tool.href === href);
      assert.equal(row?.group, 'Review action', href);
      assert.equal(actionById(cap.id, action.id), action);
      assert.ok(findTools(action.operation, all).includes(row), action.operation);
      links.push(href);
    }
  }
  assert.deepEqual(urls, new Set(links));
  for (const q of ['http://outside.invalid/payload', '!!!', '🐢', '~'.repeat(180) + 'forge']) {
    assert.deepEqual(findTools(q, all), []);
  }
});

test('disabled, hidden and pinned results respect visibility first', () => {
  const disabled = { ...all, collab: false, audit: false };
  for (const path of ['/collab', '/collaboration', '/audit-routes']) {
    const item = WORKSPACE_TOOLS.find(v => v.href === path);
    assert.ok(item, path);
    assert.equal(findTools('', { ...all, pinned: [item.id] })[0], item);
    assert.ok(!findTools(item.title, { ...disabled, pinned: [item.id] }).includes(item));
  }
  const item = WORKSPACE_TOOLS.find(v => v.href === '/dragon-research');
  assert.equal(findTools(' DRÁGON   Research ', all)[0], item);
  assert.ok(!findTools('dragon', { ...all, hidden: [item.id], pinned: [item.id] }).includes(item));
  assert.equal(findTools('', all).length, WORKSPACE_TOOLS.length);
});
