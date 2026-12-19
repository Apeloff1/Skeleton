/** Authenticated client for real Forge Studio tile, actor, quest and game creation. */
import api, { type ApiResult } from '../utils/apiClient';
import { authHeaders, getAuthEpoch, getAuthToken, initializeStoredToken } from '../auth/gameforgeAuth';
import { chatApiError, ChatClientError } from './chatErrors';
import { learningRequestKey } from './gameLearningClient';
import { cloneForgeEditInput } from '../features/Jeeves/forgeParameters/forgeQueuedSave';

const ROOT = '/api/game-frontier-authoring';
const SHA = /^[a-f0-9]{64}$/;

export type ForgeLayer = {
  id: string; size: [number, number]; tile_count: number; palette_size: number; elevation_m: number;
};
export type ForgeDocument = {
  schema: 'skeleton.game.frontier_studio_document.v1';
  project_id: string; expected_version: number; source_sha256: string;
  layers: ForgeLayer[]; prefab_count: number; placed_actor_count: number;
  authored_event_count: number; quest_count: number; music_cue_count: number;
  prefab_catalog?: { id: string; kind: string; era: string; interaction: string }[];
  actor_catalog?: { index: number; prefab_id: string; position: [number,number,number]; facing_deg: number }[];
  quest_catalog?: { id: string; title: string; stage_count: number }[];
  action_catalog: string[]; already_saved: boolean;
  recipe_catalog_count: number; catalog_total: number; recipe_search_required: boolean;
  classic_recipe_count: number; expanded_recipe_count: number;
  directed_recipe_count: number;
  final_recipe_count: number;
  worldline_recipe_count: number;
  phase_recipe_count: number;
  campaign_recipe_count: number;
  chronicle_recipe_count: number;
  epoch_recipe_count: number;
  continuity_recipe_count: number;
  saga_recipe_count: number;
  epic_recipe_count: number;
};
export type ForgeStep = { action: string; parameters: Record<string, unknown> };
export type ForgeAuthoringSummary = Omit<ForgeDocument, 'schema' | 'expected_version' | 'already_saved'> & {
  schema: 'skeleton.forge.frontier_authoring_summary.v1'; candidate_only: true;
};
export type ForgePreview = {
  schema: 'skeleton.game.frontier_studio_preview.v1';
  candidate_sha256: string; source_sha256: string; persisted: false;
  batch_receipt: { action_count: number; actually_changed: boolean; receipt_sha256: string };
  summary: ForgeAuthoringSummary;
};
export type ForgeCommit = {
  schema: 'skeleton.game.frontier_studio_committed.v1';
  project_id: string; expected_version: number; source_sha256: string; persisted: true;
  summary: ForgeAuthoringSummary;
  request_id: string; origin_request_digest: string; original_source_sha256: string;
  head_version: number; replayed: boolean;
};
export type ForgeBuild = {
  project_id: string; source_sha256: string; game_world_sha256?: string;
  world_sha256?: string; travel_edges?: number; world_nodes?: number; file_count?: number;
  file_paths?: string[]; saved?: boolean; receipt_sha256?: string;
  native_engine_executed: false; release_certified: false;
};

/** A failed save is uncertain unless this first attempt is proven not dispatched. */
export class ForgeEditError extends ChatClientError {
  readonly preDispatch: boolean;
  constructor(error: unknown, preDispatch: boolean) {
    const known = error instanceof ChatClientError ? error : null;
    super(error instanceof Error ? error.message : 'The original Forge save could not be confirmed.', {
      kind: known?.kind ?? 'protocol', code: known?.code ?? 'frontier_save_unconfirmed',
      status: known?.status ?? 0, requestId: known?.requestId ?? null,
      retryable: known?.retryable ?? false,
    });
    this.name = 'ForgeEditError';
    this.preDispatch = preDispatch;
  }
}
function editInputError(message: string): ForgeEditError {
  return new ForgeEditError(new ChatClientError(message, {
    kind: 'validation', code: 'frontier_pre_dispatch', retryable: false,
  }), true);
}
function object(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}
function sameEditAccount(token: string, epoch: number): void {
  if (getAuthToken() !== token || getAuthEpoch() !== epoch) throw new ForgeEditError(new ChatClientError(
    'Your account changed while the original save was pending. Its result was not applied to this workspace.',
    { kind: 'authorization', code: 'frontier_save_scope_changed', retryable: false }), false);
}
function checkedEditReceipt(value: unknown, projectId: string, source: string,
                            candidate: string, steps: readonly ForgeStep[], changed: boolean): boolean {
  if (!object(value) || value.schema !== 'skeleton.forge.frontier_authoring_batch.v1'
      || value.project_id !== projectId || value.source_sha256 !== source
      || value.candidate_sha256 !== candidate || value.persisted !== false
      || value.actually_changed !== changed || value.action_count !== steps.length
      || typeof value.receipt_sha256 !== 'string' || !SHA.test(value.receipt_sha256)
      || !Array.isArray(value.changes) || value.changes.length !== steps.length) return false;
  let before = source;
  for (const [index, item] of value.changes.entries()) {
    if (!object(item) || item.index !== index || item.operation !== steps[index].action
        || item.before_sha256 !== before || typeof item.after_sha256 !== 'string'
        || !SHA.test(item.after_sha256) || item.changed !== (before !== item.after_sha256)) return false;
    before = item.after_sha256;
  }
  return before === candidate;
}
function checkedEditSummary(value: unknown, projectId: string, candidate: string): boolean {
  return object(value) && value.schema === 'skeleton.forge.frontier_authoring_summary.v1'
    && value.project_id === projectId && value.source_sha256 === candidate && value.candidate_only === true
    && (!('native_engine_executed' in value) || value.native_engine_executed === false)
    && (!('release_certified' in value) || value.release_certified === false)
    && Array.isArray(value.layers) && value.layers.length <= 128
    && Array.isArray(value.action_catalog) && value.action_catalog.length === 500;
}

function options(key?: string, signal?: AbortSignal) {
  return { headers: authHeaders(), idempotencyKey: key, signal, retries: 0, timeoutMs: 40000 };
}
async function data<T>(response: Promise<ApiResult<T>>, message: string): Promise<T> {
  const result = await response;
  if (!result.ok || result.data === null) throw chatApiError(result, message);
  return result.data;
}
function route(projectId: string) {
  if (!projectId || projectId.length > 128) throw new ChatClientError(
    'Invalid Forge Studio project identity.', { kind: 'protocol', retryable: false });
  return ROOT + '/projects/' + encodeURIComponent(projectId);
}
function verifyDoc(doc: ForgeDocument): ForgeDocument {
  if (!doc || doc.schema !== 'skeleton.game.frontier_studio_document.v1'
      || !SHA.test(doc.source_sha256) || !Number.isSafeInteger(doc.expected_version)
      || !Array.isArray(doc.action_catalog) || doc.action_catalog.length !== 500
      || doc.recipe_catalog_count !== 49999999999500 || doc.catalog_total !== 50000000000000
      || doc.classic_recipe_count !== 4500 || doc.expanded_recipe_count !== 45000
      || doc.directed_recipe_count !== 450000 || doc.final_recipe_count !== 4500000 || doc.worldline_recipe_count !== 45000000 || doc.phase_recipe_count !== 450000000 || doc.campaign_recipe_count !== 4500000000 || doc.chronicle_recipe_count !== 45000000000 || doc.epoch_recipe_count !== 450000000000 || doc.continuity_recipe_count !== 4500000000000
      || doc.saga_recipe_count !== 4500000000000 || doc.epic_recipe_count !== 45000000000000
      || !Array.isArray(doc.layers) || doc.layers.length > 128
      || (doc.prefab_catalog !== undefined && !Array.isArray(doc.prefab_catalog))
      || (doc.actor_catalog !== undefined && !Array.isArray(doc.actor_catalog))
      || (doc.quest_catalog !== undefined && !Array.isArray(doc.quest_catalog))) {
    throw new ChatClientError('Forge Studio returned invalid original game authoring source.',
      { kind: 'protocol', retryable: false });
  }
  return doc;
}

