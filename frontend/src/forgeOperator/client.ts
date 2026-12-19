/**
 * App routes and authenticated Forge gateway calls share the app session.
 * A caller-supplied request seal selects the engine directly for that call.
 */
import api, { type ApiResult } from '../utils/apiClient';
import { GATEWAY_PREFIX } from '../forgeGateway/client';
import { newIdempotencyKey } from '../forgeGateway/model';
import { SKELETON_API_BASE } from '../utils/apiBase';
import { toOperatorError, type OperatorError, type OperatorErrorOptions } from './errors';
import type {
  Beat,
  BuildPlan,
  ComposeResult,
  EngineIntakeRequest,
  EngineRunPayload,
  EngineRunRequest,
  EraRow,
  GenerationRow,
  PlanRequest,
  WalkPreview,
} from './types';
import type { CockpitResult, RunPayload, RunRequest } from '../skeletonForge/types';

export const APP_SKELETON_API = '/api/skeleton';
export const ENGINE_API_V1 = '/api/v1';

export type SealHeaders = {
  /** Minted `x-gf-seal` — never hardcoded; caller supplies. */
  seal?: string | null;
  /** Optional charter actor weight (`x-gf-actor-weight`). */
  actorWeight?: number | string | null;
};

export type ClientOpts = {
  signal?: AbortSignal;
  timeoutMs?: number;
  headers?: Record<string, string>;
  retries?: number;
};

/** Join `/api/skeleton` with a relative route (`eras` or `/eras`). */
export function skeletonPath(route: string): string {
  const suffix = route.startsWith('/') ? route : `/${route}`;
  return `${APP_SKELETON_API}${suffix}`;
}

/**
 * Absolute engine URL: `base` + `/api/v1/...`.
 * Pass `SKELETON_API_BASE` (or any override) as `base` — helpers stay pure.
 */
export function enginePath(base: string, route: string): string {
  const root = String(base || '').replace(/\/+$/, '');
  let path = route.startsWith('/') ? route : `/${route}`;
  if (!path.startsWith('/api/')) {
    path = `${ENGINE_API_V1}${path.startsWith('/') ? path : `/${path}`}`;
  }
  return `${root}${path}`;
}

/** Merge optional seal / actor-weight into request headers (no secrets inlined). */
export function mergeSealHeaders(
  seal: SealHeaders | null | undefined,
  extra?: Record<string, string> | null,
): Record<string, string> {
  const out: Record<string, string> = { ...(extra || {}) };
  const token = seal?.seal == null ? '' : String(seal.seal).trim();
  if (token) out['x-gf-seal'] = token;
  if (seal?.actorWeight != null && seal.actorWeight !== '') {
    out['x-gf-actor-weight'] = String(seal.actorWeight);
  }
  return out;
}

/** Shape a plan/walk body; drops empty optional fields. */
export function buildPlanBody(req: PlanRequest = {}): Record<string, unknown> {
  const body: Record<string, unknown> = {};
  if (req.vision != null && req.vision !== '') body.vision = String(req.vision).slice(0, 4000);
  if (req.era != null && req.era !== '') body.era = req.era;
  if (req.blend && Array.isArray(req.blend) && req.blend.length >= 2) {
    body.blend = [String(req.blend[0]), String(req.blend[1])];
  }
  if (typeof req.t === 'number' && Number.isFinite(req.t)) body.t = req.t;
  return body;
}

/** Body for `POST /api/v1/gameforge/run` (defaults match the engine). */
export function buildRunBody(req: EngineRunRequest): Record<string, unknown> {
  const body: Record<string, unknown> = {
    vision: String(req.vision || '').slice(0, 4000),
    target: req.target,
    playtest: req.playtest,
    repair_mode: req.repair_mode,
    include_files: req.include_files === true,
  };
  if (req.era) body.era = req.era;
  if (req.archetype) body.archetype = req.archetype;
  if (req.answers && typeof req.answers === 'object') body.answers = req.answers;
  return body;
}

/** Body for `POST /api/v1/gameforge/intake`. */
export function buildIntakeBody(req: EngineIntakeRequest): Record<string, unknown> {
  const body: Record<string, unknown> = {
    answers: req.answers && typeof req.answers === 'object' ? req.answers : {},
    ...(req.include_files === true ? { include_files: true } : {}),
    target: req.target,
    playtest: req.playtest,
    repair_mode: req.repair_mode,
  };
  if (req.archetype) body.archetype = req.archetype;
  return body;
}

