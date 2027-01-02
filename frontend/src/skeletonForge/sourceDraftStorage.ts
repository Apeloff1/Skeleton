/** An explicit, device-local draft per authenticated source project. */
import AsyncStorage from '@react-native-async-storage/async-storage';
import { CryptoDigestAlgorithm, digestStringAsync } from 'expo-crypto';
import { getAuthEpoch, getAuthToken, resolveStorageTenantIdentity } from '../auth/gameforgeAuth';
import { OrderedCommitQueue } from '../utils/OrderedCommitQueue';
import type { ForgeProject } from './durableForgeClient';
import { decodeSourceDraft, encodeSourceDraft, sourceProjectKey, SOURCE_DRAFT_LIMIT, type SourceDraft } from './sourceDraft';

export type DraftSnapshot =
  | { status: 'empty'; revision: null }
  | { status: 'ready'; revision: string; draft: SourceDraft }
  | { status: 'damaged'; revision: string };

const operations = new OrderedCommitQueue();
async function hash(input: string): Promise<string> {
  const digest = await digestStringAsync(CryptoDigestAlgorithm.SHA256, input);
  if (!/^[0-9a-f]{64}$/.test(digest)) throw new Error('Unable to verify draft identity.');
  return digest;
}

// Oversize records still need an exact revision for confirmed removal. Keep
// them out of the decoder and bound the input to each native digest call.
async function storedRevision(raw: string, check: () => void): Promise<string> {
  if (raw.length <= SOURCE_DRAFT_LIMIT + 65) return hash(raw);
  let digest = 'oversize:' + raw.length;
  for (let offset = 0; offset < raw.length; offset += SOURCE_DRAFT_LIMIT) {
    digest = await hash(digest + ':' + raw.slice(offset, offset + SOURCE_DRAFT_LIMIT));
    check();
  }
  return digest;
}

export async function sourceDraftOperation(project: ForgeProject, epoch: number, current: () => boolean,
  change?: { revision: string | null; draft: SourceDraft | null }): Promise<DraftSnapshot> {
  const check = () => {
    if (!current() || epoch !== getAuthEpoch()) throw new Error('The project or account changed.');
  };
  check();
  const projectKey = sourceProjectKey(project);
  if (change?.draft && change.draft.version !== project.version) throw new Error('The project version changed.');
  const { tenantId, principalId } = await resolveStorageTenantIdentity();
  check();
  if (!getAuthToken() || !principalId?.trim() || !tenantId?.trim() || principalId === 'anonymous' || tenantId === 'anonymous') {
    throw new Error('Sign in to reopen source drafts.');
  }
  const owner = await hash(JSON.stringify([tenantId, principalId, projectKey]));
  const key = 'forge-source:draft:v1:' + owner;
  check();
  return operations.enqueue(async () => {
    check();
    const previous = await AsyncStorage.getItem(key);
    check();
    const revision = previous === null ? null : await storedRevision(previous, check);
    check();
    const read = async (raw: string | null, digest: string | null): Promise<DraftSnapshot> => {
      if (raw === null || digest === null) return { status: 'empty', revision: null };
      if (raw.length > SOURCE_DRAFT_LIMIT + 65) return { status: 'damaged', revision: digest };
      const body = raw.slice(65);
      if (raw[64] !== ':' || await hash(body) !== raw.slice(0, 64)) return { status: 'damaged', revision: digest };
      try {
        const draft = decodeSourceDraft(owner, body);
        if (draft.version !== project.version) return { status: 'damaged', revision: digest };
        return { status: 'ready', revision: digest, draft };
      } catch { return { status: 'damaged', revision: digest }; }
    };
    const before = await read(previous, revision);
    check();
    if (!change) return before;
    if (change.revision !== revision || (before.status === 'damaged' && change.draft !== null)) {
      throw new Error('Device draft changed or damaged. Reopen it before replacing it.');
    }
    let encoded: string | null = null;
    if (change.draft) {
      const body = encodeSourceDraft(owner, change.draft);
      const token = getAuthToken();
      if (token && body.includes(token)) throw new Error('Remove account credentials from the brief.');
      encoded = await hash(body) + ':' + body;
      check();
    }
    const write = (value: string | null) => value === null ? AsyncStorage.removeItem(key) : AsyncStorage.setItem(key, value);
    if (await AsyncStorage.getItem(key) !== previous) throw new Error('The device draft changed.');
    check();
    await write(encoded);
    const observed = await AsyncStorage.getItem(key);
    // A stale completion cannot erase a later writer or publish in a new session.
    if ((!current() || epoch !== getAuthEpoch()) && observed === encoded && previous !== encoded) await write(previous);
    check();
    if (observed !== encoded) throw new Error('Draft persistence could not be verified.');
    const snapshot = await read(observed, observed === null ? null : await hash(observed));
    check();
    if (snapshot.status === 'damaged') throw new Error('Draft integrity check failed.');
    return snapshot;
  });
}