export async function inspectForge(projectId: string, signal?: AbortSignal): Promise<ForgeDocument> {
  return verifyDoc(await data(api.get<ForgeDocument>(route(projectId), options(undefined, signal)),
    'Failed to load the authored game.'));
}
export async function getForgeActions(signal?: AbortSignal): Promise<string[]> {
  const result = await data(api.get<{ actions: string[]; action_count: number }>(
    ROOT + '/actions', options(undefined, signal)), 'Forge tool catalogue unavailable.');
  if (!Array.isArray(result.actions) || result.actions.length !== 500 || result.action_count !== 50000000000000)
    throw new Error('Forge Studio action catalogue is incomplete.');
  return result.actions;
}
export type ForgeRecipe = {
  operation: string; domain: string; source_blueprint: string;
  base_operation?: string; system_layer?: string; system_layer_index?: number;
  direction?: string; director_index?: number; director_purpose?: string;
  finish?: string; finish_index?: number; finish_objective?: string;
  worldline?: string; worldline_index?: number; worldline_objective?: string;
  phase?: string; phase_index?: number; phase_objective?: string;
  campaign?: string; campaign_index?: number; campaign_objective?: string;
  chronicle?: string; chronicle_index?: number; chronicle_objective?: string;
  epoch?: string; epoch_index?: number; epoch_objective?: string;
  continuity?: string; continuity_index?: number; continuity_objective?: string;
  saga?: string; saga_index?: number; saga_objective?: string;
  epic?: string; epic_index?: number; epic_objective?: string;
  treatment: string; recipe_steps: string[]; source_index: number;
  style_index: number; actual_project_mutation: boolean;
};
export type ForgeRecipeResults = {
  schema: 'skeleton.forge.production_recipe_search.v1';
  total_catalog: number; matched: number; offset: number; limit: number;
  next_offset: number | null; domains: string[]; styles: string[];
  system_layers?: string[]; directors?: string[]; finishes?: string[];
  worldlines?: string[]; phases?: string[]; campaigns?: string[]; chronicles?: string[];
  epochs?: string[]; continuities?: string[]; sagas?: string[]; epics?: string[];
  items: ForgeRecipe[];
};
const RECIPE_GENERATIONS = {
  classic: { prefix: 'produce_', dimensions: 1, total: 4500 },
  expanded: { prefix: 'expand_', dimensions: 2, total: 45000 },
  directed: { prefix: 'direct_', dimensions: 3, total: 450000 },
  final: { prefix: 'complete_', dimensions: 4, total: 4500000 },
  worldline: { prefix: 'worldline_', dimensions: 5, total: 45000000 },
  phase: { prefix: 'phase_', dimensions: 6, total: 450000000 },
  campaign: { prefix: 'campaign_', dimensions: 7, total: 4500000000 },
  chronicle: { prefix: 'chronicle_', dimensions: 8, total: 45000000000 },
  epoch: { prefix: 'epoch_', dimensions: 9, total: 450000000000 },
  continuity: { prefix: 'continuity_', dimensions: 10, total: 4500000000000 },
  saga: { prefix: 'saga_', dimensions: 10, total: 4500000000000 },
  epic: { prefix: 'epic_', dimensions: 11, total: 45000000000000 },
} as const;
export type ForgeRecipeGeneration = keyof typeof RECIPE_GENERATIONS;
const RECIPE_TOKEN = /^[a-z]+(?:_[a-z]+)*$/;
const recipeGeneration = (value: unknown): value is ForgeRecipeGeneration =>
  typeof value === 'string' && Object.prototype.hasOwnProperty.call(RECIPE_GENERATIONS, value);

/** Closed positional grammar; each generation has its own exact separators. */
export function isForgeRecipeOperation(value: unknown, generation: ForgeRecipeGeneration): value is string {
  if (!recipeGeneration(generation) || typeof value !== 'string' || value.length > 1024) return false;
  const spec = RECIPE_GENERATIONS[generation];
  if (!value.startsWith(spec.prefix)) return false;
  const parts = value.slice(spec.prefix.length).split(/_{2,}/);
  if (parts.length !== spec.dimensions + 1 || parts.some(part => !RECIPE_TOKEN.test(part))) return false;
  // The supplemental Continuity registry reuses the ten-underscore Epoch
  // delimiter; Saga and Epic use eleven and twelve respectively.
  const canonical = spec.prefix + parts.map((part, i) =>
    (i ? '_'.repeat(generation === 'continuity' && i === 10 ? 10 : i + 1) : '') + part).join('');
  return canonical === value;
}

export async function searchForgeRecipes(query = '', domain = '', offset = 0,
  limit = 32, generation: ForgeRecipeGeneration = 'classic',
  systemLayer = '', director = '', finish = '', worldline = '', phase = '',
  campaign = '', chronicle = '', epoch = '', continuity = '', saga = '', epic = ''): Promise<ForgeRecipeResults> {
  const filters = [domain, systemLayer, director, finish, worldline, phase, campaign, chronicle, epoch];
  const spec = recipeGeneration(generation) ? RECIPE_GENERATIONS[generation] : null;
  if (!spec || !Number.isSafeInteger(offset) || offset < 0 || offset > spec.total
      || !Number.isSafeInteger(limit) || limit < 1 || limit > 64
      || typeof query !== 'string' || query.length > 160
      || [...filters, continuity, saga, epic].some(value => typeof value !== 'string'
        || value.length > 40 || (value !== '' && !RECIPE_TOKEN.test(value)))
      || (spec.dimensions >= 7 && query !== '')
      || filters.some((value, index) => index > 0 && index >= spec.dimensions && value !== '')
      || (continuity !== '' && generation !== 'continuity')
      || (saga !== '' && generation !== 'saga' && generation !== 'epic')
      || (epic !== '' && generation !== 'epic')) {
    throw new ChatClientError('Choose bounded filters supported by this recipe generation.',
      { kind: 'validation', retryable: false });
  }
  const params = Object.entries({ query, generation, domain, system_layer: systemLayer,
    director, finish, worldline, phase, campaign, chronicle, epoch, continuity, saga, epic,
    offset: String(offset), limit: String(limit) })
    .map(([key, value]) => key + '=' + encodeURIComponent(value)).join('&');
  const results = await data(api.get<ForgeRecipeResults>(
    ROOT + '/recipes?' + params, options()), 'Could not search original-game production recipes.');
  const metadata = ['domains', 'styles', 'system_layers', 'directors', 'finishes', 'worldlines',
    'phases', 'campaigns', 'chronicles', 'epochs',
    ...(generation === 'continuity' ? ['continuities'] : []),
    ...(generation === 'saga' || generation === 'epic' ? ['sagas'] : []),
    ...(generation === 'epic' ? ['epics'] : [])];
  const invalidMetadata = !results || metadata.slice(0, spec.dimensions + 1).some(key => {
    const values = (results as unknown as Record<string, unknown>)[key];
    return !Array.isArray(values) || values.length !== (key === 'styles' ? 9 : 10)
      || new Set(values).size !== values.length
      || values.some(value => typeof value !== 'string' || value.length > 40 || !RECIPE_TOKEN.test(value));
  });
  const selected = { domain, system_layer: systemLayer, direction: director, finish, worldline,
    phase, campaign, chronicle, epoch, continuity, saga, epic };
  const listForField: Record<string, string> = { domain: 'domains', treatment: 'styles',
    system_layer: 'system_layers', direction: 'directors', finish: 'finishes', worldline: 'worldlines',
    phase: 'phases', campaign: 'campaigns', chronicle: 'chronicles', epoch: 'epochs',
    continuity: 'continuities', saga: 'sagas', epic: 'epics' };
  const fields = ['treatment', 'system_layer', 'direction', 'finish', 'worldline', 'phase',
    'campaign', 'chronicle', 'epoch',
    ...(generation === 'continuity' ? ['continuity'] : []),
    ...(generation === 'saga' || generation === 'epic' ? ['saga'] : []),
    ...(generation === 'epic' ? ['epic'] : [])].slice(0, spec.dimensions);
  if (!results || results.schema !== 'skeleton.forge.production_recipe_search.v1'
      || results.total_catalog !== spec.total || invalidMetadata
      || !Number.isSafeInteger(results.matched) || results.matched < 0 || results.matched > spec.total
      || results.offset !== offset || results.limit !== limit
      || results.next_offset !== (offset + limit < results.matched ? offset + limit : null)
      || !Array.isArray(results.items)
      || results.items.length !== Math.min(limit, Math.max(0, results.matched - offset))
      || results.items.some(recipe => {
        if (!recipe || !isForgeRecipeOperation(recipe.operation, generation)
            || recipe.actual_project_mutation !== true
            || typeof recipe.domain !== 'string' || !results.domains.includes(recipe.domain)
            || !recipe.operation.startsWith(spec.prefix + recipe.domain + '_')) return true;
        const record = recipe as unknown as Record<string, unknown>;
        const parts = recipe.operation.slice(spec.prefix.length).split(/_{2,}/);
        return Object.entries(selected).some(([key, value]) => value !== '' && record[key] !== value)
          || fields.some((field, index) => {
            const values = (results as unknown as Record<string, string[]>)[listForField[field]];
            return typeof record[field] !== 'string' || !values.includes(record[field] as string)
              || parts[index + 1] !== record[field];
          });
      })) {
    throw new ChatClientError('Forge production recipe search returned invalid source.',
      { kind: 'protocol', retryable: false });
  }
  return results;
}

