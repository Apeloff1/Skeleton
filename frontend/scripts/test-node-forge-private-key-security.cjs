'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const forge = require('node-forge');

// Synthetic test-only key: no private application or signing identity is used.
const keys = forge.pki.rsa.generateKeyPair({ bits: 512, workers: 0 });
const original = () => forge.pki.privateKeyToAsn1(keys.privateKey);
const clone = value => forge.asn1.fromDer(forge.asn1.toDer(value).getBytes());
const pem = value => forge.pem.encode({ type: 'RSA PRIVATE KEY', body: forge.asn1.toDer(value).getBytes() });

test('ordinary two-prime keys round-trip and still sign and verify correctly', () => {
  const key = forge.pki.privateKeyFromPem(pem(original()));
  const md = forge.md.sha256.create(); md.update('synthetic RSA compatibility probe', 'utf8');
  const signature = key.sign(md);
  const check = forge.md.sha256.create(); check.update('synthetic RSA compatibility probe', 'utf8');
  assert.equal(keys.publicKey.verify(check.digest().getBytes(), signature), true);
  assert.equal(key.n.compareTo(keys.privateKey.n), 0);
});

test('multi-prime, invalid-version and unexpected extra private-key fields fail before use', () => {
  const cases = [];
  for (const version of ['\x01', '\x02', '\xff', '']) {
    const value = clone(original()); value.value[0].value = version; cases.push(value);
  }
  const extra = clone(original());
  extra.value.push(forge.asn1.create(forge.asn1.Class.UNIVERSAL, forge.asn1.Type.SEQUENCE, true, []));
  cases.push(extra);
  const multiPrime = clone(extra); multiPrime.value[0].value = '\x01'; cases.push(multiPrime);
  for (const value of cases) {
    assert.throws(() => forge.pki.privateKeyFromAsn1(value), /Only two-prime RSAPrivateKey version 0 is supported/);
    assert.throws(() => forge.pki.privateKeyFromPem(pem(value)), /Only two-prime RSAPrivateKey version 0 is supported/);
  }
});

test('invalid public exponents fail before public-key operations', () => {
  for (const value of ['0', '1', '2', '4']) {
    const key = forge.pki.setRsaPublicKey(keys.publicKey.n, new forge.jsbn.BigInteger(value, 10));
    assert.throws(() => key.encrypt('probe'), /Invalid RSA public key/);
  }
});
