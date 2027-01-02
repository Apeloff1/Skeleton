import { CryptoDigestAlgorithm, digestStringAsync } from 'expo-crypto';
import api, { type ApiResult } from '../utils/apiClient';
import { authHeaders, getAuthToken, getAuthEpoch } from '../auth/gameforgeAuth';
import { ChatClientError, chatApiError } from './chatErrors';
import { crawlRequestKey,validateDeepArchiveSearch,type DeepArchiveSearch } from './crawlerClient';
import type { CreatorCitation } from './dragonCreatorProject';

export type DragonMechanic = { id: string; label: string; practice_supported: boolean };
export type DragonKnowledgeReadiness = {
  schema_version: string; configured: boolean; available: boolean;
  checks: { practice_storage: { available: boolean; code: string }; knowledge_storage: { available: boolean; code: string } };
  actions: { code: string; message: string }[]; limits: Record<string, number | string>;
  capabilities: { source_review: boolean; measured_local_practice: boolean; automatic_promotion: false; training_rights: false };
  mechanics: DragonMechanic[];
};
type DragonCrawlerReferenceIdentity = { session_id: string; source_id: string; source_digest: string; request_digest: string; consent_id: string };
export type DragonCrawlerReference = DragonCrawlerReferenceIdentity & (
  { schema_version: 'skeleton.dragon.crawler_reference.v1' }
  | { schema_version: 'skeleton.dragon.crawler_reference.v2'; source_use_version: number }
);
export type DragonKnowledgeCandidate = {
  candidate_id: string; version: number; state: 'pending_review' | 'approved' | 'rejected';
  session_id: string; source_id: string; source_ref: DragonCrawlerReference; source_digest: string; source_url: string; title: string;
  start: number; end: number; exact_quote: string; statement: string; mechanic: string; valid_until: string; created_at: string; current_source_usable?: boolean; current_source_error?: string | null;
  review: null | { review_id: string; decision: 'approve_design_reference' | 'reject'; rationale: string; reviewed_at: string; reviewer_id: string; rights_reference?: string | null; training_allowed: false };
  prepared_review?: null | { review_id: string; decision: 'approve_design_reference' | 'reject'; rationale: string; rights_reference?: string | null; reviewed_at: string; training_allowed: false };
  knowledge: null | { source_id: string; revision: number; revision_digest: string; note_id: string; source_text_digest: string };
};
export type DragonPracticeReceipt = {
  practice_id: string; status: string; steps: number; return?: number; reward_components?: Record<string, number>; error_code?: string | null;
  trace_digest: string; runtime_kind: string; lesson: unknown; preview?: Record<string, unknown> | null;
};
export type DragonCandidateDraft = { session_id: string; source_id: string; start: number; end: number; statement: string; mechanic: string; idempotency_key: string };
const ROOT = '/api/dragon-academy';
const SHA = /^[a-f0-9]{64}$/;
const IDENTIFIER = /^[A-Za-z0-9:_-]{1,128}$/;
function invalid(message: string): never { throw new ChatClientError(message, { kind: 'protocol', retryable: false }); }
function id(value: string) { if (!IDENTIFIER.test(value)) invalid('The Dragon evidence identity is invalid.'); return encodeURIComponent(value); }
function int(value: unknown, min = 0, max = Number.MAX_SAFE_INTEGER) { return Number.isSafeInteger(value) && Number(value) >= min && Number(value) <= max; }
function crawlerReference(value: unknown): value is DragonCrawlerReference {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const ref = value as Record<string, unknown>;
  const v2 = ref.schema_version === 'skeleton.dragon.crawler_reference.v2';
  const fields = ['schema_version', 'session_id', 'source_id', 'source_digest', 'request_digest', 'consent_id', ...(v2 ? ['source_use_version'] : [])];
  return (v2 || ref.schema_version === 'skeleton.dragon.crawler_reference.v1')
    && Object.keys(ref).length === fields.length && fields.every(field => Object.prototype.hasOwnProperty.call(ref, field))
    && typeof ref.session_id === 'string' && IDENTIFIER.test(ref.session_id)
    && typeof ref.source_id === 'string' && SHA.test(ref.source_id)
    && typeof ref.source_digest === 'string' && SHA.test(ref.source_digest)
    && typeof ref.request_digest === 'string' && SHA.test(ref.request_digest)
    && typeof ref.consent_id === 'string' && ref.consent_id.length > 0 && ref.consent_id.length <= 128
    && (!v2 || int(ref.source_use_version, 0, 2147483647));
}
async function request<T>(method: 'get' | 'post', path: string, body: unknown, signal?: AbortSignal, key?: string): Promise<T> {
  const token = getAuthToken();
  const epoch = getAuthEpoch();
  if (body && new TextEncoder().encode(JSON.stringify(body)).byteLength > 16384) throw new ChatClientError('The review request exceeds its bounded size.', { kind: 'validation' });
  const options = { headers: authHeaders(), signal, retries: 0, timeoutMs: 65000, idempotencyKey: key };
  const result: ApiResult<T> = await (method === 'get' ? api.get<T>(ROOT + path, options) : api.post<T>(ROOT + path, body, options));
  if (signal?.aborted || epoch !== getAuthEpoch() || token !== getAuthToken()) throw new ChatClientError('Your account changed or the Dragon request was detached.', { kind: 'authorization', retryable: false });
  if (!result.ok || result.data === null) throw chatApiError(result, 'The Dragon evidence operation could not be confirmed.');
  if (new TextEncoder().encode(JSON.stringify(result.data)).byteLength > 2 * 1024 * 1024) invalid('The Dragon evidence response exceeds its bound.');
  return result.data;
}
function candidate(value: DragonKnowledgeCandidate, expected?: string) {
  if (!value || !IDENTIFIER.test(value.candidate_id) || expected && value.candidate_id !== expected || !int(value.version, 1)
    || !['pending_review', 'approved', 'rejected'].includes(value.state) || !IDENTIFIER.test(value.session_id) || !IDENTIFIER.test(value.source_id)
    || !SHA.test(value.source_digest) || !crawlerReference(value.source_ref)
    || value.source_ref.session_id !== value.session_id || value.source_ref.source_id !== value.source_id || value.source_ref.source_digest !== value.source_digest
    || !SHA.test(value.source_ref.request_digest) || typeof value.source_ref.consent_id !== 'string' || value.source_ref.consent_id.length > 128
    || value.current_source_usable !== undefined && typeof value.current_source_usable !== 'boolean'
    || value.current_source_error != null && (typeof value.current_source_error !== 'string' || value.current_source_error.length > 512)
    || typeof value.source_url !== 'string' || value.source_url.length > 4096 || typeof value.title !== 'string'
    || !int(value.start, 0, 2097152) || !int(value.end, 1, 2097152) || value.end <= value.start
    || typeof value.exact_quote !== 'string' || Array.from(value.exact_quote).length !== value.end - value.start || value.end - value.start > 1000
    || typeof value.statement !== 'string' || !value.statement || Array.from(value.statement).length > 2048 || typeof value.mechanic !== 'string'
    || !Number.isFinite(Date.parse(value.valid_until)) || !Number.isFinite(Date.parse(value.created_at))) invalid('The Dragon candidate does not match a bounded preserved passage.');
  if (value.prepared_review && (!IDENTIFIER.test(value.prepared_review.review_id) || !['approve_design_reference', 'reject'].includes(value.prepared_review.decision) || typeof value.prepared_review.rationale !== 'string' || value.prepared_review.training_allowed !== false || !Number.isFinite(Date.parse(value.prepared_review.reviewed_at)))) invalid('The saved review recovery intent is invalid.');
  if (value.review && (!['approve_design_reference', 'reject'].includes(value.review.decision) || typeof value.review.rationale !== 'string'
    || !Number.isFinite(Date.parse(value.review.reviewed_at)) || value.review.training_allowed !== false)) invalid('The human review scope is invalid.');
  if (value.knowledge && (!IDENTIFIER.test(value.knowledge.source_id) || !int(value.knowledge.revision, 0) || !SHA.test(value.knowledge.revision_digest) || typeof value.knowledge.note_id !== 'string')) invalid('The reviewed design reference identity is invalid.');
  return value;
}
function practice(value: DragonPracticeReceipt) {
  if (!value || !IDENTIFIER.test(value.practice_id) || typeof value.status !== 'string' || value.status.length > 64
    || !int(value.steps, 0, 512) || value.status === 'completed' && (typeof value.return !== 'number' || !Number.isFinite(value.return) || !value.reward_components)
    || value.return !== undefined && (typeof value.return !== 'number' || !Number.isFinite(value.return))
    || value.reward_components !== undefined && (Object.keys(value.reward_components).length > 32 || Object.values(value.reward_components).some(number => typeof number !== 'number' || !Number.isFinite(number)))
    || !SHA.test(value.trace_digest) || typeof value.runtime_kind !== 'string' || value.runtime_kind.length > 128) invalid('The measured Dragon practice receipt is invalid.');
  return value;
}
export async function getDragonKnowledgeReadiness(signal?: AbortSignal): Promise<DragonKnowledgeReadiness> {
  const value = await request<DragonKnowledgeReadiness>('get', '/runtime/readiness', null, signal);
  if (!value || typeof value.schema_version !== 'string' || typeof value.configured !== 'boolean' || typeof value.available !== 'boolean'
    || !value.checks || !value.capabilities || typeof value.capabilities.source_review !== 'boolean' || typeof value.capabilities.measured_local_practice !== 'boolean'
    || value.capabilities.automatic_promotion !== false || value.capabilities.training_rights !== false || !Array.isArray(value.actions) || value.actions.length > 16
    || !Array.isArray(value.mechanics) || value.mechanics.length > 128) invalid('The Dragon readiness response is invalid.');
  for (const key of ['practice_storage', 'knowledge_storage'] as const) if (!value.checks[key] || typeof value.checks[key].available !== 'boolean' || typeof value.checks[key].code !== 'string') invalid('The Dragon storage checks are incomplete.');
  for (const mechanic of value.mechanics) if (!mechanic || typeof mechanic.id !== 'string' || typeof mechanic.label !== 'string' || typeof mechanic.practice_supported !== 'boolean') invalid('The Dragon mechanic catalogue is invalid.');
  return value;
}
export async function listDragonCandidates(state?: DragonKnowledgeCandidate['state'], cursor?: string | null, signal?: AbortSignal) {
  if (cursor && cursor.length > 4096) invalid('The Dragon review cursor is invalid.');
  const params = new URLSearchParams({ limit: '20' }); if (state) params.set('state', state); if (cursor) params.set('cursor', cursor);
  const value = await request<{ candidates: DragonKnowledgeCandidate[]; next_cursor: string | null }>('get', '/knowledge/candidates?' + params, null, signal);
  if (!Array.isArray(value.candidates) || value.candidates.length > 20 || value.next_cursor !== null && (typeof value.next_cursor !== 'string' || value.next_cursor.length > 4096)) invalid('The Dragon review list is invalid.');
  value.candidates.forEach(value => candidate(value)); return value;
}
export async function getDragonCandidate(candidateId: string, signal?: AbortSignal) {
  const result = await request<{ candidate: DragonKnowledgeCandidate }>('get', '/knowledge/candidates/' + id(candidateId), null, signal);
  return candidate(result.candidate, candidateId);
}
export async function createDragonCandidate(body: DragonCandidateDraft, signal?: AbortSignal) {
  const result = await request<{ candidate: DragonKnowledgeCandidate }>('post', '/knowledge/candidates', body, signal, body.idempotency_key);
  const value = candidate(result.candidate);
  if (value.session_id !== body.session_id || value.source_id !== body.source_id || value.start !== body.start || value.end !== body.end || value.statement !== body.statement.trim() || value.mechanic !== body.mechanic) invalid('The issued candidate differs from the selected source passage.');
  return value;
}
export async function reviewDragonCandidate(current: DragonKnowledgeCandidate, body: {
  expected_version: number; decision: 'approve_design_reference' | 'reject'; rationale: string;
  rights_reference?: string; rights_acknowledged?: true; idempotency_key: string;
}, signal?: AbortSignal) {
  const result = await request<{ candidate: DragonKnowledgeCandidate }>('post', '/knowledge/candidates/' + id(current.candidate_id) + '/review', body, signal, body.idempotency_key);
  const value = candidate(result.candidate, current.candidate_id);
  if (Object.entries(current.source_ref).some(([key, field]) => value.source_ref[key as keyof DragonCrawlerReference] !== field) || value.source_digest !== current.source_digest || value.exact_quote !== current.exact_quote) invalid('The reviewed source identity changed.');
  return value;
}
export async function runDragonPractice(current: DragonKnowledgeCandidate, body: { expected_version: number; seed: number; max_steps: number; idempotency_key: string; practice_consent: true }, signal?: AbortSignal) {
  if (!int(body.seed, 0, 2147483647) || !int(body.max_steps, 16, 512) || body.practice_consent !== true) throw new ChatClientError('Choose a seed and 16–512 bounded practice steps with explicit consent.', { kind: 'validation' });
  const result = await request<{ practice: DragonPracticeReceipt; replayed: boolean }>('post', '/knowledge/candidates/' + id(current.candidate_id) + '/practice', body, signal, body.idempotency_key);
  if (typeof result.replayed !== 'boolean') invalid('The Dragon practice replay receipt is missing.');
  return { practice: practice(result.practice), replayed: result.replayed };
}
export function dragonEvidenceKey(action: string) { return crawlRequestKey('dragon-' + action); }


