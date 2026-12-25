import React from 'react';
import { ScrollView, View } from 'react-native';
import { getAuthEpoch, subscribeAuthChanges } from '../auth/gameforgeAuth';
import { AppText } from '../foundation/AppText';
import { Stack } from '../foundation/Stack';
import { ActionButton } from '../foundation/ActionButton';
import { gatewayHistory } from './history';

export default function RecentBuilds({ onOpen }: { onOpen: (id: string) => void }) {
  const epoch = React.useSyncExternalStore(subscribeAuthChanges, getAuthEpoch, getAuthEpoch);
  const [revision, refresh] = React.useReducer((n: number) => n + 1, 0);
  const [state, setState] = React.useState<{
    epoch: number; revision: number; rows: Awaited<ReturnType<typeof gatewayHistory>> | null;
  } | null>(null);
  React.useEffect(() => {
    let cancelled = false;
    const publish = (rows: Awaited<ReturnType<typeof gatewayHistory>> | null) => {
      if (!cancelled && epoch === getAuthEpoch()) setState({ epoch, revision, rows });
    };
    void gatewayHistory(epoch).then(publish, () => publish(null));
    return () => { cancelled = true; };
  }, [epoch, revision]);
  const current = state?.epoch === epoch && state.revision === revision ? state : null;
  return (
    <ScrollView contentContainerStyle={{ padding: 20 }} testID="forge-recent-builds">
      <Stack gap="md">
        <AppText variant="h2">Recent Forge builds</AppText>
        <AppText color="textMuted">Up to 24 receipts from this account on this device. Open one to check the original result without building again.</AppText>
        {!current ? <AppText>Loading receipts…</AppText>
          : !current.rows ? <View accessibilityRole="alert"><AppText color="danger">Receipts unavailable. Check your sign-in and device storage.</AppText></View>
            : !current.rows.length ? <AppText>No Forge receipts on this device yet.</AppText>
              : current.rows.map(({ id, at }) => (
                <Stack key={id} gap="xs">
                  <AppText>{new Date(at).toLocaleString()}</AppText>
                  <AppText color="textMuted">{id}</AppText>
                  <ActionButton label="Open build" accessibilityLabel={'Open build ' + id}
                    onPress={() => { if (epoch === getAuthEpoch()) onOpen(id); }} />
                </Stack>
              ))}
        <ActionButton label="Refresh receipts" variant="secondary" onPress={refresh} />
      </Stack>
    </ScrollView>
  );
}