/** Fold an ApiResult failure into an OperatorError (sealed routes by default). */
export function operatorErrorFromApi(
  result: Pick<ApiResult<unknown>, 'ok' | 'status' | 'error' | 'data' | 'rid'> | null | undefined,
  opts: OperatorErrorOptions = {},
): OperatorError | null {
  if (!result || result.ok) return null;
  return toOperatorError(
    { status: result.status, error: result.error, data: result.data, rid: result.rid },
    opts,
  );
}

// ── Application backend (`API_BASE` /api/skeleton/*) ───────────────────

export function fetchEras(opts: ClientOpts = {}): Promise<ApiResult<{ eras: EraRow[]; count: number }>> {
  return api.get(skeletonPath('/eras'), {
    signal: opts.signal,
    timeoutMs: opts.timeoutMs ?? 15000,
    headers: opts.headers,
    cacheKey: 'forge-op:eras',
    cacheTtlMs: 300000,
  });
}

export function fetchBeats(opts: ClientOpts = {}): Promise<ApiResult<{ beats: Beat[] }>> {
  return api.get(skeletonPath('/beats'), {
    signal: opts.signal,
    timeoutMs: opts.timeoutMs ?? 10000,
    headers: opts.headers,
    cacheKey: 'forge-op:beats',
    cacheTtlMs: 300000,
  });
}

export function fetchGenerations(opts: ClientOpts = {}): Promise<ApiResult<{ generations: GenerationRow[]; count: number }>> {
  return api.get(skeletonPath('/generations'), {
    signal: opts.signal,
    timeoutMs: opts.timeoutMs ?? 10000,
    headers: opts.headers,
    cacheKey: 'forge-op:generations',
    cacheTtlMs: 300000,
  });
}

export function composeVision(vision: string, opts: ClientOpts = {}): Promise<ApiResult<ComposeResult>> {
  return api.post(
    skeletonPath('/compose'),
    { vision: String(vision || '').slice(0, 4000) },
    { signal: opts.signal, timeoutMs: opts.timeoutMs ?? 12000, headers: opts.headers, retries: opts.retries ?? 0 },
  );
}

export function runAppForge(req: RunRequest, opts: ClientOpts = {}): Promise<ApiResult<RunPayload>> {
  return api.post(
    skeletonPath('/run'),
    { ...req, include_files: req.target === 'godot' && req.include_files === true },
    { signal: opts.signal, timeoutMs: opts.timeoutMs ?? 180000, headers: opts.headers, retries: opts.retries ?? 0 },
  );
}

export function planBuild(req: PlanRequest = {}, opts: ClientOpts = {}): Promise<ApiResult<BuildPlan>> {
  return api.post(
    skeletonPath('/plan'),
    buildPlanBody(req),
    { signal: opts.signal, timeoutMs: opts.timeoutMs ?? 30000, headers: opts.headers, retries: opts.retries ?? 0 },
  );
}

export function walkPreview(req: PlanRequest = {}, opts: ClientOpts = {}): Promise<ApiResult<WalkPreview>> {
  return api.post(
    skeletonPath('/walk'),
    buildPlanBody(req),
    { signal: opts.signal, timeoutMs: opts.timeoutMs ?? 60000, headers: opts.headers, retries: opts.retries ?? 0 },
  );
}

export function sendAppCockpit(command: string, opts: ClientOpts = {}): Promise<ApiResult<CockpitResult>> {
  return api.post(
    skeletonPath('/cockpit'),
    { command },
    { signal: opts.signal, timeoutMs: opts.timeoutMs ?? 20000, headers: opts.headers, retries: opts.retries ?? 0 },
  );
}

/** Structured targets return one text document. A Godot ZIP is never inferred
 * from a successful JSON/YAML run or from an arbitrary server-supplied path. */