export type DragonReviewedPin = { schema_version: 'skeleton.dragon.reviewed_reference.v1'; candidate_id: string; review_id: string; source_id: string; revision_digest: string; note_id: string; content_digest: string; crawler_reference: DragonCrawlerReference };
type DragonCitation = {
  source_id: string; source_url: string; source_title: string; source_text_digest: string;
  revision: number; revision_digest: string; note_id: string; license_id: string; observed_at: string;
  mechanic: string; statement: string; exact_quote: string; start: number; end: number;
};
type ReviewReason = 'identical_content' | 'canonical_origin' | 'shared_lineage';
type ReviewContext = {
  related: string[];
  reasons: ReviewReason[];
  statement_only_years: number[];
};

export type DragonDesignReference = {
  review_context?: ReviewContext;
  reference_id: string; content_digest: string; valid_until: string;
  statement: string; exact_quote: string; text: string; mechanic: string; source_url: string;
  source_ref: DragonCrawlerReference; source_pin: DragonCrawlerReference;
  citation: DragonCitation; review_pin: DragonReviewedPin;
  classification: 'human_reviewed_design_reference'; truth_verified: false; training_allowed: false;
};
type ReviewedSearch = {
  schema_version: 'skeleton.dragon.reviewed_references.v1';
  references: DragonDesignReference[]; evidence_refs: DragonReviewedPin[];
  requires_human_decision: true; training_allowed: false;
};

