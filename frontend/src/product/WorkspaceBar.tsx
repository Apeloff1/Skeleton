import React, { useEffect, useMemo, useState } from 'react';
import {
  FlatList, Modal, Platform, Pressable, StyleSheet, Text, TextInput, View,
} from 'react-native';
import { useRouter } from 'expo-router';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { useMenuPrefs, togglePin } from '../utils/menuPrefs';
import { useFeatureFlag } from '../utils/featureFlags';
import { useWorkspaceWidth } from './useWorkspaceLayout';
import { MAIN_DESKS, findTools } from './workspaceIndex';

// Boot and recovery must still work if the workspace or storage is unavailable.
const STANDALONE = new Set(['/', '/welcome', '/safe-mode', '/sign-in']);
const web = Platform.OS === 'web';

export default function WorkspaceBar({ pathname }: { pathname: string }) {
  if (STANDALONE.has(pathname)) return null;
  return <Navigation pathname={pathname} />;
}

function Navigation({ pathname }: { pathname: string }) {
  const router = useRouter();
  const width = useWorkspaceWidth();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const prefs = useMenuPrefs();
  const collab = useFeatureFlag('experimental_collab');
  const audit = useFeatureFlag('show_route_audit');
  const insets = useSafeAreaInsets();
  const wide = width >= 900;
  const show = () => { setQuery(''); setOpen(true); };
  const go = (href: string) => {
    setOpen(false);
    if (href !== pathname) router.push(href as never);
  };
  useEffect(() => { setOpen(false); setQuery(''); }, [pathname]);
  useEffect(() => {
    if (!web || typeof document === 'undefined') return;
    const shortcut = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.repeat) return;
      if (open && event.key === 'Escape') { event.preventDefault(); setOpen(false); }
      if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        if (open) setOpen(false);
        else show();
      }
    };
    document.addEventListener('keydown', shortcut);
    return () => document.removeEventListener('keydown', shortcut);
  }, [open]);
  const matches = useMemo(() =>
    open ? findTools(query, { ...prefs, collab, audit }) : [], [open, query, prefs, collab, audit]);
  const desks = MAIN_DESKS.map(desk => {
    const active = pathname === desk.href.split('?')[0];
    return (
      <Pressable key={desk.href} accessibilityRole="button" accessibilityState={{ selected: active }}
        testID={'workspace-' + desk.title.toLowerCase()} onPress={() => go(desk.href)}
        style={({ pressed }) => [s.link, active && s.selected, pressed && s.pressed]}>
        <Text style={[s.navText, active && s.active]}>{desk.title}</Text>
      </Pressable>
    );
  });
  return (
    <View style={[s.bar, { paddingTop: insets.top }]}>
      <Pressable accessibilityRole="button" accessibilityLabel="Skeleton home" testID="workspace-home"
        onPress={() => go('/product')} style={s.brand}>
        <Text style={s.brandText}>SKELETON</Text>
      </Pressable>
      {wide && desks}
      <View style={s.space} />
      <Pressable testID="workspace-find" onPress={show} accessibilityRole="button" accessibilityLabel="Find a tool"
        style={({ pressed }) => [s.find, pressed && s.pressed]}>
        <Text style={s.findLabel}>Find a tool</Text>
        {web && wide && <Text style={s.key}>Ctrl / ⌘ K</Text>}
      </Pressable>
      {width >= 510 && <Pressable testID="workspace-account" accessibilityRole="button"
        onPress={() => go('/account')} style={s.link}><Text style={s.navText}>Account</Text></Pressable>}
      <Modal visible={open} onRequestClose={() => setOpen(false)} animationType="none" transparent>
        <View style={[s.shade, { paddingTop: Math.max(18, insets.top + 10), paddingBottom: Math.max(16, insets.bottom) }]}>
          <Pressable style={StyleSheet.absoluteFill} onPress={() => setOpen(false)} accessible={false} />
          <View accessibilityViewIsModal style={s.dialog}>
            <View style={s.line}>
              <TextInput testID="workspace-query" autoFocus autoCapitalize="none" autoCorrect={false}
                accessibilityLabel="Search tools and actions" value={query}
                onChangeText={setQuery} maxLength={180} returnKeyType="search"
                onSubmitEditing={() => { if (matches.length) go(matches[0].href); }}
                placeholder="Find a tool or action" placeholderTextColor="#93A2B9" style={s.input} />
              <Pressable onPress={() => setOpen(false)} style={s.link} accessibilityRole="button">
                <Text style={s.active}>Close</Text>
              </Pressable>
            </View>
            {!wide && !query && <View style={s.wrap}>{desks}
              <Pressable onPress={() => go('/account')} style={s.link} accessibilityRole="button"><Text style={s.navText}>Account</Text></Pressable>
            </View>}
            <Text style={s.hint} accessibilityLiveRegion="polite">{matches.length} results · Pin tools to keep them at the top</Text>
            <FlatList key={query} data={matches} keyExtractor={row => row.href} keyboardShouldPersistTaps="handled"
              initialNumToRender={9} windowSize={5} style={s.list}
              ListEmptyComponent={<Text style={s.empty}>Try a shorter name or check hidden tools in Menu.</Text>}
              renderItem={({ item }) => {
                const pinned = prefs.pinned.includes(item.id);
                return <View style={s.row}>
                  <Pressable testID={'workspace-open-' + item.id} accessibilityRole="button" onPress={() => go(item.href)}
                    style={({ pressed }) => [s.result, pressed && s.pressed]}>
                    <Text style={s.name}>{item.title}  <Text style={s.group}>{item.group.toUpperCase()}</Text></Text>
                    <Text numberOfLines={2} style={s.detail}>{item.detail}</Text>
                  </Pressable>
                  <Pressable accessibilityRole="button" accessibilityLabel={(pinned ? 'Unpin ' : 'Pin ') + item.title}
                    accessibilityState={{ selected: pinned }} style={s.star} onPress={() => { void togglePin(item.id); }}>
                    <Text style={[s.starIcon, pinned && s.pinned]}>{pinned ? '★' : '☆'}</Text>
                  </Pressable>
                </View>;
              }} />
          </View>
        </View>
      </Modal>
    </View>
  );
}

