'use strict';
const http = require('node:http');

function probe(port = 3000, timeoutMs = 5000) {
  return new Promise((resolve) => {
    const request = http.get({
      hostname: '127.0.0.1', port, path: '/',
      headers: { Accept: 'text/html' }, agent: false,
    }, (response) => {
      const healthy = response.statusCode === 200 &&
        /^text\/html(?:;|$)/i.test(response.headers['content-type'] || '');
      response.destroy();
      finish(healthy);
    });
    const timer = setTimeout(() => {
      request.destroy();
      finish(false);
    }, timeoutMs);
    function finish(result) {
      clearTimeout(timer);
      resolve(result);
    }
    request.on('error', () => finish(false));
  });
}

if (require.main === module) {
  probe().then((healthy) => {
    if (!healthy) {
      console.error('Expo loopback web endpoint unavailable or not HTML');
      process.exitCode = 1;
    }
  });
}
module.exports = { probe };
