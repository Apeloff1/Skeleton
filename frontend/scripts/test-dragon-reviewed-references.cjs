'use strict';
// Exercise the production client using the app's normal TypeScript test harness.
// The transport is local. Both reference digests are calculated over real bytes.
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const { test } = require('node:test');
const { load } = require('./app-foundation/harness.cjs');

const hash = value => createHash('sha256').update(value, 'utf8').digest('hex');
const errors = load('src/product/chatErrors.ts');
const protocol = error => error instanceof errors.ChatClientError && error.kind === 'protocol' && !error.retryable;

function fixture() {
  const source = {
    schema_version: 'skeleton.dragon.crawler_reference.v2', source_use_version: 0,
    consent_id: 'offline-review', request_digest: hash('request'), session_id: 'review-run',
    source_digest: hash('captured'), source_id: hash('source'),
  };
  const exact_quote = '🪁 Windcatchers rise above the windcatchers on the terrace.';
  const statement = 'A marker can communicate wind direction to the player.';
  const source_url = 'https://example.com/build';
  const text = statement + '\nExact source quotation: ' + exact_quote;
  const candidate_id = hash('proposal');
  const pin = {
    schema_version: 'skeleton.dragon.reviewed_reference.v1', candidate_id, review_id: hash('decision'),
    source_id: 'crawler-review:' + candidate_id, revision_digest: hash('revision'),
    note_id: 'note-' + candidate_id, content_digest: hash(text), crawler_reference: source,
  };
  const identity = { note_id: pin.note_id, revision_digest: pin.revision_digest };
  const now = new Date().toISOString();
  const valid_until = new Date(Date.now() + 3600000).toISOString();
  const knowledge = { ...identity, source_id: pin.source_id, source_text_digest: hash('document'), revision: 0 };
  const passage = { statement, exact_quote, mechanic: 'movement', source_url };
  const start = 36;
  const citation = {
    ...knowledge, ...passage, start, end: start + Array.from(exact_quote).length, source_title: 'Game design',
    observed_at: now, license_id: 'local-original-01',
  };
  const reference = {
    ...passage, valid_until, text, review_pin: pin, citation, source_ref: source, source_pin: source,
    classification: 'human_reviewed_design_reference', truth_verified: false, training_allowed: false,
    reference_id: hash(JSON.stringify(identity)), content_digest: pin.content_digest,
  };
  const found = {
    schema_version: 'skeleton.dragon.reviewed_references.v1',
    references: [reference], evidence_refs: [pin], requires_human_decision: true, training_allowed: false,
  };
  const candidate = {
    ...passage, source_ref: source, source_id: source.source_id, session_id: source.session_id,
    source_digest: source.source_digest, knowledge, candidate_id, title: citation.source_title,
    start, end: citation.end, valid_until, version: 2, state: 'approved', created_at: now,
    current_source_usable: true, current_source_error: null,
    review: {
      candidate_id, review_id: pin.review_id, rationale: 'Original fixture.', decision: 'approve_design_reference',
      reviewed_at: now, training_allowed: false, rights_reference: citation.license_id,
    },
  };
  // Serializing breaks aliasing across nested copies of the issued pins.
  return JSON.parse(JSON.stringify({ found, reopened: { candidate } }));
}