async function verifiedBlueprint(data: EngineRunPayload, target: 'json' | 'yaml'): Promise<boolean> {
  const receipt = data.structured_export;
  const path = `blueprint.${target}`;
  const text = data.files?.[path];
  if (!receipt || receipt.target !== target || receipt.path !== path ||
      data.ledger?.valid !== true || data.forge?.verification?.accepted !== true ||
      data.run?.succeeded !== true || !Array.isArray(data.run.stages) ||
      !data.run.stages.some(row => row?.name === 'seal' && row.status === 'SUCCEEDED') ||
      !data.files || Object.keys(data.files).length !== 1 || data.file_names?.length !== 1 || data.file_names[0] !== path ||
      typeof text !== 'string' || !text.length || text.length > 262144 || receipt.bytes > 262144 ||
      !/^[0-9a-f]{64}$/.test(receipt.sha256)) return false;
  try {
    if (new TextEncoder().encode(text).length !== receipt.bytes) return false;
    const { CryptoDigestAlgorithm, digestStringAsync } = await import('expo-crypto');
    return await digestStringAsync(CryptoDigestAlgorithm.SHA256, text) === receipt.sha256;
  } catch { return false; }
}

// Pick the destination once, before dispatch. A timeout, 401 or server error
// never permits retrying the build against the other authority.
async function postOperatorBuild(
  operation: 'run' | 'intake',
  body: Record<string, unknown>,
  seal: SealHeaders | null | undefined,
  opts: ClientOpts,
): Promise<ApiResult<EngineRunPayload>> {
  const token = seal?.seal?.trim();
  let path = `${GATEWAY_PREFIX}/gameforge/${operation}`;
  if (token) {
    // A missing engine base would turn enginePath into an app-relative URL.
    // Never send an operator credential to that implicit fallback.
    try {
      const base = new URL(SKELETON_API_BASE);
      if (!['http:', 'https:'].includes(base.protocol) || base.username || base.password ||
          base.pathname !== '/' || base.search || base.hash) throw new Error();
      path = enginePath(base.origin, `gameforge/${operation}`);
    } catch {
      return { ok: false, status: 0, data: null, error: 'engine_unconfigured', rid: null };
    }
  }

  // Only the app session can supply app credentials. Likewise, a custom
  // options header must never select the engine or override caller identity.
  const headers: Record<string, string> = {};
  for (const [name, value] of Object.entries(opts.headers ?? {})) {
    if (name.toLowerCase() === 'x-request-id') headers['X-Request-Id'] = value;
    if (name.toLowerCase() === 'idempotency-key') headers['Idempotency-Key'] = value;
  }
  const result = await api.post<EngineRunPayload>(path, body, {
    signal: opts.signal,
    timeoutMs: opts.timeoutMs ?? 30_000,
    headers: token ? mergeSealHeaders(seal, headers) : headers,
    idempotencyKey: headers['Idempotency-Key'] || newIdempotencyKey(),
    retries: 0,
    rejectRedirects: true,
  });
  // A misconfigured web proxy can return a 200 HTML shell. Accept only an
  // actual operator report, retaining explicit pipeline failures for review.
  if (result.ok && (result.status !== 200 || typeof result.data?.succeeded !== 'boolean' ||
      (!token && result.data.gateway?.schema !== 'skeleton.forge_gateway.v1') ||
      (operation === 'intake' && typeof result.data.intake?.vision !== 'string'))) {
    return { ...result, ok: false, data: null, error: 'invalid_forge_report' };
  }
  if (result.ok && result.data?.succeeded && body.include_files === true &&
      (body.target === 'json' || body.target === 'yaml')) {
    const verified = await verifiedBlueprint(result.data, body.target);
    if (opts.signal?.aborted) return { ok: false, status: 0, data: null, error: 'aborted', rid: result.rid };
    if (!verified) return { ...result, ok: false, data: null, error: 'invalid_blueprint' };
  }
  return result;
}

export function engineRun(
  req: EngineRunRequest,
  seal?: SealHeaders | null,
  opts: ClientOpts = {},
): Promise<ApiResult<EngineRunPayload>> {
  return postOperatorBuild('run', buildRunBody(req), seal, opts);
}

export function engineIntake(
  req: EngineIntakeRequest,
  seal?: SealHeaders | null,
  opts: ClientOpts = {},
): Promise<ApiResult<EngineRunPayload>> {
  return postOperatorBuild('intake', buildIntakeBody(req), seal, opts);
}