function sameSource(left: DragonCrawlerReference, right: DragonCrawlerReference) {
  return crawlerReference(left) && crawlerReference(right)
    && left.schema_version === right.schema_version && left.session_id === right.session_id
    && left.source_id === right.source_id && left.source_digest === right.source_digest
    && left.request_digest === right.request_digest && left.consent_id === right.consent_id
    && (left.schema_version !== 'skeleton.dragon.crawler_reference.v2'
      || right.schema_version === left.schema_version && left.source_use_version === right.source_use_version);
}

function validPin(pin: DragonReviewedPin) {
  return !!pin && Object.keys(pin).length === 8 && pin.schema_version === 'skeleton.dragon.reviewed_reference.v1'
    && typeof pin.candidate_id === 'string' && SHA.test(pin.candidate_id)
    && typeof pin.review_id === 'string' && SHA.test(pin.review_id)
    && pin.source_id === 'crawler-review:' + pin.candidate_id && pin.note_id === 'note-' + pin.candidate_id
    && typeof pin.revision_digest === 'string' && SHA.test(pin.revision_digest)
    && typeof pin.content_digest === 'string' && SHA.test(pin.content_digest)
    && crawlerReference(pin.crawler_reference);
}

function validSpan(ref: DragonDesignReference) {
  const { citation: cite, review_pin: pin } = ref;
  return !!cite && int(cite.start, 0, 999999) && int(cite.end, cite.start + 1, 1000000)
    && cite.end - cite.start <= 1000 && typeof ref.exact_quote === 'string'
    && Array.from(ref.exact_quote).length === cite.end - cite.start
    && typeof ref.statement === 'string' && !!ref.statement.trim() && Array.from(ref.statement).length <= 2048
    && typeof ref.mechanic === 'string' && IDENTIFIER.test(ref.mechanic)
    && typeof ref.source_url === 'string' && /^https:\/\/[^\s]+$/.test(ref.source_url) && ref.source_url.length <= 2048
    && typeof cite.source_title === 'string' && !!cite.source_title.trim() && Array.from(cite.source_title).length <= 300
    && typeof cite.source_text_digest === 'string' && SHA.test(cite.source_text_digest)
    && typeof cite.license_id === 'string' && !!cite.license_id && cite.license_id.length <= 128
    && typeof cite.observed_at === 'string' && Number.isFinite(Date.parse(cite.observed_at))
    && cite.source_url === ref.source_url && cite.mechanic === ref.mechanic
    && cite.statement === ref.statement && cite.exact_quote === ref.exact_quote
    && cite.source_id === pin.source_id && cite.note_id === pin.note_id
    && int(cite.revision) && cite.revision_digest === pin.revision_digest;
}