function client(state = fixture()) {
  const auth = { epoch: 1, token: 'source-reviewer' };
  const calls = [];
  const api = { get: async (url, options) => {
    calls.push(url);
    assert.equal(options.retries, 0);
    assert.equal(options.headers.Authorization, 'Bearer source-reviewer');
    await state.beforeResponse?.();
    const data = url.includes('/hoag-archive?') ? {
      schema: 'skeleton.dragon.hoag-archive-federation.v1', wiki_state: 'available',
      wiki_reviewed: state.found, archive_route: ['memory','editor','wiki'], archive_candidates: {},
      source_review_required: true, history_only: true, automatic_promotion: false, training_allowed: false,
    } : url.includes('/candidates/') ? state.reopened : state.found;
    return { ok: true, status: 200, data };
  }, post: async (url, body, options) => {
    calls.push({ url, body });
    assert.equal(options.retries, 0);
    assert.equal(options.headers.Authorization, 'Bearer source-reviewer');
    await state.beforeResponse?.();
    return { ok: true, status: 200, data: {
      schema_version: 'skeleton.dragon.creator_citation.v1', candidate: state.reopened.candidate,
      truth_verified: false, training_allowed: false, network_executed: false, ...state.overrides,
    } };
  } };
  const dragon = load('src/product/dragonKnowledgeClient.ts', {
    '../utils/apiClient': api, './chatErrors': errors,
    '../auth/gameforgeAuth': {
      getAuthToken: () => auth.token, getAuthEpoch: () => auth.epoch,
      authHeaders: () => ({ Authorization: 'Bearer ' + auth.token }),
    },
    'expo-crypto': {
      CryptoDigestAlgorithm: { SHA256: 'sha256' },
      digestStringAsync: async (algorithm, text) => {
        assert.equal(algorithm, 'sha256');
        await state.beforeDigest?.();
        return hash(text);
      },
    },
    './crawlerClient': { validateDeepArchiveSearch: row => row },
  });
  return { ...dragon, auth, calls, state };
}

test('a Unicode quote can be searched, reopened against current authority, and inspected without mutation', async () => {
  const c = client();
  const { references: [ref] } = await c.searchDragonReferences('  Windcatchers & terrace  ');
  const candidate = await c.reopenDragonReference(ref);
  assert.deepEqual(candidate, c.state.reopened.candidate);
  assert.equal(ref.citation.end - ref.citation.start, Array.from(candidate.exact_quote).length);
  assert.equal(ref.exact_quote.length, 1 + Array.from(candidate.exact_quote).length);
  assert.deepEqual(c.calls, [
    '/api/dragon-academy/knowledge/search?q=Windcatchers%20%26%20terrace&limit=8',
    '/api/dragon-academy/knowledge/candidates/' + candidate.candidate_id,
  ]);
  const wiki = await c.searchHoagHistory('Windcatchers');
  assert.deepEqual(wiki.wiki_reviewed.references, [ref]);
});

test('direct search and Hoag refuse inconsistent evidence, span, revision, permission and content', async () => {
  for (const change of [
    data => { data.evidence_refs.pop(); },
    data => { data.references.push(data.references[0]); data.evidence_refs.push(data.evidence_refs[0]); },
    data => { data.evidence_refs[0].review_id = hash('different'); },
    data => { data.references[0].review_pin.revision_digest = hash('different'); },
    data => { data.references[0].source_pin.source_use_version++; },
    data => { data.references[0].citation.start++; },
    data => { data.references[0].citation.exact_quote = 'unreviewed'; },
    data => { data.references[0].citation.source_url = 'https://example.com/different'; },
    data => { data.references[0].reference_id = hash('other'); },
    data => { data.references[0].training_allowed = true; },
    data => { data.references[0].valid_until = new Date(0).toISOString(); },
    data => {
      const row = data.references[0];
      row.statement = row.citation.statement = 'Changed text';
      row.text = row.statement + '\nExact source quotation: ' + row.exact_quote;
    },
  ]) {
    const c = client();
    change(c.state.found);
    await assert.rejects(c.searchDragonReferences('text'), protocol, String(change));
    await assert.rejects(c.searchHoagHistory('text'), protocol, String(change));
  }
});