export async function readForgeHandbook(domain: string, treatment: string,
                                         director: string, worldline: string): Promise<string> {
  const parts = [domain, treatment, director, worldline];
  if (parts.some(part => !/^[a-z][a-z_]{0,40}$/.test(part)))
    throw new Error('Unknown Forge technical handbook identity.');
  const response = await data(api.get<{schema: string; markdown: string;
    content_sha256: string; covered_commands: number}>(
    ROOT + '/handbooks/' + parts.map(encodeURIComponent).join('/'), options()),
    'Could not load the source-backed game-production handbook.');
  if (response.schema !== 'skeleton.forge.worldline_handbook.v1'
      || !SHA.test(response.content_sha256) || response.covered_commands !== 5000
      || typeof response.markdown !== 'string' || response.markdown.length > 64000)
    throw new Error('Forge handbook integrity contract invalid.');
  return response.markdown;
}

export async function readForgePhaseHandbook(domain: string, treatment: string,
  director: string, worldline: string, phase: string): Promise<string> {
  const parts = [domain, treatment, director, worldline, phase];
  if (parts.some(part => !/^[a-z][a-z_]{0,40}$/.test(part)))
    throw new Error('Unknown Forge phase handbook identity.');
  const response = await data(api.get<{schema: string; markdown: string;
    content_sha256: string; covered_commands: number}>(
    ROOT + '/phase-handbooks/' + parts.map(encodeURIComponent).join('/'), options()),
    'Could not load the phase game-production handbook.');
  if (response.schema !== 'skeleton.forge.phase_game_handbook.v1'
      || !SHA.test(response.content_sha256) || response.covered_commands !== 5000
      || typeof response.markdown !== 'string' || response.markdown.length > 96000)
    throw new Error('Forge phase handbook integrity contract invalid.');
  return response.markdown;
}

export type ForgeCampaignRank = {
  rank: number; campaign: string; path: string; quality_score: number;
  quality_max: number; quality_kind: string; words: number; characters: number;
  bytes: number; content_sha256: string; criteria: Record<string, boolean>;
};
export type ForgeCampaignRanking = {
  schema: 'skeleton.forge.campaign_handbook_ranking.v1';
  sort: 'quality' | 'length';
  scope: 'ten_campaign_variants_for_one_exact_production_context';
  compared: 10; items: ForgeCampaignRank[];
};
export async function rankForgeCampaignHandbooks(
  domain: string, treatment: string, director: string, worldline: string,
  phase: string, sort: 'quality' | 'length' = 'quality',
): Promise<ForgeCampaignRanking> {
  const parts = [domain,treatment,director,worldline,phase];
  if (parts.some(part => !/^[a-z][a-z_]{0,40}$/.test(part)))
    throw new Error('Invalid Forge game handbook comparison scope.');
  const route = ROOT + '/campaign-handbooks/rank/' +
    parts.map(encodeURIComponent).join('/')+'?sort='+sort;
  const ranked = await data(api.get<ForgeCampaignRanking>(route,options()),
    'Could not rank source-backed game production manuscripts.');
  if (!ranked || ranked.schema !== 'skeleton.forge.campaign_handbook_ranking.v1'
      || ranked.scope !== 'ten_campaign_variants_for_one_exact_production_context'
      || ranked.sort !== sort || ranked.compared !== 10
      || !Array.isArray(ranked.items) || ranked.items.length !== 10
      || ranked.items.some(item => !SHA.test(item.content_sha256)
        || !Number.isFinite(item.quality_score)
        || item.quality_score < 0 || item.quality_score > 100
        || !Number.isSafeInteger(item.words) || item.words < 1))
    throw new Error('Forge manuscript comparison contract invalid.');
  return ranked;
}
export async function readForgeCampaignHandbook(
  domain: string, treatment: string, director: string, worldline: string,
  phase: string, campaign: string,
): Promise<{ markdown: string; score: number; words: number }> {
  const parts = [domain,treatment,director,worldline,phase,campaign];
  if (parts.some(part => !/^[a-z][a-z_]{0,40}$/.test(part)))
    throw new Error('Invalid Forge campaign manuscript identity.');
  const book = await data(api.get<{schema: string; markdown: string;
    quality_score: number; content_sha256: string; words: number;
    covered_commands: number}>(
    ROOT+'/campaign-handbooks/'+parts.map(encodeURIComponent).join('/'),
    options()), 'Unable to read the original game-production campaign manual.');
  if (book.schema !== 'skeleton.forge.campaign_handbook.v1'
      || !SHA.test(book.content_sha256)
      || book.covered_commands !== 5000
      || typeof book.markdown !== 'string' || book.markdown.length > 128000
      || !Number.isSafeInteger(book.words) || book.words < 1
      || !Number.isFinite(book.quality_score))
    throw new Error('Invalid source-derived Forge campaign manual.');
  return { markdown: book.markdown, score: book.quality_score, words: book.words };
}


export type ForgeChronicleRank = {
  rank: number; chronicle: string; path: string; quality_score: number;
  quality_max: number; quality_kind: string; words: number; characters: number;
  bytes: number; content_sha256: string; criteria: Record<string, boolean>;
};
export type ForgeChronicleRanking = {
  schema: 'skeleton.forge.chronicle_handbook_ranking.v1';
  sort: 'quality' | 'length';
  scope: 'ten_chronicle_variants_for_one_exact_campaign_context';
  compared: 10; items: ForgeChronicleRank[];
};
export async function readForgeChronicleHandbook(
  domain: string, treatment: string, director: string, worldline: string,
  phase: string, campaign: string, chronicle: string,
): Promise<{ markdown: string; score: number; words: number }> {
  const parts = [domain,treatment,director,worldline,phase,campaign,chronicle];
  if (parts.some(part => !/^[a-z][a-z_]{0,40}$/.test(part)))
    throw new Error('Invalid exact chronicle manuscript identity.');
  const book = await data(api.get<{schema: string; markdown: string;
    quality_score: number; content_sha256: string; words: number;
    covered_commands: number}>(
    ROOT+'/chronicle-handbooks/'+parts.map(encodeURIComponent).join('/'),
    options()), 'Unable to render exact original-game chronicle manual.');
  if (book.schema !== 'skeleton.forge.chronicle_handbook.v1'
      || !SHA.test(book.content_sha256) || book.covered_commands !== 5000
      || typeof book.markdown !== 'string' || book.markdown.length > 192000
      || !Number.isSafeInteger(book.words) || book.words < 1
      || !Number.isFinite(book.quality_score) || book.quality_score < 0
      || book.quality_score > 100)
    throw new Error('Chronicle manuscript failed source integrity validation.');
  return {markdown: book.markdown, score: book.quality_score, words: book.words};
}
export async function rankForgeChronicleHandbooks(
  domain: string, treatment: string, director: string, worldline: string,
  phase: string, campaign: string, sort: 'quality' | 'length' = 'quality',
): Promise<ForgeChronicleRanking> {
  const parts = [domain,treatment,director,worldline,phase,campaign];
  if (parts.some(part => !/^[a-z][a-z_]{0,40}$/.test(part)))
    throw new Error('Invalid comparable chronicle source context.');
  const ranked = await data(api.get<ForgeChronicleRanking>(
    ROOT+'/chronicle-handbooks/rank/'+parts.map(encodeURIComponent).join('/')
      +'?sort='+sort, options()), 'Unable to rank chronicle source manuscripts.');
  if (!ranked || ranked.schema !== 'skeleton.forge.chronicle_handbook_ranking.v1'
      || ranked.scope !== 'ten_chronicle_variants_for_one_exact_campaign_context'
      || ranked.sort !== sort || ranked.compared !== 10
      || !Array.isArray(ranked.items) || ranked.items.length !== 10
      || ranked.items.some(item => !SHA.test(item.content_sha256)
        || !Number.isFinite(item.quality_score) || item.quality_score < 0
        || item.quality_score > 100 || !Number.isSafeInteger(item.words)
        || item.words < 1))
    throw new Error('Chronicle manuscript comparison contract invalid.');
  return ranked;
}