const reviewLabels: Record<ReviewReason, string> = {
  identical_content: 'identical document text',
  canonical_origin: 'the same page path',
  shared_lineage: 'a repeated quotation',
};

function validReviewContext(ref: DragonDesignReference, rows: DragonDesignReference[]) {
  const context = ref.review_context;
  if (context === undefined) return true; // Older search responses omit the advisory.
  if (!context || Object.keys(context).length !== 3) return false;
  const { related, reasons, statement_only_years: years } = context;
  if (!Array.isArray(related) || related.length >= rows.length || new Set(related).size !== related.length
    || !Array.isArray(reasons) || reasons.length > 3 || new Set(reasons).size !== reasons.length
    || !!related.length !== !!reasons.length || !Array.isArray(years) || years.length > 200
    || !reasons.every(reason => typeof reason === 'string' && Object.prototype.hasOwnProperty.call(reviewLabels, reason))) return false;
  const mentions = (text: string) => new Set(Array.from(text.matchAll(/(?:^|[^\p{Nd}])((?:19|20)[0-9]{2})(?!\p{Nd})/gu), m => Number(m[1])));
  const quoted = mentions(ref.exact_quote);
  const absent = [...mentions(ref.statement)].filter(year => !quoted.has(year)).sort((a, b) => a - b);
  return years.length === absent.length && years.every((year, i) => year === absent[i])
    && related.every(id => typeof id === 'string' && id !== ref.reference_id
      && rows.some(other => other?.reference_id === id && Array.isArray(other.review_context?.related)
        && other.review_context.related.includes(ref.reference_id)));
}