test('a withdrawn, altered, or superseded record cannot reopen from an older search', async () => {
  for (const change of [
    row => { row.current_source_usable = false; },
    row => { row.current_source_error = 'dragon_source_unavailable'; },
    row => { row.valid_until = new Date(0).toISOString(); },
    row => { row.state = 'rejected'; },
    row => { row.source_ref.source_use_version++; },
    row => { row.review.rights_reference = 'another-license'; },
    row => { row.review.review_id = hash('other'); },
    row => { row.knowledge.revision++; },
    row => { row.knowledge.source_text_digest = hash('updated'); },
    row => { row.exact_quote = 'x' + row.exact_quote.slice(1); },
    row => { row.start++; row.end++; },
  ]) {
    const c = client();
    const ref = (await c.searchDragonReferences('terrace')).references[0];
    change(c.state.reopened.candidate);
    await assert.rejects(c.reopenDragonReference(ref), protocol, String(change));
  }
});

test('an edit, cancellation, or account switch during transport or hashing discards late results', async () => {
  for (const phase of ['beforeResponse', 'beforeDigest']) {
    for (const action of ['cancel', 'switch']) {
      const c = client();
      const control = new AbortController();
      c.state[phase] = () => { if (action === 'cancel') control.abort(); else c.auth.epoch++; };
      await assert.rejects(c.searchDragonReferences('old search', control.signal), error =>
        error instanceof errors.ChatClientError && !error.retryable && ['authorization','protocol'].includes(error.kind));
    }
  }
});

test('query bounds reject locally and an empty page does not preserve previous matches', async () => {
  const c = client();
  for (const q of ['  ', 'a'.repeat(301)]) await assert.rejects(c.searchDragonReferences(q), { kind: 'validation' });
  assert.equal(c.calls.length, 0);
  c.state.found.references = [];
  c.state.found.evidence_refs = [];
  assert.deepEqual((await c.searchDragonReferences('no results')).references, []);
});

test('a creator saves four metadata fields and checks the exact design revision without sending the URL', async () => {
  const c = client();
  const { references: [ref] } = await c.searchDragonReferences('movement');
  const saved = c.dragonCreatorCitation(ref);
  const { source_id, revision_digest } = ref.review_pin;
  assert.deepEqual(saved, { source_id, revision_digest, title: ref.citation.source_title, url: ref.source_url });
  assert.deepEqual(await c.resolveDragonCitation(saved, undefined, ref), c.state.reopened.candidate);
  assert.deepEqual(await c.resolveDragonCitation(JSON.parse(JSON.stringify(saved))), c.state.reopened.candidate);
  assert.deepEqual(c.calls.slice(1), Array(2).fill({
    url: '/api/dragon-academy/knowledge/citations/resolve', body: { source_id, revision_digest },
  }));
  const project = load('src/product/dragonCreatorProject.ts');
  assert.equal(project.validCreatorCitations([saved]), true);
  for (const key of ['approved', 'review', 'statement', 'exact_quote', 'training_allowed', 'source_ref']) {
    assert.equal(project.validCreatorCitations([{ ...saved, [key]: true }]), false);
  }
  assert.equal(project.validCreatorCitations(Array(33).fill(saved)), false);
});

test('creator citations bound Unicode titles and reject changed or fabricated metadata and permissions', async () => {
  const c = client();
  const ref = c.state.found.references[0];
  ref.citation.source_title = c.state.reopened.candidate.title = '🌿'.repeat(300);
  const saved = c.dragonCreatorCitation(ref);
  assert.equal(saved.title, '🌿'.repeat(199) + '…');
  await c.resolveDragonCitation(saved, undefined, ref);
  for (const fields of [
    { title: 'other' }, { url: 'https://example.com/other' },
    { source_id: 'crawler-review:' + hash('other') }, { revision_digest: hash('other') },
  ]) await assert.rejects(c.resolveDragonCitation({ ...saved, ...fields }), protocol);
  for (const overrides of [
    { schema_version: 'other' }, { truth_verified: true }, { training_allowed: true }, { network_executed: true },
  ]) {
    c.state.overrides = overrides;
    await assert.rejects(c.resolveDragonCitation(saved), protocol);
  }
  c.state.overrides = {};
  c.state.reopened.candidate.review.review_id = hash('new decision');
  await assert.rejects(c.resolveDragonCitation(saved, undefined, ref), protocol);
  c.state.reopened.candidate.current_source_usable = false;
  await assert.rejects(c.resolveDragonCitation(saved), protocol);
});

