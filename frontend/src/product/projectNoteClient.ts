/** Explicit, project-scoped reads and writes. Note text never enters conversation submissions. */
import { CryptoDigestAlgorithm, digest, randomUUID } from 'expo-crypto';
import { playableChallengeBytes } from '../skeletonForge/sourceArchive';
import { getAuthEpoch, getAuthToken } from '../auth/gameforgeAuth';
import api, { type ApiResult } from '../utils/apiClient';
import { validPlaytestCatalog, type PlaytestCatalog } from './manualPlaytest';
import {
  buildSelection, matchesChallenge, matchesMechanicGame, mechanicInput, validMechanics, validPreview,
  type MechanicCatalog, type MechanicFamily, type MechanicGame, type MechanicGameReply,
  type MechanicGenre, type MechanicPreview, type MechanicRun,
} from './mechanics';

const MECHANICS = '/api/game-studio-tools/mechanics';
const ROOT = '/api/memory-engine/context';
const KEY = /^[a-z0-9][a-z0-9_.-]{0,63}$/i;
const ID = /^[a-f0-9]{64}$/;

export interface NoteFields {
  pipeline: string;
  context: string;
  code_snippets: string[];
  decisions: string[];
}

export type NewNote = NoteFields & { request_id: string };
export type SavedNote = NoteFields & {
  timestamp: string; session_id: string; excerpt?: string; relevance?: number;
};

export class ProjectNoteError extends Error {
  constructor(message: string, readonly status = 0) { super(message); }
}

function check(condition: unknown): asserts condition {
  if (!condition) throw new ProjectNoteError('Could not verify the reply. Check saved notes before trying again.');
}

function bytes(value: string) {
  try { return encodeURIComponent(value).replace(/%[a-f\d]{2}/gi, '_').length; }
  catch { return Infinity; }
}

function checkProject(project: string) {
  if (!KEY.test(project)) throw new ProjectNoteError('Start with a letter or digit. Use up to 64 letters, digits, dots, dashes or underscores.');
}

function validText(value: unknown, limit: number): value is string {
  return typeof value === 'string' && !!value.trim() && [...value].length <= limit;
}

function content(note: NoteFields) {
  return [note.context, ...note.code_snippets, ...note.decisions].join('\n\n');
}

function validFields(note: NoteFields) {
  return validText(note.context, 4096)
    && Array.isArray(note.code_snippets) && note.code_snippets.length <= 6 && note.code_snippets.every(line => validText(line, 2048))
    && Array.isArray(note.decisions) && note.decisions.length <= 8 && note.decisions.every(line => validText(line, 512))
    && bytes(content(note)) <= 8192;
}

export function newProjectNote(project: string, context: string, code: string, decision: string): NewNote {
  checkProject(project);
  const fields = { pipeline: project, context: context.trim(), code_snippets: code.trim() ? [code] : [], decisions: decision.trim() ? [decision.trim()] : [] };
  if (!validFields(fields)) throw new ProjectNoteError('Write a note and keep all fields under 8,192 UTF-8 bytes combined.');
  return { ...fields, request_id: randomUUID() };
}

function verifiedNote(row: SavedNote, project: string, match = false) {
  check(row && row.pipeline === project && typeof row.session_id === 'string' && ID.test(row.session_id)
    && typeof row.timestamp === 'string' && Number.isFinite(Date.parse(row.timestamp)) && validFields(row));
  if (match) check(validText(row.excerpt, 240) && content(row).includes(row.excerpt)
    && typeof row.relevance === 'number' && row.relevance >= -1 && row.relevance <= 1);
  return { pipeline: row.pipeline, session_id: row.session_id, timestamp: row.timestamp,
    context: row.context, code_snippets: row.code_snippets, decisions: row.decisions,
    ...(match ? { excerpt: row.excerpt, relevance: row.relevance } : {}) };
}