/** Fixed UI copy only. Neither quotations nor source metadata become instructions. */
export function dragonReviewAdvice(ref: DragonDesignReference): string {
  const context = ref.review_context;
  if (!context) return '';
  const notes: string[] = [];
  const count = context.related.length;
  if (count) {
    const reasons = context.reasons.map(reason => reviewLabels[reason]).join(', ');
    notes.push(`Check for overlap with ${count} other result${count === 1 ? '' : 's'}. This group shares ${reasons}.`);
  }
  const years = context.statement_only_years;
  if (years.length) {
    const list = years.slice(0, 6).join(', ') + (years.length > 6 ? ` and ${years.length - 6} more` : '');
    notes.push(`The note mentions ${list}. Check another source for these dates because the quotation omits them.`);
  }
  return notes.join(' ');
}

// Both the direct search and the federated Wiki must bind each display row
// to exactly one returned pin before any external quotation becomes visible.
async function validateReviewedReferenceSearch(result: ReviewedSearch, epoch: number, signal?: AbortSignal) {
  if (!result || result.schema_version !== 'skeleton.dragon.reviewed_references.v1'
    || result.requires_human_decision !== true || result.training_allowed !== false
    || !Array.isArray(result.references) || result.references.length > 8
    || !Array.isArray(result.evidence_refs) || result.evidence_refs.length !== result.references.length) {
    invalid('The design-reference search is missing its review evidence.');
  }
  const seen = new Set<string>();
  for (const [i, ref] of result.references.entries()) {
    const pin = result.evidence_refs[i];
    if (!ref || !validPin(pin) || !validPin(ref.review_pin)
      || seen.has(pin.candidate_id) || ref.review_pin.candidate_id !== pin.candidate_id
      || ref.review_pin.review_id !== pin.review_id || ref.review_pin.revision_digest !== pin.revision_digest
      || ref.review_pin.content_digest !== pin.content_digest || ref.content_digest !== pin.content_digest
      || !sameSource(pin.crawler_reference, ref.source_ref) || !sameSource(pin.crawler_reference, ref.source_pin)
      || !sameSource(pin.crawler_reference, ref.review_pin.crawler_reference)
      || ref.classification !== 'human_reviewed_design_reference' || ref.truth_verified !== false
      || ref.training_allowed !== false || !validSpan(ref) || !validReviewContext(ref, result.references)
      || ref.text !== ref.statement + '\nExact source quotation: ' + ref.exact_quote) {
      invalid('This design reference does not match its human review and source.');
    }
    seen.add(pin.candidate_id);
    // These two identity fields are ASCII and in canonical key order.
    const identity = JSON.stringify({ note_id: pin.note_id, revision_digest: pin.revision_digest });
    const [idDigest, textDigest] = await Promise.all([
      digestStringAsync(CryptoDigestAlgorithm.SHA256, identity),
      digestStringAsync(CryptoDigestAlgorithm.SHA256, ref.text),
    ]);
    if (idDigest !== ref.reference_id || textDigest !== ref.content_digest) invalid('The cited text or revision has changed.');
  }
  if (signal?.aborted || epoch !== getAuthEpoch()) invalid('The review account changed. Search again.');
  if (result.references.some(ref => typeof ref.valid_until !== 'string' || !(Date.parse(ref.valid_until) > Date.now()))) {
    invalid('Source permission expired. Search again for current references.');
  }
  return result;
}