const s = StyleSheet.create({
  bar: { flexDirection: 'row', alignItems: 'center', backgroundColor: '#0B101A', paddingHorizontal: 12, gap: 4, borderBottomWidth: 1, borderColor: '#283147' },
  brand: { paddingHorizontal: 8, minHeight: 52, justifyContent: 'center' },
  brandText: { fontWeight: '900', fontSize: 14, letterSpacing: 2, color: '#BAF3D5' },
  link: { minHeight: 44, justifyContent: 'center', paddingHorizontal: 10, borderRadius: 9 },
  navText: { color: '#C1CCDD', fontSize: 14, fontWeight: '600' },
  selected: { backgroundColor: '#17352E' },
  active: { color: '#A6F3D3', fontWeight: '700' },
  pressed: { backgroundColor: '#25314A' },
  space: { flex: 1 },
  find: { paddingHorizontal: 14, flexDirection: 'row', gap: 22, alignItems: 'center', minHeight: 44, borderRadius: 10, backgroundColor: '#192336' },
  findLabel: { color: '#E4EAF4', fontWeight: '600', fontSize: 14 },
  key: { color: '#ABBDD7', fontSize: 12 },
  shade: { flex: 1, paddingHorizontal: 12, alignItems: 'center', backgroundColor: '#03060DCD' },
  dialog: { width: '100%', maxWidth: 680, maxHeight: '100%', flexShrink: 1, backgroundColor: '#101827', borderRadius: 18, borderWidth: 1, borderColor: '#3A4B63', overflow: 'hidden' },
  line: { flexDirection: 'row', alignItems: 'center', padding: 10, gap: 4 },
  wrap: { flexDirection: 'row', flexWrap: 'wrap', paddingHorizontal: 8 },
  input: { flex: 1, minWidth: 0, minHeight: 48, fontSize: 17, paddingHorizontal: 12, backgroundColor: '#090F1C', color: 'white', borderRadius: 10 },
  hint: { color: '#A8B6CC', fontSize: 12, paddingHorizontal: 18, paddingVertical: 8 },
  list: { flexShrink: 1 },
  row: { flexDirection: 'row', alignItems: 'center', borderTopWidth: 1, borderTopColor: '#263248' },
  result: { flex: 1, paddingHorizontal: 18, paddingVertical: 13, gap: 4 },
  name: { color: '#F6F8FF', fontSize: 16, fontWeight: '700' },
  group: { color: '#96DACB', fontSize: 10, letterSpacing: 1 },
  detail: { color: '#B1BFD6', fontSize: 13, lineHeight: 19 },
  empty: { padding: 24, color: '#D1DCEE' },
  star: { padding: 12, minWidth: 48, minHeight: 48, justifyContent: 'center', alignItems: 'center' },
  starIcon: { fontSize: 23, color: '#ADBAD5' },
  pinned: { color: '#FBD080' },
});
