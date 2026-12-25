import React from 'react';
import { StyleSheet, Text, TouchableOpacity, View } from 'react-native';

type Props = {
  enabled: boolean;
  change: (enabled: boolean) => void;
  disabled?: boolean;
  available: boolean;
};

/** Consent requests the existing verified writeback; only server receipts prove a write. */
export default function ChatMemoryControl({ enabled, change, disabled = false, available }: Props) {
  const blocked = disabled || !enabled && !available;
  return <View style={s.group}>
    <TouchableOpacity accessibilityRole="checkbox" accessibilityLabel="Remember verified replies"
      accessibilityState={{ checked: enabled, disabled: blocked }} disabled={blocked}
      onPress={() => { if (!blocked) change(!enabled); }} style={[s.button, blocked && s.disabled]}>
      <Text style={s.label}>{enabled ? '☑' : '☐'} Remember verified replies</Text>
    </TouchableOpacity>
    <Text style={s.detail}>{enabled
      ? 'Request long-term memory for verified replies from your next messages. A linked memory record in Answer details confirms storage; sending alone does not. Saved memories remain separate from conversation deletion.'
      : 'Off by default. Replies are stored in this conversation without requesting long-term memory.'}</Text>
    {!available && <Text style={s.detail}>Connect a ready local model and conversation store before requesting memory. The server checks memory permissions and verification for each turn.</Text>}
    {disabled && enabled && <Text style={s.detail}>The saved turn keeps its original memory choice. Resolve it before changing this setting.</Text>}
  </View>;
}

const s = StyleSheet.create({
  group: { gap: 3 }, button: { alignSelf: 'flex-start', minHeight: 40, justifyContent: 'center' },
  label: { color: '#cbd5e1', fontSize: 12 }, detail: { color: '#94a3b8', fontSize: 11, lineHeight: 17 },
  disabled: { opacity: 0.55 },
});