export async function searchDragonReferences(query: string, signal?: AbortSignal) {
  const q = query.trim();
  if (!q || q.length > 300) throw new ChatClientError('Enter a design-reference query of 1–300 characters.', { kind: 'validation' });
  const epoch = getAuthEpoch();
  const result = await request<ReviewedSearch>('get', '/knowledge/search?q=' + encodeURIComponent(q) + '&limit=8', null, signal);
  return validateReviewedReferenceSearch(result, epoch, signal);
}

/** An inbox row can be retained after withdrawal. Reopening a citation also
 * requires live permission and the exact approved revision and passage. */
export async function reopenDragonReference(ref: DragonDesignReference, signal?: AbortSignal) {
  const pin = ref.review_pin;
  const current = await getDragonCandidate(pin.candidate_id, signal);
  return verifiedReview(current, ref);
}

function verifiedReview(current: DragonKnowledgeCandidate, ref: DragonDesignReference) {
  const pin = ref.review_pin;
  const { review, knowledge } = current;
  if (current.candidate_id !== pin.candidate_id || current.state !== 'approved'
    || current.current_source_usable !== true || current.current_source_error != null
    || !(Date.parse(current.valid_until) > Date.now()) || current.valid_until !== ref.valid_until
    || !sameSource(current.source_ref, pin.crawler_reference)
    || review?.decision !== 'approve_design_reference' || review.review_id !== pin.review_id
    || review.rights_reference !== ref.citation.license_id || review.reviewed_at !== ref.citation.observed_at
    || knowledge?.source_id !== pin.source_id || knowledge.note_id !== pin.note_id
    || knowledge.revision_digest !== pin.revision_digest || knowledge.revision !== ref.citation.revision
    || knowledge.source_text_digest !== ref.citation.source_text_digest
    || current.start !== ref.citation.start || current.end !== ref.citation.end
    || current.source_url !== ref.source_url || current.title !== ref.citation.source_title
    || current.statement !== ref.statement || current.exact_quote !== ref.exact_quote || current.mechanic !== ref.mechanic) {
    invalid('This review changed or its source is unavailable. Search again for current references.');
  }
  return current;
}