export type ForgeContinuityRank = {
  rank: number; continuity: string; path: string; quality_score: number;
  quality_max: number; quality_kind: string; words: number; characters: number;
  bytes: number; content_sha256: string; criteria: Record<string, boolean>;
};
export type ForgeContinuityRanking = {
  schema: 'skeleton.forge.continuity_handbook_ranking.v1';
  sort: 'quality' | 'length';
  scope: 'ten_continuity_variants_for_one_exact_epoch_context';
  compared: 10; items: ForgeContinuityRank[];
};

export async function readForgeContinuityHandbook(
  domain: string, treatment: string, director: string, worldline: string,
  phase: string, campaign: string, chronicle: string, epoch: string,
  continuity: string,
): Promise<{markdown: string; score: number; words: number}> {
  const parts = [domain,treatment,director,worldline,phase,campaign,chronicle,epoch,continuity];
  if (parts.some(part => !/^[a-z][a-z_]{0,40}$/.test(part)))
    throw new Error('Invalid continuity manuscript identity.');
  const book = await data(api.get<{schema: string; markdown: string;
    quality_score: number; content_sha256: string; words: number;
    covered_commands: number}>(
    ROOT+'/continuity-handbooks/'+parts.map(encodeURIComponent).join('/'),
    options()), 'Unable to render continuity manual.');
  if (book.schema !== 'skeleton.forge.continuity_handbook.v1'
      || !SHA.test(book.content_sha256) || book.covered_commands !== 5000
      || typeof book.markdown !== 'string' || book.markdown.length > 256000
      || !Number.isSafeInteger(book.words) || book.words < 1
      || !Number.isFinite(book.quality_score) || book.quality_score < 0
      || book.quality_score > 100)
    throw new Error('Continuity manuscript source validation failed.');
  return {markdown: book.markdown, score: book.quality_score, words: book.words};
}

export async function rankForgeContinuityHandbooks(
  domain: string, treatment: string, director: string, worldline: string,
  phase: string, campaign: string, chronicle: string, epoch: string,
  sort: 'quality' | 'length' = 'quality',
): Promise<ForgeContinuityRanking> {
  const parts = [domain,treatment,director,worldline,phase,campaign,chronicle,epoch];
  if (parts.some(part => !/^[a-z][a-z_]{0,40}$/.test(part)))
    throw new Error('Invalid scoped continuity ranking identity.');
  const ranked = await data(api.get<ForgeContinuityRanking>(
    ROOT+'/continuity-handbooks/rank/'+parts.map(encodeURIComponent).join('/')
      +'?sort='+sort, options()), 'Unable to rank continuity manuals.');
  if (!ranked || ranked.schema !== 'skeleton.forge.continuity_handbook_ranking.v1'
      || ranked.scope !== 'ten_continuity_variants_for_one_exact_epoch_context'
      || ranked.sort !== sort || ranked.compared !== 10
      || !Array.isArray(ranked.items) || ranked.items.length !== 10
      || ranked.items.some(item => !SHA.test(item.content_sha256)
        || !Number.isFinite(item.quality_score) || item.quality_score < 0
        || item.quality_score > 100 || !Number.isSafeInteger(item.words)
        || item.words < 1))
    throw new Error('Continuity document comparison contract invalid.');
  return ranked;
}

export async function copyForgeTiles(projectId: string, layer: string, x: number, y: number,
                                     width: number, height: number) {
  return data(api.post<{ tiles: number[]; palette: string[]; receipt_sha256: string }>(
    route(projectId) + '/tiles/copy', { layer, x, y, width, height },
    options()), 'Could not copy authored map region.');
}
function prepareForgeEdit(projectId: string, doc: ForgeDocument, steps: ForgeStep[], stableRequestKey?: string) {
  const original = cloneForgeEditInput(projectId, doc, steps);
  doc = original.document; steps = original.steps;
  verifyDoc(doc);
  if (doc.project_id !== projectId || doc.expected_version < 1) throw editInputError('Choose the current owned Forge source before saving.');
  if (!Array.isArray(steps) || steps.length < 1 || steps.length > 64) throw editInputError('Queue between one and 64 editor actions.');
  if (steps.some(step => !doc.action_catalog.includes(step.action)
      && !(Object.keys(RECIPE_GENERATIONS) as ForgeRecipeGeneration[])
        .some(generation => isForgeRecipeOperation(step.action, generation)))) {
    throw editInputError('Select one or more supported editor operations.');
  }
  const key = stableRequestKey ?? learningRequestKey('forge-author');
  if (typeof key !== 'string' || !key || key !== key.trim() || key.length > 512) throw editInputError('The original save identity is invalid.');
  encodeURIComponent(key);
  const body = { expected_version: doc.expected_version,
    expected_sha256: doc.source_sha256, idempotency_key: key, steps };
  return { key, body, path: route(projectId), projectId, source: doc.source_sha256,
           savedVersion: doc.expected_version + 1 };
}
export async function editForge(projectId: string, doc: ForgeDocument, steps: ForgeStep[],
                                preview: boolean, stableRequestKey?: string): Promise<ForgePreview | ForgeCommit> {
  let prepared: ReturnType<typeof prepareForgeEdit>;
  const loadingEpoch = getAuthEpoch();
  try {
    prepared = prepareForgeEdit(projectId, doc, steps, stableRequestKey);
    await initializeStoredToken();
    if (loadingEpoch !== getAuthEpoch() || !getAuthToken()) throw editInputError('Sign in to the same account before submitting the original save.');
  } catch (error) { throw error instanceof ForgeEditError ? error : new ForgeEditError(error, true); }
  const token = getAuthToken(), epoch = getAuthEpoch();
  let response: ApiResult<unknown>;
  try {
    response = preview
      ? await api.post<unknown>(prepared.path + '/edits/preview', prepared.body, options(prepared.key))
      : await api.patch<unknown>(prepared.path + '/edits', prepared.body, options(prepared.key));
  } catch (error) { throw new ForgeEditError(error, false); }
  sameEditAccount(token, epoch);
  if (!response.ok || response.data === null) {
    const payload = object(response.data) ? response.data : null;
    const detail = object(payload?.detail) ? payload.detail : payload;
    const proven = response.status >= 400 && response.status < 500 && detail?.code === 'frontier_pre_dispatch';
    throw new ForgeEditError(chatApiError(response, 'The original source save could not be confirmed.'), proven);
  }
  const value = response.data;
  const invalid = () => new ForgeEditError(new ChatClientError(
    'The original source receipt does not match this save. Refresh the saved source and retry the same original request.',
    { kind: 'protocol', code: 'frontier_save_unconfirmed', status: response.status, retryable: false }), false);
  if (!object(value)) throw invalid();
  const candidate = preview ? value.candidate_sha256 : value.source_sha256;
  if (typeof candidate !== 'string' || !SHA.test(candidate)
      || !checkedEditSummary(value.summary, prepared.projectId, candidate)
      || !checkedEditReceipt(value.batch_receipt, prepared.projectId, prepared.source,
                            candidate, prepared.body.steps, candidate !== prepared.source)
      || 'native_engine_executed' in value && value.native_engine_executed !== false
      || 'release_certified' in value && value.release_certified !== false) throw invalid();
  if (preview) {
    if (value.schema !== 'skeleton.game.frontier_studio_preview.v1' || value.persisted !== false
        || value.source_sha256 !== prepared.source) throw invalid();
    sameEditAccount(token, epoch);
    return value as unknown as ForgePreview;
  }
  if (value.schema !== 'skeleton.game.frontier_studio_committed.v1' || value.persisted !== true
      || value.project_id !== prepared.projectId || value.request_id !== prepared.key
      || value.original_source_sha256 !== prepared.source || candidate === prepared.source
      || value.expected_version !== prepared.savedVersion || !Number.isSafeInteger(value.head_version)
      || Number(value.head_version) < prepared.savedVersion || typeof value.replayed !== 'boolean'
      || typeof value.origin_request_digest !== 'string' || !SHA.test(value.origin_request_digest)) throw invalid();
  sameEditAccount(token, epoch);
  return value as unknown as ForgeCommit;
}
export async function buildForge(projectId: string, seed: number, islands: number): Promise<ForgeBuild> {
  return data(api.post<ForgeBuild>(route(projectId) + '/build', {
    seed, islands, include_godot: false,
  }, options()), 'Could not compile the original game.');
}
export async function exportForge(projectId: string, doc: ForgeDocument,
                                  seed: number, islands: number): Promise<ForgeBuild> {
  const key = learningRequestKey('forge-export');
  return data(api.post<ForgeBuild>(route(projectId) + '/build/export', {
    expected_version: doc.expected_version, expected_sha256: doc.source_sha256,
    seed, islands, idempotency_key: key,
  }, options(key)), 'Could not publish native Godot files to the project.');
}


