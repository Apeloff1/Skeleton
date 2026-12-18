/** Editable design settings only. Never serialize a submission, receipt or approval. */
import { normalisePresetState } from './designPresets';
import { buildRunRequest, INITIAL_STATE, type QuestionnaireState } from './questionnaire';
import type { ForgeProject, SavedForgeJob, SavedForgeRequest } from './durableForgeClient';
import type { RunRequest } from './types';

type SourceSettings = Pick<QuestionnaireState,
  'vision' | 'beats' | 'instruments' | 'options' | 'quest' | 'playable' | 'galaxyProfile'>;

export type SourceDraft = {
  version: number;
  updatedAt: number;
  settings: SourceSettings;
};

export const SOURCE_DRAFT_LIMIT = 270_000;
const schema = 'skeleton.forge.local_source_draft.v1';
const secrets = /(?:\b(?:bearer|basic)\s+[a-z0-9._+/=-]{8,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-[a-z0-9_-]{16,}|gh[pousr]_[a-z0-9]{20,}|eyJ[\w-]+\.[\w-]+\.[\w-]+)|\b[\w-]+\.[\w-]+\.\d{8,}\.[a-f\d]{64}\b|\b(?:password|passphrase|secret|authorization|access[_-]?token|api[_-]?key|x-gf-seal)\s*[:=]|https?:\/\/[^\s/@]+:[^\s/@]+@)/i;
const restrictedKey = /(?:^|[_.-])(?:authorization|password|passphrase|private[_-]?key|secret|credential|bearer|api[_-]?key|token|seal|cookie|idempotency|provider|headers?)(?:$|[_.-])/i;

function refuse(): never {
  throw new Error('This source draft contains unsupported settings. Review the brief and remove any credentials.');
}

function checkPrivateData(value: unknown, depth = 0): void {
  if (depth > 16) refuse();
  if (typeof value === 'string' && secrets.test(value)) refuse();
  if (value && typeof value === 'object') {
    for (const [key, child] of Object.entries(value)) {
      if (restrictedKey.test(key)) refuse();
      checkPrivateData(child, depth + 1);
    }
  }
}

/** Reuse the questionnaire's bounds, available playable scenes and startup rules. */
export function sourceEditorState(settings: SourceSettings): QuestionnaireState {
  const state = normalisePresetState({ ...INITIAL_STATE, ...settings, brief: {}, galaxyGenre: null,
    playtest: 'off', sourceExport: { enabled: false } });
  if (state.options.target !== 'godot' || (state.options.era?.length ?? 0) > 80
      || (state.options.generation?.length ?? 0) > 80
      || Object.entries(state.beats).some(([key, value]) => key.length > 48 || value.length > 80)) refuse();
  return state;
}

export function editSourceRequest(input: RunRequest | SavedForgeRequest): QuestionnaireState {
  // Blended worlds have no lossless questionnaire equivalent. They remain
  // available through the original exact-brief action.
  if (input.target !== 'godot' || ('blend' in input && input.blend != null)
      || ('project_root' in input && input.project_root != null) || ('overwrite' in input && input.overwrite)
      || (!input.playable_content && (input.playable_archetype || input.playable_main_scene))) refuse();
  return sourceEditorState({
    vision: input.vision,
    beats: input.answers,
    instruments: input.operator_axes ?? {},
    options: { archetype: input.archetype, target: 'godot', era: input.era ?? null, generation: input.generation ?? null },
    galaxyProfile: input.galaxy_profile ?? null,
    quest: { enabled: input.quest_content ?? false, length: input.quest_length ?? 3 },
    playable: { enabled: input.playable_content ?? false, mode: input.playable_archetype ?? undefined,
      launch: input.playable_main_scene ?? false },
  });
}

export function sourceSettings(editor: QuestionnaireState): SourceSettings {
  const { vision, beats, instruments, options, quest, playable, galaxyProfile } = sourceEditorState(editor);
  const settings = { vision, beats, instruments, options, quest, playable, galaxyProfile };
  checkPrivateData(settings);
  if (JSON.stringify(buildRunRequest(sourceEditorState(settings))).length > 261_900) refuse();
  return settings;
}

export function encodeSourceDraft(owner: string, draft: SourceDraft): string {
  if (!/^[a-f0-9]{64}$/.test(owner) || !Number.isSafeInteger(draft.version) || draft.version < 1
      || !Number.isSafeInteger(draft.updatedAt) || draft.updatedAt < 1 || draft.updatedAt > 8640000000000000) refuse();
  const settings = sourceSettings(sourceEditorState(draft.settings));
  const raw = JSON.stringify({ schema, owner, version: draft.version, updatedAt: draft.updatedAt, settings });
  if (raw.length > SOURCE_DRAFT_LIMIT) refuse();
  return raw;
}

export function decodeSourceDraft(owner: string, raw: string): SourceDraft {
  if (!raw || raw.length > SOURCE_DRAFT_LIMIT) refuse();
  const parsed: unknown = JSON.parse(raw);
  if (!parsed || typeof parsed !== 'object' || !('settings' in parsed)) refuse();
  // Exact canonical encoding rejects extra keys, duplicate properties, account
  // transplants, implicit defaults, and any persisted authority.
  const draft = parsed as SourceDraft;
  if (encodeSourceDraft(owner, draft) !== raw) refuse();
  return { version: draft.version, updatedAt: draft.updatedAt, settings: draft.settings };
}

type ProjectRef = Pick<ForgeProject, 'project_id' | 'version' | 'tree_digest'>;

export function sourceProjectKey(project: ProjectRef): string {
  if (!/^[a-z0-9][a-z0-9_-]{0,127}$/i.test(project.project_id)
      || !Number.isSafeInteger(project.version) || project.version < 1
      || (project.tree_digest !== undefined && !/^[a-f0-9]{64}$/.test(project.tree_digest))) refuse();
  return JSON.stringify([project.project_id, project.version, project.tree_digest ?? null]);
}

// A different saved brief starts a fresh editor and requires a new review,
// even when two builds belong to the same project revision.
export function sourceEditorKey(project: ProjectRef, epoch: number,
  saved: Pick<SavedForgeJob, 'job_id' | 'request_digest'> | null): string {
  return JSON.stringify([epoch, sourceProjectKey(project), saved?.job_id, saved?.request_digest]);
}

/** Volatile comparison only. A change to any submitted field invalidates the review. */
export function sourceReviewKey(project: ProjectRef, epoch: number, request: RunRequest | SavedForgeRequest): string {
  return JSON.stringify([epoch, sourceProjectKey(project), request]);
}

export function matchesSourceReview(project: ProjectRef, current: ProjectRef): boolean {
  return project.project_id === current.project_id && project.version === current.version
    && project.tree_digest === current.tree_digest;
}