test('manual citations never trigger a lookup and interrupted checks cannot cross accounts or drafts', async () => {
  const c = client();
  const saved = c.dragonCreatorCitation(c.state.found.references[0]);
  await assert.rejects(c.resolveDragonCitation({ ...saved, source_id: 'manual' }), { kind: 'validation' });
  await assert.rejects(c.resolveDragonCitation({ ...saved, revision_digest: 'bad' }), { kind: 'validation' });
  assert.equal(c.calls.length, 0);
  const control = new AbortController();
  c.state.beforeResponse = () => control.abort();
  await assert.rejects(c.resolveDragonCitation(saved, control.signal), { kind: 'authorization' });
  c.state.beforeResponse = () => { c.auth.epoch++; };
  await assert.rejects(c.resolveDragonCitation(saved), { kind: 'authorization' });
});

test('a note year absent from the quotation triggers a check without changing the citation', async () => {
  const c = client();
  const row = c.state.found.references[0];
  row.statement = row.citation.statement = 'The 2022 and 2024 revisions improved the indicator in 2022.';
  row.text = row.statement + '\nExact source quotation: ' + row.exact_quote;
  row.content_digest = row.review_pin.content_digest = c.state.found.evidence_refs[0].content_digest = hash(row.text);
  row.review_context = { related: [], reasons: [], statement_only_years: [2022, 2024] };
  const { references: [hit] } = await c.searchDragonReferences('marker');
  assert.match(c.dragonReviewAdvice(hit), /2022, 2024/);
  assert.deepEqual(hit.review_pin, c.state.found.evidence_refs[0]);
  assert.equal(hit.training_allowed, false);
  row.review_context.statement_only_years = [];
  await assert.rejects(c.searchDragonReferences('marker'), protocol);
});

test('review advice refuses foreign references, executable labels or unsupported year claims', async () => {
  for (const value of [
    { related: [hash('foreign')], reasons: ['canonical_origin'], statement_only_years: [] },
    { related: [], reasons: ['download external file'], statement_only_years: [] },
    { related: [], reasons: [], statement_only_years: [2026] },
    { related: [], reasons: [], statement_only_years: [], training_allowed: true },
  ]) {
    const c = client();
    c.state.found.references[0].review_context = value;
    await assert.rejects(c.searchDragonReferences('marker'), protocol);
    await assert.rejects(c.searchHoagHistory('marker'), protocol);
  }
});

test('related citations must be on this page and point back to each other', async () => {
  const c = client();
  const row = c.state.found.references[0];
  const other = structuredClone(row);
  const pin = other.review_pin;
  pin.candidate_id = hash('different proposal');
  pin.source_id = 'crawler-review:' + pin.candidate_id;
  pin.note_id = 'note-' + pin.candidate_id;
  other.citation.source_id = pin.source_id;
  other.citation.note_id = pin.note_id;
  other.reference_id = hash(JSON.stringify({ note_id: pin.note_id, revision_digest: pin.revision_digest }));
  row.review_context = { related: [other.reference_id], reasons: ['shared_lineage'], statement_only_years: [] };
  other.review_context = { related: [row.reference_id], reasons: ['shared_lineage'], statement_only_years: [] };
  c.state.found.references.push(other);
  c.state.found.evidence_refs.push(pin);
  const { references } = await c.searchDragonReferences('wind');
  assert.match(c.dragonReviewAdvice(references[0]), /1 other result.*repeated quotation/);
  delete other.review_context;
  await assert.rejects(c.searchDragonReferences('wind'), protocol);
});