type ProbeInput = {
  position_xyz_m: number[]; current_signals: Record<string, number>; flags: Record<string, boolean>;
  mass_kg: 75; now_ms: 50000;
};
export type ForgeGameplayProbe = {
  schema: 'skeleton.game.frontier_studio_gameplay_reference.v1';
  project_id: string; source_version: number; input: ProbeInput;
  source_sha256: string; occupied_zones: { zone_id: string; action_kind: string }[];
  field_forces: { field_id: string; force_xyz_n: number[] }[];
  net_force_xyz_n: number[];
  environment_accepted: { page_id: string; actions: unknown[] }[];
  missing_sensor_signals: string[]; native_engine_executed: false;
  receipt_sha256: string;
};
type ProbeCheckpoint = Pick<ForgeGameplayProbe,
  'project_id' | 'source_version' | 'source_sha256' | 'input' | 'receipt_sha256'>;
type ProbeSource = Pick<ForgeDocument, 'project_id' | 'source_sha256' | 'expected_version'>;
const PROBE_SLOT = 'forge-simulation';
const validDigest = (value: unknown): value is string => typeof value === 'string' && SHA.test(value);
const xyz = (value: unknown): value is number[] =>
  Array.isArray(value) && value.length === 3 && value.every(Number.isFinite);
function validInput(value: unknown): value is ProbeInput {
  return object(value) && xyz(value.position_xyz_m) && value.position_xyz_m.every(v => Math.abs(v) <= 1e7)
    && value.mass_kg === 75 && value.now_ms === 50000 && object(value.current_signals)
    && Object.keys(value.current_signals).length <= 128 && Object.values(value.current_signals).every(Number.isFinite)
    && object(value.flags) && Object.keys(value.flags).length <= 512
    && Object.values(value.flags).every(flag => typeof flag === 'boolean');
}
function probeSession() {
  const token = getAuthToken(), epoch = getAuthEpoch();
  if (!token) throw new ChatClientError('Sign in to use project simulations.', { kind: 'authorization' });
  return () => {
    if (getAuthToken() !== token || getAuthEpoch() !== epoch) throw new ChatClientError(
      'Account changed. Reopen your project before continuing.', { kind: 'authorization' });
  };
}
function matchProbeSource(doc: ProbeSource, snapshot: ProbeCheckpoint) {
  if (snapshot.project_id !== doc.project_id || snapshot.source_sha256 !== doc.source_sha256
      || snapshot.source_version !== doc.expected_version) throw new ChatClientError(
    'This simulation belongs to a different source revision. Refresh the project and simulate again.',
    { kind: 'conflict' });
}
export async function previewForgeGameplay(projectId: string, position_xyz_m: number[],
                                          current_signals: Record<string, number>,
                                          flags: Record<string, boolean> = {}): Promise<ForgeGameplayProbe> {
  const checkAccount = probeSession();
  const input: ProbeInput = { position_xyz_m: [...position_xyz_m], current_signals: { ...current_signals },
    flags: { ...flags }, mass_kg: 75, now_ms: 50000 };
  if (!validInput(input)) throw new ChatClientError('Check position and sensor values.', { kind: 'validation' });
  const value = await data(api.post<unknown>(route(projectId) + '/gameplay/simulate', input, options()),
    'Could not evaluate authored gameplay at this position.');
  checkAccount();
  if (!object(value) || value.schema !== 'skeleton.game.frontier_studio_gameplay_reference.v1'
      || value.project_id !== projectId || !Number.isSafeInteger(value.source_version) || Number(value.source_version) < 1
      || !validDigest(value.source_sha256) || !validDigest(value.receipt_sha256) || value.native_engine_executed !== false
      || !xyz(value.position_xyz_m) || !value.position_xyz_m.every((v, i) => v === input.position_xyz_m[i])
      || value.mass_kg !== input.mass_kg || !xyz(value.net_force_xyz_n)
      || !Array.isArray(value.occupied_zones) || !value.occupied_zones.every(row =>
        object(row) && typeof row.zone_id === 'string' && typeof row.action_kind === 'string')
      || !Array.isArray(value.field_forces) || !Array.isArray(value.environment_accepted)
      || !Array.isArray(value.missing_sensor_signals) || !value.missing_sensor_signals.every(v => typeof v === 'string')) {
    throw new ChatClientError('The simulation response did not match this project and position.');
  }
  return { ...value, input } as ForgeGameplayProbe;
}

export async function saveForgeProbe(doc: ProbeSource, probe: ForgeGameplayProbe, sequence: number) {
  const checkAccount = probeSession();
  matchProbeSource(doc, probe);
  if (!Number.isSafeInteger(sequence) || sequence < 1 || !validInput(probe.input)
      || !validDigest(probe.receipt_sha256)) throw new ChatClientError('Run a fresh simulation first.');
  const { project_id, source_version, source_sha256, input, receipt_sha256 } = probe;
  const body = { sequence, sections: { simulation: { project_id, source_version, source_sha256, input, receipt_sha256 } } };
  const result = await api.post<unknown>(route(project_id) + '/saves/' + PROBE_SLOT, body, options());
  checkAccount();
  if (!result.ok) {
    if (result.status === 409) throw new ChatClientError(
      'Checkpoint conflict. Refresh checkpoints before saving a new one.', { kind: 'conflict', status: 409 });
    throw chatApiError(result, 'Save unconfirmed. Refresh checkpoints to check what was stored.');
  }
  const saved = result.data;
  if (!object(saved) || saved.project_id !== project_id || saved.slot !== PROBE_SLOT
      || saved.schema !== 'skeleton.game.frontier_save.v1' || saved.sequence !== sequence
      || !validDigest(saved.seal) || saved.receipt_root !== null) {
    throw new ChatClientError('Save unconfirmed. Refresh checkpoints to inspect the stored simulation.');
  }
  return { sequence, seal: saved.seal };
}

