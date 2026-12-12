/** Account-scoped local pointers only. The actor-gated status GET owns all results. */
import AsyncStorage from '@react-native-async-storage/async-storage';
import { CryptoDigestAlgorithm, digestStringAsync } from 'expo-crypto';
import { getAuthEpoch, resolveStorageTenantIdentity } from '../auth/gameforgeAuth';
import { OrderedCommitQueue } from '../utils/OrderedCommitQueue';

const operations = new OrderedCommitQueue();
const LIMIT = 24;
const validId = (v: unknown): v is string => typeof v === 'string' && /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(v);
type Pointer = { id: string; at: number };

function decode(raw: string | null): Pointer[] {
  if (raw === null) return [];
  if (raw.length > 8192) throw new Error('Invalid build history size.');
  const rows: unknown = JSON.parse(raw);
  if (!Array.isArray(rows) || rows.length > LIMIT
      || rows.some(row => !row || !validId(row.id) || !Number.isSafeInteger(row.at) || row.at < 0
        || row.at > 8640000000000000 || Object.keys(row).length !== 2)
      || new Set(rows.map(row => row.id)).size !== rows.length) throw new Error('Invalid build history.');
  return rows;
}

export function gatewayHistory(epoch: number, remember?: string): Promise<Pointer[]> {
  const check = () => {
    if (epoch !== getAuthEpoch()) throw new Error('Build history account changed.');
  };
  return operations.enqueue(async () => {
    check();
    if (remember !== undefined && !validId(remember)) throw new Error('Invalid execution reference.');
    const identity = await resolveStorageTenantIdentity();
    check();
    const { principalId, tenantId } = identity;
    if (!principalId || !tenantId || principalId === 'anonymous') throw new Error('Sign in to view build history.');
    const owner = await digestStringAsync(CryptoDigestAlgorithm.SHA256, JSON.stringify([tenantId, principalId]));
    check();
    const key = 'forge-gateway:recent:v1:' + owner;
    const rows = decode(await AsyncStorage.getItem(key));
    check();
    if (remember === undefined || rows.some(row => row.id === remember)) return rows;
    const updated = [{ id: remember, at: Date.now() }, ...rows].slice(0, LIMIT);
    await AsyncStorage.setItem(key, JSON.stringify(updated));
    check();
    return updated;
  });
}
