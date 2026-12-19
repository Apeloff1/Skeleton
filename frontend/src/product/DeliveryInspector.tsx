import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { useRouter } from 'expo-router';
import { getAuthEpoch, subscribeAuthChanges } from '../auth/gameforgeAuth';
import theme from '../theme/tokens';
import type { loadDeliveryHistory, DeliveryFilter, HistoryResult } from '../features/deliveryHistory';

type HistoryProps = { loadHistory: typeof loadDeliveryHistory };

const choices = { all: 'History', retry: 'Retry queue', dead: 'Dead letters' };
const labels = { pending: 'Queued', in_flight: 'In progress', failed: 'Retry queued', succeeded: 'Delivered', dead: 'Stopped' };
const messages = {
  login: 'Sign in to view delivery history for your workspace.',
  forbidden: 'Your account does not have access to this history.',
  setup: 'Delivery history is unavailable. Check backend setup. If the webhook keyring is missing, restore the original keys.',
  unavailable: 'Could not reach the delivery log. Check the backend and try again.',
  invalid: 'The server returned an incomplete delivery log. Refresh to restart from the latest records.',
  cancelled: 'The request was cancelled.',
};

function Action({ title, onPress, selected, id }: {
  title: string; onPress: () => void; selected?: boolean; id: string;
}) {
  return <Pressable accessibilityRole="button" accessibilityState={{ selected }} testID={'delivery-' + id}
    onPress={onPress} style={({ pressed }) => [s.button, (selected || pressed) && s.active]}>
    <Text style={s.action}>{title}</Text>
  </Pressable>;
}

function History({ epoch, loadHistory }: HistoryProps & { epoch: number }) {
  const router = useRouter();
  const [filter, setFilter] = useState<DeliveryFilter>('all');
  const [trail, setTrail] = useState<(string | null)[]>([null]);
  const [result, setResult] = useState<HistoryResult | null>(null);
  const [loading, setLoading] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);
  function close() {
    request.current?.abort();
    setResult(null);
    setTrail([null]);
    setLoading(false);
  }
  async function load(view: DeliveryFilter, pages: (string | null)[] = [null]) {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setFilter(view);
    setTrail(pages);
    setResult(null);
    setLoading(true);
    const page = await loadHistory(view, pages[pages.length - 1], epoch, controller.signal);
    if (controller.signal.aborted || epoch !== getAuthEpoch()) return;
    setResult(page);
    setLoading(false);
  }
  return <>
    <Text style={s.text}>Inspect webhook activity for your workspace. Local mode keeps outbound deliveries queued.</Text>
    <View style={s.controls}>
      {(Object.keys(choices) as DeliveryFilter[]).map(key =>
        <Action key={key} id={key} title={choices[key]} selected={(loading || !!result) && key === filter} onPress={() => void load(key)} />)}
    </View>
    {loading && <Text style={s.text} accessibilityLiveRegion="polite">Loading delivery history…</Text>}
    {result?.kind === 'page' && <>
      <Text testID="delivery-summary" style={s.text} accessibilityLiveRegion="polite">
        {result.rows.length ? choices[filter] + ' · Page ' + trail.length : 'No matching deliveries.'}
      </Text>
      {result.rows.map(row => <View key={row.id} style={s.row}>
        <Text style={[s.name, (row.status === 'failed' || row.status === 'dead') && s.warn]}>
          {labels[row.status]} · {row.attempts} {row.attempts === 1 ? 'attempt' : 'attempts'}{row.reason && ' · ' + row.reason}
        </Text>
        <Text style={s.text}>…{row.id.slice(-8)} · Updated {new Date(row.updated).toLocaleString()}</Text>
        {row.due !== null && <Text style={s.text}>Eligible from {new Date(row.due).toLocaleString()}</Text>}
      </View>)}
    </>}
    {result && result.kind !== 'page' && <Text testID="delivery-error" accessibilityRole="alert" style={s.warn}>{messages[result.kind]}</Text>}
    {(loading || result) && <View style={s.controls}>
      {result?.kind === 'login' && <Action id="login" title="Sign in" onPress={() => router.push('/sign-in?returnTo=%2Fhealth' as never)} />}
      {result?.kind === 'setup' && <Action id="setup" title="Check setup" onPress={() => router.push('/setup' as never)} />}
      {result && trail.length > 1 && <Action id="previous" title="Previous" onPress={() => void load(filter, trail.slice(0, -1))} />}
      {result?.kind === 'page' && result.next && <Action id="next" title="Next" onPress={() => void load(filter, [...trail, result.next])} />}
      {result && <Action id="refresh" title="Refresh" onPress={() => void load(filter)} />}
      <Action id="close" title={loading ? 'Cancel' : 'Close'} onPress={close} />
    </View>}
  </>;
}

export default function DeliveryInspector({ loadHistory }: HistoryProps) {
  const epoch = useSyncExternalStore(subscribeAuthChanges, getAuthEpoch, getAuthEpoch);
  return <History key={epoch} epoch={epoch} loadHistory={loadHistory} />;
}

const s = StyleSheet.create({
  controls: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginTop: 10 },
  button: { paddingHorizontal: 11, minHeight: 44, justifyContent: 'center', borderRadius: 8, backgroundColor: theme.colors.surface, borderColor: theme.colors.border, borderWidth: 1 },
  active: { borderColor: '#10B981', backgroundColor: '#07372D' },
  action: { color: '#9FF3D7', fontWeight: '600', fontSize: 13 },
  text: { color: '#ABBDD0', lineHeight: 20, fontSize: 13, marginTop: 5 },
  warn: { color: '#FBBF63', lineHeight: 20, marginTop: 6 },
  name: { color: theme.colors.text, fontWeight: '600' },
  row: { marginTop: 10, borderTopWidth: 1, borderTopColor: theme.colors.border, paddingTop: 8 },
});