export async function readForgeProbe(doc: ProbeSource, sequence?: number) {
  const checkAccount = probeSession();
  if (sequence !== undefined && (!Number.isSafeInteger(sequence) || sequence < 1))
    throw new ChatClientError('Select a valid checkpoint.');
  const value = await data(api.get<unknown>(route(doc.project_id) + '/saves/' + PROBE_SLOT
    + (sequence === undefined ? '' : '?sequence=' + sequence), options()), 'Cannot read simulation checkpoints.');
  checkAccount();
  const invalid = () => new ChatClientError('The returned checkpoint did not match the requested simulation.');
  if (!object(value) || value.project_id !== doc.project_id || value.slot !== PROBE_SLOT
      || value.schema !== 'skeleton.game.frontier_restore.v1' || !validDigest(value.seal)
      || !Number.isSafeInteger(value.sequence) || (sequence !== undefined && value.sequence !== sequence)
      || !Array.isArray(value.backups) || value.backups.length > 8 || !value.backups.includes(value.sequence)
      || !value.backups.every((n, i, all) => Number.isSafeInteger(n) && n > 0 && (!i || n > all[i - 1]))
      || !object(value.sections)) throw invalid();
  const state = value.sections.simulation;
  if (!object(state) || state.project_id !== doc.project_id || !validDigest(state.receipt_sha256)
      || !validDigest(state.source_sha256) || !Number.isSafeInteger(state.source_version)
      || Number(state.source_version) < 1 || !validInput(state.input)) throw invalid();
  return { sequence: Number(value.sequence), backups: value.backups as number[], seal: value.seal,
    snapshot: state as ProbeCheckpoint };
}

/** Re-evaluate saved inputs against the actual project instead of displaying stored output. */
export async function replayForgeProbe(doc: ProbeSource, snapshot: ProbeCheckpoint) {
  matchProbeSource(doc, snapshot);
  const { position_xyz_m, current_signals, flags } = snapshot.input;
  const fresh = await previewForgeGameplay(doc.project_id, position_xyz_m, current_signals, flags);
  matchProbeSource(doc, fresh);
  if (fresh.receipt_sha256 !== snapshot.receipt_sha256)
    throw new ChatClientError('Simulation results changed. Original inputs and results were left untouched.');
  return fresh;
}

export type ForgeEpochRank = {
  rank: number; epoch: string; path: string; quality_score: number;
  quality_max: number; quality_kind: string; words: number; characters: number;
  bytes: number; content_sha256: string; criteria: Record<string, boolean>;
};
export type ForgeEpochRanking = {
  schema: 'skeleton.forge.epoch_handbook_ranking.v1';
  sort: 'quality' | 'length';
  scope: 'ten_rendered_epoch_variants_for_one_exact_chronicle';
  compared: 10; items: ForgeEpochRank[];
};

/** Exact server-rendered, SHA-addressed source handbook, not creative merit. */
export async function readForgeEpochHandbook(
  domain: string, treatment: string, director: string, worldline: string,
  phase: string, campaign: string, chronicle: string, epoch: string,
): Promise<{ markdown: string; score: number; words: number }> {
  const parts = [domain,treatment,director,worldline,phase,campaign,chronicle,epoch];
  if (parts.some(part => !/^[a-z][a-z_]{0,40}$/.test(part)))
    throw new Error('Invalid original-game temporal manual identity.');
  const book = await data(api.get<{schema: string; markdown: string; content_sha256: string;
    quality_score: number; words: number; covered_commands: number}>(
    ROOT + '/epoch-handbooks/' + parts.map(encodeURIComponent).join('/'), options()),
    'Unable to render exact temporal source manual.');
  if (!book || book.schema !== 'skeleton.forge.epoch_handbook.v1'
      || !SHA.test(book.content_sha256) || book.covered_commands !== 5000
      || typeof book.markdown !== 'string' || book.markdown.length > 256000
      || !Number.isSafeInteger(book.words) || book.words < 1
      || !Number.isFinite(book.quality_score) || book.quality_score < 0
      || book.quality_score > 100)
    throw new Error('Temporal source manuscript failed protocol validation.');
  return {markdown: book.markdown, score: book.quality_score, words: book.words};
}

export async function rankForgeEpochHandbooks(
  domain: string, treatment: string, director: string, worldline: string,
  phase: string, campaign: string, chronicle: string,
  sort: 'quality' | 'length' = 'quality',
): Promise<ForgeEpochRanking> {
  const parts = [domain,treatment,director,worldline,phase,campaign,chronicle];
  if (parts.some(part => !/^[a-z][a-z_]{0,40}$/.test(part)))
    throw new Error('Invalid shared temporal handbook comparison scope.');
  const ranking = await data(api.get<ForgeEpochRanking>(
    ROOT + '/epoch-handbooks/rank/' + parts.map(encodeURIComponent).join('/')
      + '?sort=' + sort, options()), 'Unable to compare rendered epoch manuals.');
  if (!ranking || ranking.schema !== 'skeleton.forge.epoch_handbook_ranking.v1'
      || ranking.scope !== 'ten_rendered_epoch_variants_for_one_exact_chronicle'
      || ranking.sort !== sort || ranking.compared !== 10
      || !Array.isArray(ranking.items) || ranking.items.length !== 10
      || ranking.items.some(item => !SHA.test(item.content_sha256)
        || !Number.isFinite(item.quality_score) || item.quality_score < 0
        || item.quality_score > 100 || !Number.isSafeInteger(item.words)
        || item.words < 1))
    throw new Error('Temporal handbook comparison protocol invalid.');
  return ranking;
}