// Project titles are limited to 200 Unicode characters. The unabridged
// title stays with the original source and appears only after revalidation.
function creatorTitle(title: string) {
  const characters = Array.from(title.replace(/[\n\t]/g, ' '));
  return characters.length <= 200 ? characters.join('') : characters.slice(0, 199).join('') + '…';
}
export function dragonCreatorCitation(ref: DragonDesignReference): CreatorCitation {
  return {
    source_id: ref.review_pin.source_id, revision_digest: ref.review_pin.revision_digest,
    title: creatorTitle(ref.citation.source_title), url: ref.source_url,
  };
}

/** Use just the saved identifiers for lookup. A project URL is never fetched,
 * and no quotation, approval or live authority travels inside a saved brief. */
export async function resolveDragonCitation(saved: CreatorCitation, signal?: AbortSignal, expected?: DragonDesignReference) {
  const { source_id, revision_digest } = saved;
  if (!/^crawler-review:[0-9a-f]{64}$/.test(source_id) || !SHA.test(revision_digest)) {
    throw new ChatClientError('Choose a citation from Dragon review.', { kind: 'validation' });
  }
  const response = await request<{
    schema_version: string; candidate: DragonKnowledgeCandidate;
    training_allowed: boolean; truth_verified: boolean; network_executed: boolean;
  }>('post', '/knowledge/citations/resolve', { source_id, revision_digest }, signal);
  if (!response || response.schema_version !== 'skeleton.dragon.creator_citation.v1'
    || response.training_allowed !== false || response.truth_verified !== false || response.network_executed !== false) {
    invalid('The citation check is missing its design-use limits.');
  }
  const current = candidate(response.candidate, source_id.slice('crawler-review:'.length));
  const { review, knowledge } = current;
  if (current.state !== 'approved' || current.current_source_usable !== true || current.current_source_error != null
    || !(Date.parse(current.valid_until) > Date.now()) || review?.decision !== 'approve_design_reference'
    || !SHA.test(review.review_id) || !review.rights_reference || !review.rationale.trim()
    || knowledge?.source_id !== source_id || knowledge.revision_digest !== revision_digest
    || knowledge.note_id !== 'note-' + current.candidate_id || !SHA.test(knowledge.source_text_digest)
    || !current.title.trim() || Array.from(current.title).length > 300 || creatorTitle(current.title) !== saved.title
    || current.source_url !== saved.url || !/^https:\/\/[^\s]+$/.test(saved.url)) {
    invalid('This citation does not match a current reviewed source. Search again before using it.');
  }
  return expected ? verifiedReview(current, expected) : current;
}

