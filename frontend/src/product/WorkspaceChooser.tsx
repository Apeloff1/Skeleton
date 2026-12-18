import React from 'react';
import { Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useRouter } from 'expo-router';
import { PRODUCT_CAPABILITIES } from './productCatalog';
import { WORKSPACE_TOOLS } from './workspaceIndex';

/** A bare catalog route lets the user choose a destination. Never admit work here. */
export default function WorkspaceChooser({ actions = false }: { actions?: boolean }) {
  const router = useRouter();
  const items = actions ? WORKSPACE_TOOLS.filter(row => row.group === 'Review action') : PRODUCT_CAPABILITIES;
  return <ScrollView style={s.page} contentContainerStyle={s.content} testID="workspace-chooser">
    <Text style={s.title} accessibilityRole="header">{actions ? 'Review an action' : 'Choose a workspace'}</Text>
    <Text style={s.body}>{actions ? 'Inspect the inputs and permissions before you submit.' : 'Browse tools by the work you want to do.'}</Text>
    <View style={s.list}>
      {items.map(item => (
        <Pressable key={item.href} accessibilityRole="button" onPress={() => router.push(item.href as never)}
          style={({ pressed }) => [s.card, pressed && s.pressed]}>
          <Text style={s.label}>{item.title}  ↗</Text>
          <Text style={s.body}>{'detail' in item ? item.detail : item.description}</Text>
        </Pressable>
      ))}
    </View>
  </ScrollView>;
}

const s = StyleSheet.create({
  page: { flex: 1, backgroundColor: '#0A1220' },
  content: { alignSelf: 'center', width: '100%', maxWidth: 870, padding: 22, gap: 10, paddingBottom: 80 },
  title: { color: '#F9FAFE', fontSize: 27, fontWeight: '800' },
  body: { color: '#B8C7DC', fontSize: 15, lineHeight: 22 },
  list: { gap: 12, marginTop: 10 },
  card: { padding: 18, gap: 5, backgroundColor: '#132239', borderRadius: 12, borderWidth: 1, borderColor: '#293952' },
  pressed: { backgroundColor: '#243B56' },
  label: { color: '#96E9DB', fontWeight: '700', fontSize: 18 },
});