/** Source-only cross-layer route audit; transport proposals are NOT native moves. */
export type ForgeEpicWaypoint = { layer: string; x: number; y: number };
export type ForgeEpicTransfer = {
  connector_id: string; from: ForgeEpicWaypoint; to: ForgeEpicWaypoint;
  mode: 'walk' | 'stairs' | 'elevator' | 'bridge' | 'ferry' | 'shuttle' | 'portal';
  bidirectional: boolean;
};
export type ForgeEpicJourney = {
  journey_id: string; start: ForgeEpicWaypoint; goal: ForgeEpicWaypoint;
  require_alternate: boolean;
};
export type ForgeEpicRouteRequest = {
  layer_ids: string[]; connectors: ForgeEpicTransfer[];
  itineraries: ForgeEpicJourney[];
};
export type ForgeEpicRouteWitness = {
  reachable: boolean; steps: number | null; transfers: number;
  connector_ids: string[]; path_sha256: string | null;
  sample: [string, number, number][];
  sample_truncated: boolean;
};
export type ForgeEpicRouteAudit = {
  schema: 'skeleton.forge.epic_interlayer_reference.v1';
  project_id: string; project_sha256: string; source_version: number;
  layer_ids: string[]; layer_source_sha256: Record<string, string>;
  connectors: { connector_id: string; mode: string; distance_m: number }[];
  journey_count: number; passed_count: number; failed_count: number;
  journeys: {
    journey_id: string; start: [string, number, number];
    goal: [string, number, number]; require_alternate: boolean;
    primary: ForgeEpicRouteWitness; alternate: ForgeEpicRouteWitness | null;
    passed: boolean; failure: string | null;
  }[];
  receipt_sha256: string; verified_against_authoritative_source: true;
  native_engine_executed: false; transport_actions_applied: false;
  release_certified: false; source_reference_only: true;
};
export async function auditForgeEpicRoutes(
  projectId: string, body: ForgeEpicRouteRequest,
): Promise<ForgeEpicRouteAudit> {
  if (!body || typeof body !== 'object' || Array.isArray(body)
      || Object.keys(body).length !== 3
      || !['layer_ids', 'connectors', 'itineraries'].every(key => Object.prototype.hasOwnProperty.call(body, key))
      || !Array.isArray(body.layer_ids) || body.layer_ids.length < 1 ||
      body.layer_ids.length > 8 || new Set(body.layer_ids).size !== body.layer_ids.length ||
      body.layer_ids.some(id => typeof id !== 'string' || !id || id.length > 128) ||
      !Array.isArray(body.connectors) || body.connectors.length > 64 ||
      !Array.isArray(body.itineraries) || body.itineraries.length < 1 ||
      body.itineraries.length > 32)
    throw new Error('Epic route audit requires 1..8 unique layers, <=64 transfers, and 1..32 journeys.');
  const result = await data(api.post<ForgeEpicRouteAudit>(
    route(projectId) + '/epic-routes/audit', body, options()
  ), 'Could not replay Epic multi-layer itineraries from the saved project.');
  const witness = (value: ForgeEpicRouteWitness | null): value is ForgeEpicRouteWitness =>
    !!value && typeof value.reachable === 'boolean'
      && (value.path_sha256 === null || SHA.test(value.path_sha256))
      && Array.isArray(value.sample) && value.sample.length <= 128
      && typeof value.sample_truncated === 'boolean'
      && (value.reachable ? Number.isSafeInteger(value.steps) && Number(value.steps) >= 1
          && SHA.test(String(value.path_sha256)) && value.sample.length >= 2
        : value.steps === null && value.path_sha256 === null && value.sample.length === 0)
      && value.sample.every(node =>
        Array.isArray(node) && node.length === 3 && typeof node[0] === 'string'
        && Number.isSafeInteger(node[1]) && Number.isSafeInteger(node[2]))
      && Number.isSafeInteger(value.transfers) && value.transfers >= 0
      && Array.isArray(value.connector_ids) && value.connector_ids.length === value.transfers
      && value.connector_ids.every(id => typeof id === 'string' && body.connectors.some(item => item.connector_id === id));
  if (!result || result.schema !== 'skeleton.forge.epic_interlayer_reference.v1'
      || result.project_id !== projectId || !SHA.test(result.project_sha256)
      || !SHA.test(result.receipt_sha256) || !Number.isSafeInteger(result.source_version) || result.source_version < 1
      || result.source_reference_only !== true
      || result.native_engine_executed !== false
      || result.transport_actions_applied !== false
      || result.release_certified !== false
      || result.verified_against_authoritative_source !== true
      || !Array.isArray(result.layer_ids) || !Array.isArray(result.connectors)
      || result.layer_ids.length !== body.layer_ids.length
      || result.layer_ids.some((id, index) => id !== body.layer_ids[index])
      || !result.layer_source_sha256 || typeof result.layer_source_sha256 !== 'object'
      || Object.keys(result.layer_source_sha256).length !== body.layer_ids.length
      || body.layer_ids.some(id => !SHA.test(result.layer_source_sha256[id]))
      || result.connectors.length !== body.connectors.length
      || result.connectors.some((item, index) => !object(item) || item.connector_id !== body.connectors[index].connector_id
          || item.mode !== body.connectors[index].mode || !Number.isFinite(item.distance_m) || item.distance_m < 0)
      || !Array.isArray(result.journeys)
      || result.journeys.length !== body.itineraries.length
      || result.journeys.some(item => !object(item))
      || result.journey_count !== body.itineraries.length
      || !Number.isSafeInteger(result.passed_count) || result.passed_count < 0
      || !Number.isSafeInteger(result.failed_count) || result.failed_count < 0
      || result.passed_count + result.failed_count !== result.journey_count
      || result.passed_count !== result.journeys.filter(j => j.passed === true).length
      || result.journeys.some((j, index) => typeof j.passed !== 'boolean'
          || j.journey_id !== body.itineraries[index].journey_id
          || j.require_alternate !== body.itineraries[index].require_alternate
          || JSON.stringify(j.start) !== JSON.stringify([body.itineraries[index].start.layer, body.itineraries[index].start.x, body.itineraries[index].start.y])
          || JSON.stringify(j.goal) !== JSON.stringify([body.itineraries[index].goal.layer, body.itineraries[index].goal.x, body.itineraries[index].goal.y])
          || !witness(j.primary)
          || (j.require_alternate ? !witness(j.alternate) : j.alternate !== null)
          || j.passed !== (j.primary.reachable && (!j.require_alternate || j.alternate?.reachable === true)))) {
    throw new ChatClientError('Epic multi-layer route report failed replay contract checks.',
      {kind: 'protocol', retryable: false});
  }
  return result;
}

/** Source-tile route replay. This checks deterministic reference movement,
 * not native engine execution or shipping-grade playthrough certification. */
export type ForgeRouteScenario = {
  scenario_id: string; layer: string; start: [number, number];
  goal: [number, number]; require_alternate: boolean;
};
export type ForgeRouteWitness = {
  reachable: boolean; steps: number | null; path_sha256: string | null;
  path_sample: [number, number][]; sample_truncated: boolean;
};
export type ForgeRouteAudit = {
  schema: 'skeleton.forge.route_playthrough_assurance.v1';
  project_id: string; project_sha256: string; source_version: number;
  scenario_count: number; passed_count: number; failed_count: number;
  scenarios: (ForgeRouteScenario & {
    source_layer_sha256: string; primary: ForgeRouteWitness;
    alternate: ForgeRouteWitness | null; passed: boolean; failure: string | null;
  })[];
  receipt_sha256: string;
  verified_against_authoritative_source: true;
  reference_source_replay: true;
  native_engine_executed: false; release_certified: false;
};
function boundedTilePoint(point: readonly number[]): boolean {
  return Array.isArray(point) && point.length === 2 &&
    point.every(value => Number.isInteger(value) && value >= 0 && value <= 255);
}
function checkRouteWitness(value: unknown): value is ForgeRouteWitness {
  if (!object(value) || typeof value.reachable !== 'boolean'
      || typeof value.sample_truncated !== 'boolean'
      || !Array.isArray(value.path_sample) || value.path_sample.length > 256
      || !value.path_sample.every(boundedTilePoint)) return false;
  return value.reachable
    ? Number.isSafeInteger(value.steps) && Number(value.steps) >= 1
      && typeof value.path_sha256 === 'string' && SHA.test(value.path_sha256)
      && value.path_sample.length >= 2
    : value.steps === null && value.path_sha256 === null && value.path_sample.length === 0;
}
export async function auditForgeRoutes(
  projectId: string, scenarios: ForgeRouteScenario[], signal?: AbortSignal,
): Promise<ForgeRouteAudit> {
  if (!Array.isArray(scenarios) || scenarios.length < 1 || scenarios.length > 100 ||
      scenarios.some(row => !object(row) || typeof row.scenario_id !== 'string'
        || !/^[A-Za-z][A-Za-z0-9_-]{0,63}$/.test(row.scenario_id) ||
        typeof row.layer !== 'string' || row.layer.length < 1 || row.layer.length > 128 ||
        !boundedTilePoint(row.start) || !boundedTilePoint(row.goal) ||
        (row.start[0] === row.goal[0] && row.start[1] === row.goal[1]) ||
        typeof row.require_alternate !== 'boolean') ||
      new Set(scenarios.map(row => row.scenario_id)).size !== scenarios.length) {
    throw new ChatClientError('Invalid bounded source-route inspection request.',
      { kind: 'protocol', retryable: false });
  }
  const requested: ForgeRouteScenario[] = scenarios.map(row => ({
    scenario_id: row.scenario_id, layer: row.layer,
    start: [row.start[0], row.start[1]], goal: [row.goal[0], row.goal[1]],
    require_alternate: row.require_alternate,
  }));
  const report = await data(api.post<ForgeRouteAudit>(
    route(projectId) + '/routes/audit', {scenarios: requested}, options(undefined, signal)),
    'Could not verify authored routes.');
  if (!report || report.schema !== 'skeleton.forge.route_playthrough_assurance.v1' ||
      report.project_id !== projectId || !SHA.test(report.project_sha256) ||
      !SHA.test(report.receipt_sha256) || !Number.isSafeInteger(report.source_version) || report.source_version < 1 ||
      !Number.isSafeInteger(report.passed_count) || report.passed_count < 0 ||
      !Number.isSafeInteger(report.failed_count) || report.failed_count < 0 ||
      report.scenario_count !== requested.length ||
      report.passed_count + report.failed_count !== report.scenario_count ||
      report.verified_against_authoritative_source !== true ||
      report.reference_source_replay !== true ||
      report.native_engine_executed !== false || report.release_certified !== false ||
      !Array.isArray(report.scenarios) || report.scenarios.length !== requested.length ||
      report.scenarios.some((entry, index) => !object(entry) || entry.scenario_id !== requested[index].scenario_id ||
        entry.layer !== requested[index].layer ||
        entry.require_alternate !== requested[index].require_alternate ||
        !boundedTilePoint(entry.start) || !boundedTilePoint(entry.goal) ||
        entry.start.join(',') !== requested[index].start.join(',') ||
        entry.goal.join(',') !== requested[index].goal.join(',') ||
        !SHA.test(entry.source_layer_sha256) ||
        !checkRouteWitness(entry.primary) ||
        (entry.require_alternate
          ? !checkRouteWitness(entry.alternate)
          : entry.alternate !== null) ||
        typeof entry.passed !== 'boolean' ||
        entry.passed !== (entry.primary.reachable && (!entry.require_alternate || entry.alternate?.reachable === true))) ||
      report.passed_count !== report.scenarios.filter(entry => entry.passed).length) {
    throw new ChatClientError('Forge route replay returned inconsistent or unverified evidence.',
      { kind: 'protocol', retryable: false });
  }
  return report;
}