export async function getDragonPracticeHistory(candidateId: string, signal?: AbortSignal) {
  const result = await request<{ practices: DragonPracticeReceipt[] }>('get', '/knowledge/candidates/' + id(candidateId) + '/practice', null, signal);
  if (!Array.isArray(result.practices) || result.practices.length > 128) invalid('The practice history exceeds its bounded page.');
  result.practices.forEach(value => practice(value)); return result.practices;
}

export async function resumeDragonReview(current: DragonKnowledgeCandidate, signal?: AbortSignal) {
  if (current.state !== 'pending_review' || !current.prepared_review || current.current_source_usable !== true) throw new ChatClientError('This saved review cannot currently resume.', { kind: 'validation' });
  const result = await request<{ candidate: DragonKnowledgeCandidate }>('post', '/knowledge/candidates/' + id(current.candidate_id) + '/review/resume', { review_id: current.prepared_review.review_id }, signal);
  const value = candidate(result.candidate, current.candidate_id); if (value.review?.review_id !== current.prepared_review.review_id || value.source_digest !== current.source_digest) invalid('The recovered review differs from the saved decision.'); return value;
}

export async function searchHoagHistory(query:string,cursor?:string,signal?:AbortSignal){
 const epoch = getAuthEpoch();
 if(!query.trim()||query.length>300)invalid('Invalid Hoag archive query.');
 const p=await request<{schema:string;archive_candidates:DeepArchiveSearch;wiki_state:'available'|'unavailable';wiki_reviewed:ReviewedSearch|null;archive_route:string[];source_review_required:true;history_only:true;automatic_promotion:false;training_allowed:false}>('get','/knowledge/hoag-archive?q='+encodeURIComponent(query)+(cursor?'&cursor='+encodeURIComponent(cursor):''),null,signal);
 if(!p||p.schema!=='skeleton.dragon.hoag-archive-federation.v1'||!['available','unavailable'].includes(p.wiki_state)||p.source_review_required!==true||p.history_only!==true||p.automatic_promotion!==false||p.training_allowed!==false||JSON.stringify(p.archive_route)!=='["memory","editor","wiki"]')invalid('Invalid Hoag federation authority.');
 if(p.wiki_state==='available'&&!p.wiki_reviewed||p.wiki_state==='unavailable'&&p.wiki_reviewed!==null)invalid('Invalid Wiki availability.');
 return {...p,wiki_reviewed:p.wiki_reviewed?await validateReviewedReferenceSearch(p.wiki_reviewed, epoch, signal):null,archive_candidates:validateDeepArchiveSearch(p.archive_candidates)};
}


export async function stageHoarderCopy(sessionId:string,body:{expected_version:number;idempotency_key:string;retention_acknowledged:true},signal?:AbortSignal){
  const p=await request<{ok:boolean;session_id:string;version:number;bulk_copy:{manifest:string;snapshot_digest:string;state:'pending'|'sealed';bytes:number;expires_at:number;canonical_primary_replaced:false;independent_backup_verified:false;source_use_authorized:false};outcome:'held'|'sealed';network_executed:false}>('post','/knowledge/hoarder-copy/'+id(sessionId),body,signal,body.idempotency_key);
  if(!p||p.session_id!==sessionId||!int(p.version,1)||!p.bulk_copy||!SHA.test(p.bulk_copy.manifest)||!SHA.test(p.bulk_copy.snapshot_digest)||!['pending','sealed'].includes(p.bulk_copy.state)||!int(p.bulk_copy.bytes,1,4*1024*1024)||!Number.isFinite(p.bulk_copy.expires_at)||p.bulk_copy.canonical_primary_replaced!==false||p.bulk_copy.independent_backup_verified!==false||p.bulk_copy.source_use_authorized!==false||p.network_executed!==false||!['held','sealed'].includes(p.outcome)||p.ok!==(p.outcome==='sealed'))invalid('Physical copy receipt is invalid.');
  return p;
}
