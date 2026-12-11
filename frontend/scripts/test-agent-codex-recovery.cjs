const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../app/agentCodex.tsx'),'utf8');
test('both requests reject HTTP errors and pass cancellation signals',()=>{
  assert.equal((source.match(/if \(!r\.ok\)/g)||[]).length,2);
  assert.equal((source.match(/signal: request\.signal/g)||[]).length,2);
});
test('closing and unmounting cancel outstanding row requests',()=>{
  assert.match(source,/return \(\) => \{ collectionRequest\.current\?\.abort\(\); rowRequest\.current\?\.abort\(\)/);
  assert.match(source,/if \(activeSlug\) \{ rowRequest\.current\?\.abort\(\)/);
});
test('failure is distinct from empty results and retry uses submitted query',()=>{
  assert.match(source,/collectionError \? \(/);
  assert.match(source,/rowError \? \(/);
  assert.match(source,/openCollection\(activeSlug, submittedQuery\.current\)/);
});
test('legacy filtering is explicitly limited to fetched rows',()=>{
  assert.match(source,/Filter first 30 rows/);
  assert.match(source,/arr\.filter\(row => JSON\.stringify\(row\)\.toLowerCase\(\)\.includes\(needle\)\)/);
});