export type ForgeSagaRank = {
  rank: number; saga: string; path: string; quality_score: number;
  quality_max: number; quality_kind: string; words: number; characters: number;
  bytes: number; content_sha256: string; criteria: Record<string, boolean>;
};
export type ForgeSagaRanking = {
  schema: 'skeleton.forge.saga_handbook_ranking.v1';
  sort: 'quality' | 'length';
  scope: 'ten_rendered_saga_variants_for_one_exact_epoch_context';
  compared: 10; items: ForgeSagaRank[];
};

/** Strict client contract for an actually rendered source-grounded Saga manual. */
export async function readForgeSagaHandbook(
  domain: string, treatment: string, director: string, worldline: string,
  phase: string, campaign: string, chronicle: string, epoch: string, saga: string,
): Promise<{ markdown: string; score: number; words: number }> {
  const parts = [domain, treatment, director, worldline, phase, campaign, chronicle, epoch, saga];
  if (parts.some(part => !/^[a-z][a-z_]{0,40}$/.test(part)))
    throw new Error('Invalid exact source-backed saga identity.');
  const book = await data(api.get<{schema: string; markdown: string; content_sha256: string;
    quality_score: number; words: number; covered_commands: number}>(
    ROOT + '/saga-handbooks/' + parts.map(encodeURIComponent).join('/'), options()),
    'Unable to read original-game saga documentation.');
  if (!book || book.schema !== 'skeleton.forge.saga_handbook.v1'
      || !SHA.test(book.content_sha256) || book.covered_commands !== 5000
      || typeof book.markdown !== 'string' || book.markdown.length > 384000
      || !Number.isSafeInteger(book.words) || book.words < 1
      || !Number.isFinite(book.quality_score) || book.quality_score < 0
      || book.quality_score > 100)
    throw new Error('Saga handbook failed source protocol checks.');
  return {markdown: book.markdown, score: book.quality_score, words: book.words};
}

export async function rankForgeSagaHandbooks(
  domain: string, treatment: string, director: string, worldline: string,
  phase: string, campaign: string, chronicle: string, epoch: string,
  sort: 'quality' | 'length' = 'quality',
): Promise<ForgeSagaRanking> {
  const parts = [domain, treatment, director, worldline, phase, campaign, chronicle, epoch];
  if (parts.some(part => !/^[a-z][a-z_]{0,40}$/.test(part)))
    throw new Error('Invalid exact comparison context for Saga manuals.');
  const ranking = await data(api.get<ForgeSagaRanking>(
    ROOT + '/saga-handbooks/rank/' + parts.map(encodeURIComponent).join('/')
      + '?sort=' + sort, options()), 'Unable to rank real saga manuscripts.');
  if (!ranking || ranking.schema !== 'skeleton.forge.saga_handbook_ranking.v1'
      || ranking.scope !== 'ten_rendered_saga_variants_for_one_exact_epoch_context'
      || ranking.sort !== sort || ranking.compared !== 10
      || !Array.isArray(ranking.items) || ranking.items.length !== 10
      || ranking.items.some(item => !SHA.test(item.content_sha256)
        || !Number.isFinite(item.quality_score) || item.quality_score < 0
        || item.quality_score > 100 || !Number.isSafeInteger(item.words)
        || item.words < 1))
    throw new Error('Saga manuscript ranking failed protocol validation.');
  return ranking;
}

export type ForgeEpicRank = {
  rank: number; epic: string; path: string;
  quality_score: number; quality_max: number; quality_kind: string;
  words: number; characters: number; bytes: number; content_sha256: string;
  criteria: Record<string, boolean>;
};
export type ForgeEpicRanking = {
  schema: 'skeleton.forge.epic_handbook_ranking.v1';
  sort: 'quality' | 'length';
  scope: 'ten_actually_rendered_epic_variants_with_exact_saga_context';
  compared: 10; items: ForgeEpicRank[];
};

export async function readForgeEpicHandbook(
  domain: string, treatment: string, director: string, worldline: string,
  phase: string, campaign: string, chronicle: string, epoch: string,
  saga: string, epic: string,
): Promise<{ markdown: string; score: number; words: number }> {
  const parts = [domain, treatment, director, worldline, phase,
    campaign, chronicle, epoch, saga, epic];
  if (parts.some(p => !/^[a-z][a-z_]{0,40}$/.test(p)))
    throw new Error('Exact registered Epic manual identity required.');
  const doc = await data(api.get<{
    schema: string; markdown: string; content_sha256: string;
    quality_score: number; words: number; covered_commands: number;
  }>(ROOT + '/epic-handbooks/' + parts.map(encodeURIComponent).join('/'),
     options()), 'Unable to read Epic world-production handbook.');
  if (!doc || doc.schema !== 'skeleton.forge.epic_handbook.v1'
      || !SHA.test(doc.content_sha256) || doc.covered_commands !== 5000
      || typeof doc.markdown !== 'string' || doc.markdown.length > 512000
      || !Number.isFinite(doc.quality_score) || doc.quality_score < 0
      || doc.quality_score > 100 || !Number.isSafeInteger(doc.words) || doc.words < 1)
    throw new Error('Epic handbook failed typed integrity checks.');
  return {markdown: doc.markdown, score: doc.quality_score, words: doc.words};
}

export async function rankForgeEpicHandbooks(
  domain: string, treatment: string, director: string, worldline: string,
  phase: string, campaign: string, chronicle: string, epoch: string,
  saga: string, sort: 'quality' | 'length' = 'quality',
): Promise<ForgeEpicRanking> {
  const parts = [domain, treatment, director, worldline, phase,
    campaign, chronicle, epoch, saga];
  if (parts.some(p => !/^[a-z][a-z_]{0,40}$/.test(p)))
    throw new Error('Exact context needed for Epic manual comparison.');
  const response = await data(api.get<ForgeEpicRanking>(
    ROOT + '/epic-handbooks/rank/' + parts.map(encodeURIComponent).join('/')
      + '?sort=' + sort, options()), 'Unable to compare Epic manuals.');
  if (!response || response.schema !== 'skeleton.forge.epic_handbook_ranking.v1'
      || response.scope !== 'ten_actually_rendered_epic_variants_with_exact_saga_context'
      || response.compared !== 10 || response.sort !== sort
      || !Array.isArray(response.items) || response.items.length !== 10
      || response.items.some(item => !SHA.test(item.content_sha256)
        || !Number.isFinite(item.quality_score) || item.quality_score < 0
        || item.quality_score > 100 || !Number.isSafeInteger(item.words)
        || item.words < 1))
    throw new Error('Epic handbook ranking violates strict source contract.');
  return response;
}
