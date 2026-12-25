'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const { probe } = require('./container-web-health.cjs');

test('web probe detects failure, timeout and recovery without backend', async () => {
  let mode = 'healthy';
  const server = http.createServer((req, res) => {
    if (mode === 'stall') return;
    res.writeHead(mode === 'error' ? 503 : mode === 'redirect' ? 302 : 200,
      { 'Content-Type': mode === 'json' ? 'application/json' : 'text/html; charset=utf-8' });
    res.end('test');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const port = server.address().port;
  try {
    assert.equal(await probe(port), true);
    for (const failure of ['error', 'redirect', 'json', 'stall']) {
      mode = failure;
      assert.equal(await probe(port, 100), false, failure);
    }
    mode = 'healthy';
    assert.equal(await probe(port), true);
  } finally {
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  }
  assert.equal(await probe(port), false);
});