export function projectNoteClient(project: string, epoch: number, signal: AbortSignal) {
  checkProject(project);
  const opts = { signal, retries: 0, rejectRedirects: true, maxResponseChars: 512 * 1024, timeoutMs: 30000 };
  const current = () => {
    if (signal.aborted || epoch !== getAuthEpoch() || !getAuthToken()) {
      throw new ProjectNoteError('Sign in again before accessing private notes.', 401);
    }
  };
  current();
  function result<T>(reply: ApiResult<T>): T {
    current();
    if (!reply.ok || reply.status !== 200 || !reply.data) {
      const message: Record<number, string> = {
        401: 'Your session expired. Sign in again.',
        403: 'This account does not have permission for that action.',
        404: 'The project or note is unavailable. Refresh saved notes.',
        409: 'That note changed or was retired. Check saved notes before creating another.',
        422: 'Check the project key, text and field lengths.',
        503: 'Project notes need the full guarded memory service. Check Setup, then try again.',
      };
      throw new ProjectNoteError(message[reply.status] ?? 'Could not confirm that request. Check saved notes before trying again.', reply.status);
    }
    return reply.data;
  }
  return {
    async mechanics(): Promise<MechanicCatalog> {
      current();
      const response = await api.get<MechanicCatalog>(MECHANICS, { ...opts, maxResponseChars: 128 * 1024 });
      current();
      if ([401, 403].includes(response.status)) result(response);
      if (!response.ok || response.status !== 200 || !response.data || !validMechanics(response.data)) {
        throw new ProjectNoteError('Could not load the mechanic library. Check the studio connection and try again.');
      }
      return response.data;
    },
    async previewMechanic(family: MechanicFamily, ordinal: string, values: Record<string, string>) {
      current();
      const input = mechanicInput(family, ordinal, values);
      if (!input) throw new ProjectNoteError('Enter whole numbers in the indicated ranges.');
      const response = await api.post<MechanicPreview>(MECHANICS + '/preview', input, { ...opts, maxResponseChars: 8192 });
      current();
      if ([401, 403].includes(response.status)) result(response);
      if (!response.ok || response.status !== 200 || !response.data || !validPreview(response.data, input)) {
        throw new ProjectNoteError('Could not verify this preview. Try again or reopen the lab to reload the library.');
      }
      return { input, preview: response.data };
    },
    async buildMechanic(family: MechanicFamily, run: MechanicRun, genre: MechanicGenre): Promise<MechanicGame> {
      current();
      const input = buildSelection(family, run, genre);
      if (!input) throw new ProjectNoteError('Select a genre and run the preview again.');
      const response = await api.post<MechanicGameReply>(MECHANICS + '/build', input, {
        ...opts, maxResponseChars: 700 * 1024,
      });
      current();
      if ([401, 403].includes(response.status)) result(response);
      if (response.status === 429) throw new ProjectNoteError('Both builders are busy. Try again in a few seconds.');
      if (!response.ok || response.status !== 200 || !response.data) {
        throw new ProjectNoteError(response.status === 422
          ? 'The builder could not use these settings. Run a fresh preview.'
          : 'The local game builder is unavailable. Check the Studio connection and retry.');
      }
      const reply = response.data;
      if (!matchesMechanicGame(reply, run, genre)) {
        throw new ProjectNoteError('The build did not match this preview. Run a fresh preview before saving.');
      }
      let bytes: Uint8Array;
      try {
        const raw = atob(reply.archive_base64);
        bytes = Uint8Array.from(raw, char => char.charCodeAt(0));
        if (bytes.byteLength !== reply.bytes || btoa(raw) !== reply.archive_base64) throw new Error();
        const challenge = playableChallengeBytes(bytes);
        if (!challenge || !matchesChallenge(challenge, run, genre)) throw new Error();
        const hash = await digest(CryptoDigestAlgorithm.SHA256, bytes as unknown as BufferSource);
        const sha = Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('');
        if (sha !== reply.archive_sha256) throw new Error();
      } catch {
        current();
        throw new ProjectNoteError('Could not verify the Godot ZIP. Retry the build in a secure Studio session.');
      }
      current();
      return { genre, filename: reply.filename, bytes, sha256: reply.archive_sha256, effect: reply.effect };
    },
    async playtest(): Promise<PlaytestCatalog> {
      current();
      const response = await api.get<PlaytestCatalog>('/api/game-studio-tools/playtest', {
        ...opts, maxResponseChars: 64 * 1024,
      });
      current();
      if ([401, 403].includes(response.status)) result(response);
      if (!response.ok || response.status !== 200 || !response.data || !validPlaytestCatalog(response.data)) {
        throw new ProjectNoteError('Jeeves playtest guides are unavailable. Check the studio connection and try again.');
      }
      return response.data;
    },
    async list(query = ''): Promise<SavedNote[]> {
      current();
      const term = query.trim();
      if (bytes(term) > 240) throw new ProjectNoteError('Shorten the search to 240 UTF-8 bytes.');
      const response = term
        ? await api.post<{ items: SavedNote[] }>(ROOT + '/search', { pipeline: project, query: term, limit: 5 }, opts)
        : await api.get<{ items: SavedNote[] }>(ROOT + '?pipeline=' + encodeURIComponent(project) + '&limit=20', opts);
      const { items } = result(response);
      check(Array.isArray(items) && items.length <= (term ? 5 : 20));
      const notes = items.map(item => verifiedNote(item, project, !!term));
      check(new Set(notes.map(item => item.session_id)).size === notes.length);
      return notes;
    },
    async save(input: NewNote) {
      current();
      check(input.pipeline === project && validFields(input));
      const reply = result(await api.post<SavedNote & { indexed: boolean }>(ROOT, input, opts));
      const note = verifiedNote(reply, project);
      check(note.context === input.context && JSON.stringify(note.code_snippets) === JSON.stringify(input.code_snippets)
        && JSON.stringify(note.decisions) === JSON.stringify(input.decisions) && typeof reply.indexed === 'boolean');
      return { note, indexed: reply.indexed };
    },
    async retire(id: string) {
      current();
      check(ID.test(id));
      const path = ROOT + '/' + id + '?pipeline=' + encodeURIComponent(project);
      const reply = result(await api.del<{ session_id: string; pipeline: string; retired: boolean; projection_removed: boolean }>(path, opts));
      check(reply.session_id === id && reply.pipeline === project && reply.retired === true && typeof reply.projection_removed === 'boolean');
      return reply.projection_removed;
    },
  };
}
