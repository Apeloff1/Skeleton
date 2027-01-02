/**
 * Dragon native homebrew — integrated creator UI for the authenticated,
 * source-only production API. This screen never compiles ROMs or grants
 * emulator, hardware, license, training or publication authority.
 */
import React from 'react';
import {
  ActivityIndicator, SafeAreaView, ScrollView, StyleSheet,
  Text, TextInput, TouchableOpacity, View,
} from 'react-native';
import { useRouter } from 'expo-router';

import StudioLoginGate, { useStudioAuth } from '../src/auth/StudioLoginGate';
import { authHeaders, getAuthToken } from '../src/auth/gameforgeAuth';
import { API_BASE } from '../src/utils/apiBase';
import DragonOriginalPuzzleEditor from '../src/components/DragonOriginalPuzzleEditor';
import {saveNativeSourceZip} from '../src/features/Jeeves/companion/saveNativeSourceZip';
import DragonCreatorProjects from '../src/features/Jeeves/companion/DragonCreatorProjects';
import DragonCreatorCitations from '../src/features/Jeeves/companion/DragonCreatorCitations';
import {normalizeCreatorDocument, type CreatorProjectDocument} from '../src/product/dragonCreatorProject';

type PlatformCapability = {
  id: string;
  family: string;
  status: string;
  native_source_emitter: boolean;
  supported_styles: readonly string[];
  local_verified_rom_compiler: boolean;
  toolchain: string;
};

type NativePlan = {
  status: 'source_ready' | 'blocked';
  can_export_sources: boolean;
  evidence: string;
  targets: ({
    target: string; state: string; reason: string;
    target_palette: string | null; target_stages: number | null;
    target_candidates: number | null; adaptations: string[];
  })[];
};

type CapabilityPayload = {
  ok: boolean;
  targets: PlatformCapability[];
  claim_boundary: string;
};

const API = (API_BASE || '').replace(/\/$/, '');
const ENDPOINT = API + '/api/dragon-academy/native/production';
const MAX_DOWNLOAD_BYTES = 3_000_000;
const MAX_TARGETS = 3;
const PALETTES = ['vga_dusk', 'dmg_green', 'handheld', 'cga', 'crt_arcade', 'modern_neon'] as const;
const HEROES = ['hatchling', 'knight', 'explorer', 'pilot', 'astronaut', 'robot'] as const;
const THEMES = ['ancient_ruins', 'crystals', 'forest', 'ice', 'space', 'volcano', 'clockwork'] as const;

function supported(capability: PlatformCapability, style: string): boolean {
  return capability.native_source_emitter &&
    capability.status !== 'licensed_sdk' &&
    capability.supported_styles.includes(style);
}

function formatStyle(style: string): string {
  return style.replace(/_/g, ' ');
}

type PixelPreview = {
  ok: boolean;
  target: string;
  applied_palette: string;
  frames: { hero: readonly string[]; hero_blink: readonly string[];
    collectible: readonly string[]; enemy: readonly string[] };
  gb_tiles_sha256: string;
  nes_tiles_sha256: string;
};

function OriginalSprite({ label, bitmap }: {
  label: string; bitmap: readonly string[];
}) {
  const tones = ['#09131b', '#38505c', '#84a8a3', '#f3e5c9'];
  return (
    <View style={{ alignItems: 'center', gap: 8 }}>
      <View accessibilityLabel={label + ': original eight-by-eight native pixel art'}
        style={stylesUi.pixelCanvas}>
        {bitmap.map((row, y) => row.split('').map((index, x) => (
          <View key={y * 8 + x} style={{
            width: 15, height: 15, backgroundColor: tones[Number(index)] || tones[0],
          }} />
        )))}
      </View>
      <Text style={stylesUi.hint}>{label}</Text>
    </View>
  );
}

function NativeSourceEditor() {
  const router = useRouter();
  const { role } = useStudioAuth();
  const [catalog, setCatalog] = React.useState<PlatformCapability[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [title, setTitle] = React.useState('Original Dragon Adventure');
  const [seed, setSeed] = React.useState('1');
  const [projectNotes, setProjectNotes] = React.useState('Original native homebrew; platform-scaled design');
  const [briefText, setBriefText] = React.useState('');
  const [citationText, setCitationText] = React.useState('[]');
  const [showBrief, setShowBrief] = React.useState(false);
  const [style, setStyle] = React.useState('arcade_score_attack');
  const [palette, setPalette] = React.useState<string>('vga_dusk');
  const [hero, setHero] = React.useState<string>('hatchling');
  const [questTheme, setQuestTheme] = React.useState<string>('ancient_ruins');
  const [difficulty, setDifficulty] = React.useState(4);
  const [stageCount, setStageCount] = React.useState(4);
  const [searchBudget, setSearchBudget] = React.useState(8);
  const [proceduralLevels, setProceduralLevels] = React.useState(false);
  const [campaignPathing, setCampaignPathing] = React.useState<'branching' | 'linear'>('branching');
  const [challengeProfile, setChallengeProfile] = React.useState<
    'gentle' | 'balanced' | 'challenging' | 'spicy'
  >('balanced');
  const [customGame, setCustomGame] = React.useState(false);
  const [validatedBoards, setValidatedBoards] = React.useState<string[][] | null>(null);
  const [draftBoards, setDraftBoards] = React.useState<string[][] | null>(null);
  const [initialBoards, setInitialBoards] = React.useState<string[][] | null>(null);
  const [editorEpoch, setEditorEpoch] = React.useState(0);
  const handleDraftBoards = React.useCallback((next: string[][]) => setDraftBoards(next), []);
  const handleApprovedBoards = React.useCallback((next: string[][] | null) => {
    setValidatedBoards(next);
    setSuccess('');
  }, []);
  const [targets, setTargets] = React.useState<string[]>(['game_boy']);
  const [attested, setAttested] = React.useState(false);
  const [approved, setApproved] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [failure, setFailure] = React.useState('');
  const [success, setSuccess] = React.useState('');
  const [preview, setPreview] = React.useState<NativePlan | null>(null);
  const [artPreview, setArtPreview] = React.useState<PixelPreview | null>(null);
  const [artLoading, setArtLoading] = React.useState(false);
  const active = React.useRef<AbortController | null>(null);
  const isEditor = role === 'editor' || role === 'admin';

  const projectDocument = React.useMemo(() => {
    let citations: unknown;
    try { citations = JSON.parse(citationText); } catch { return null; }
    return normalizeCreatorDocument({
      schema: 'skeleton.dragon.creator-project.v1', title: title.trim(), style,
      targets, seed: /^\d{1,10}$/.test(seed) ? Number(seed) : null,
      portable_design: {palette, hero, quest_theme: questTheme, difficulty,
        stages: stageCount, candidates: searchBudget, project_notes: projectNotes,
        procedural_levels: style === 'fixed_screen_puzzle' && proceduralLevels && !customGame,
        campaign_pathing: campaignPathing, challenge_profile: challengeProfile},
      authored_puzzles: customGame && style === 'fixed_screen_puzzle' ? draftBoards : null,
      cited_brief: {text: briefText, citations},
    });
  }, [title, style, targets, seed, palette, hero, questTheme, difficulty, stageCount,
      searchBudget, projectNotes, proceduralLevels, customGame, campaignPathing,
      challengeProfile, draftBoards, briefText, citationText]);

  const openCreatorDocument = React.useCallback((document: CreatorProjectDocument) => {
    setTitle(document.title); setStyle(document.style); setTargets([...document.targets]);
    setSeed(String(document.seed));
    const design = document.portable_design;
    setPalette(design.palette); setHero(design.hero); setQuestTheme(design.quest_theme);
    setDifficulty(design.difficulty); setStageCount(design.stages); setSearchBudget(design.candidates);
    setProjectNotes(design.project_notes); setProceduralLevels(design.procedural_levels);
    setCampaignPathing(design.campaign_pathing); setChallengeProfile(design.challenge_profile);
    const restored = document.authored_puzzles?.map(board => [...board]) ?? null;
    setCustomGame(restored !== null); setInitialBoards(restored); setDraftBoards(restored);
    setValidatedBoards(null); setEditorEpoch(epoch => epoch + 1);
    setBriefText(document.cited_brief.text); setCitationText(JSON.stringify(document.cited_brief.citations, null, 2));
    setAttested(false); setApproved(false); setPreview(null); setFailure(''); setSuccess('');
  }, []);

  const clearCreatorIdentity = React.useCallback(() => {
    active.current?.abort();
    setTitle('Original Dragon Adventure'); setSeed('1'); setStyle('arcade_score_attack');
    setTargets(['game_boy']); setPalette('vga_dusk'); setHero('hatchling'); setQuestTheme('ancient_ruins');
    setDifficulty(4); setStageCount(4); setSearchBudget(8);
    setProjectNotes('Original native homebrew; platform-scaled design');
    setBriefText(''); setCitationText('[]'); setShowBrief(false);
    setCustomGame(false); setProceduralLevels(false); setCampaignPathing('branching'); setChallengeProfile('balanced');
    setDraftBoards(null); setInitialBoards(null); setValidatedBoards(null); setEditorEpoch(epoch => epoch + 1);
    setAttested(false); setApproved(false); setPreview(null); setFailure(''); setSuccess(''); setBusy(false);
  }, []);

  React.useEffect(() => {
    // A saved checkbox is never source export or rights authority. Every edit,
    // import and revision requires the creator's fresh explicit declarations.
    setAttested(false); setApproved(false); setPreview(null);
  }, [projectDocument]);

  React.useEffect(() => {
    const controller = new AbortController();
    active.current = controller;
    void (async () => {
      try {
        const response = await fetch(ENDPOINT + '/capabilities', {
          method: 'GET',
          headers: authHeaders(),
          signal: controller.signal,
          cache: 'no-store',
        });
        if (!response.ok) throw new Error('Native hardware capability catalog is unavailable.');
        const data = await response.json() as CapabilityPayload;
        if (!data.ok || !Array.isArray(data.targets) || data.targets.length > 200) {
          throw new Error('Invalid native hardware capability response.');
        }
        const valid = data.targets.filter((item) =>
          item && typeof item.id === 'string' &&
          item.id.length < 70 && typeof item.family === 'string' &&
          item.family.length < 90 && Array.isArray(item.supported_styles) &&
          item.supported_styles.length <= 40 && item.supported_styles.every(
            (value: unknown) => typeof value === 'string' && value.length <= 64));
        if (!controller.signal.aborted) {
          setCatalog(valid);
          setTargets(previous => previous.filter(
            id => valid.some(item => item.id === id && supported(item, 'arcade_score_attack')),
          ));
        }
      } catch {
        if (!controller.signal.aborted) setFailure('Unable to load verified platform availability.');
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    })();
    return () => controller.abort();
  }, []);

  React.useEffect(() => () => { active.current?.abort(); }, []);

  const styles = React.useMemo(() => Array.from(new Set(
    catalog.filter(item => item.native_source_emitter &&
      item.status !== 'licensed_sdk')
      .flatMap(item => item.supported_styles),
  )).sort(), [catalog]);

  const eligible = React.useMemo(
    () => catalog.filter(item => supported(item, style)),
    [catalog, style],
  );

  React.useEffect(() => {
    const controller = new AbortController();
    const representative = targets.find(id =>
      ['game_boy', 'game_boy_color', 'nes'].includes(id)) || 'game_boy';
    const payload = {
      hero, quest_theme: questTheme, palette, seed: 1, target: representative,
    };
    setArtPreview(null);
    setArtLoading(true);
    void (async () => {
      try {
        const response = await fetch(ENDPOINT + '/art-preview', {
          method: 'POST', cache: 'no-store',
          headers: authHeaders({ 'Content-Type': 'application/json' }),
          signal: controller.signal, body: JSON.stringify(payload),
        });
        if (!response.ok) throw new Error('Original sprite preview is unavailable.');
        const result = await response.json() as PixelPreview;
        const bitmaps = result?.frames;
        const artValid = !!result?.ok && !!bitmaps &&
          ['hero', 'hero_blink', 'collectible', 'enemy'].every(key => {
            const frame = bitmaps[key as keyof typeof bitmaps];
            return Array.isArray(frame) && frame.length === 8 &&
              frame.every(line => typeof line === 'string' && /^[0-3]{8}$/.test(line));
          }) && /^[a-f0-9]{64}$/.test(result.gb_tiles_sha256) &&
          /^[a-f0-9]{64}$/.test(result.nes_tiles_sha256);
        if (!artValid) throw new Error('Native artwork response failed validation.');
        if (!controller.signal.aborted) setArtPreview(result);
      } catch {
        // Artwork preview is optional; source/build authority still belongs
        // to the verified backend. Never invent preview pixels on failure.
      } finally {
        if (!controller.signal.aborted) setArtLoading(false);
      }
    })();
    return () => controller.abort();
  }, [hero, questTheme, palette, targets]);

  const chooseStyle = (next: string) => {
    if (busy) return;
    setStyle(next);
    setTargets(current => current.filter(id =>
      catalog.some(item => item.id === id && supported(item, next))));
    setSuccess('');
  };

  const chooseTarget = (id: string) => {
    if (busy) return;
    setTargets(current => current.includes(id)
      ? current.filter(value => value !== id)
      : current.length >= MAX_TARGETS ? current : [...current, id]);
    setSuccess('');
  };

  const usesCartridgeTargets = targets.some(id =>
    !['pc_linux', 'pc_windows', 'pc_macos', 'steam_deck'].includes(id));
  const usesDesktopTargets = targets.some(id =>
    ['pc_linux', 'pc_windows', 'pc_macos', 'steam_deck'].includes(id));

  const sourcePayload = (forGeneration: boolean) => ({
    title: title.trim(), style, targets, seed: Number(seed),
    original_work_attested: attested, approved: forGeneration && approved,
    rights_basis: 'original_homebrew', rights_reference: '',
    portable_design: {
      palette, hero, quest_theme: questTheme, difficulty,
      stages: stageCount, candidates: searchBudget,
      project_notes: projectNotes,
      procedural_levels: style === 'fixed_screen_puzzle' && proceduralLevels && !customGame,
      campaign_pathing: campaignPathing,
      challenge_profile: challengeProfile,
    },
    authored_puzzles: customGame && style === 'fixed_screen_puzzle'
      ? validatedBoards : null,
  });

  React.useEffect(() => { setPreview(null); }, [
    title, style, targets, palette, hero, questTheme,
    difficulty, stageCount, searchBudget, proceduralLevels, campaignPathing, challengeProfile, customGame, validatedBoards, attested,
  ]);

  const previewTargets = async () => {
    if (busy || !isEditor || !attested || !projectDocument || !title.trim() ||
        !/^[A-Za-z][A-Za-z0-9 ._'!-]{2,79}$/.test(title.trim()) ||
        !targets.length || targets.length > MAX_TARGETS) return;
    setBusy(true);
    setFailure('');
    setPreview(null);
    try {
      if (!getAuthToken()) {
        throw new Error('An authenticated editor session is required.');
      }
      const response = await fetch(ENDPOINT + '/preview', {
        method: 'POST', cache: 'no-store',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        body: JSON.stringify(sourcePayload(false)),
      });
      if (!response.ok) throw new Error('Native feasibility preview was rejected.');
      const report = await response.json() as NativePlan;
      if (!report || !Array.isArray(report.targets) ||
          report.targets.length !== targets.length ||
          !['source_ready', 'blocked'].includes(report.status)) {
        throw new Error('Invalid native feasibility report.');
      }
      setPreview(report);
    } catch {
      setFailure('Preview unavailable. No source or ROM was generated.');
    } finally {
      setBusy(false);
    }
  };

  const generate = async () => {
    if (customGame && style === 'fixed_screen_puzzle' &&
        (!validatedBoards || validatedBoards.length !== stageCount)) {
      setFailure('Validate every authored game stage before native source export.');
      return;
    }
    if (busy || !isEditor || !attested || !approved || !projectDocument || !title.trim() ||
        !/^[A-Za-z][A-Za-z0-9 ._'!-]{2,79}$/.test(title.trim()) || targets.length < 1 ||
        targets.length > MAX_TARGETS || !targets.every(id =>
          eligible.some(item => item.id === id))) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    setFailure('');
    setSuccess('');
    try {
      if (!getAuthToken()) {
        throw new Error('An authenticated editor session is required for source exports.');
      }
      const response = await fetch(ENDPOINT + '/source-bundle', {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        signal: controller.signal,
        cache: 'no-store',
        body: JSON.stringify(sourcePayload(true)),
      });
      if (!response.ok) {
        throw new Error(response.status === 401 || response.status === 403
          ? 'Creator authorization was rejected. Sign in with an editor account.'
          : 'The selected native game platforms could not be exported.');
      }
      if (!response.headers.get('content-type')?.includes('application/zip') ||
          response.headers.get('x-dragon-claim') !== 'source-only-not-a-compiled-game') {
        throw new Error('Unexpected response: a verified source-only ZIP is required.');
      }
      const declared = Number(response.headers.get('content-length') || 0);
      if (declared > MAX_DOWNLOAD_BYTES) {
        throw new Error('The native source archive exceeds the output limit.');
      }
      const blob = await response.blob();
      if (controller.signal.aborted) return;
      const identity = response.headers.get('x-dragon-request-id') || '';
      if (!/^[a-f0-9]{64}$/.test(identity)) {
        throw new Error('Source bundle lacks canonical production identity.');
      }
      const digest = response.headers.get('x-content-sha256') || '';
      if (!/^[a-f0-9]{64}$/.test(digest)) {
        throw new Error('Source archive lacks its canonical content digest.');
      }
      await saveNativeSourceZip(blob,
        'dragon-original-' + identity.slice(0, 12) + '-' + digest.slice(0, 12) + '.zip');
      if (!controller.signal.aborted) {
        setSuccess('Original source ZIP delivered. Compile with an authorized local toolchain. Emulator and hardware playtesting are still required.');
      }
    } catch {
      if (!controller.signal.aborted) {
        setFailure('The source archive could not be delivered. No completed game or ROM was produced.');
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  };

  return (
    <SafeAreaView style={stylesUi.root}>
      <ScrollView contentContainerStyle={stylesUi.page}>
        <TouchableOpacity accessibilityRole="button" onPress={() => router.back()}>
          <Text style={stylesUi.link}>‹ Back to Studio</Text>
        </TouchableOpacity>
        <TouchableOpacity accessibilityRole="button" onPress={() => router.push('/dragon-delivery')}>
          <Text style={stylesUi.link}>Evidence-backed Dragon delivery →</Text>
        </TouchableOpacity>
        <Text style={stylesUi.heading}>Dragon Native Homebrew</Text>
        <Text style={stylesUi.copy}>
          Build original game source for actual console and PC toolchains.
          This is not an HTML imitation or a precompiled ROM. Supported
          gameplay differs by hardware.
        </Text>
        {!isEditor && (
          <Text accessibilityRole="alert" style={stylesUi.warning}>
            Native source export requires a signed-in editor or administrator.
          </Text>
        )}
        <DragonCreatorProjects document={projectDocument} onLoad={openCreatorDocument}
          onIdentityChange={clearCreatorIdentity} disabled={busy} readOnly={!isEditor} />
        <Text style={stylesUi.label}>Game title</Text>
        <TextInput testID="dragon-native-title" style={stylesUi.input}
          accessibilityLabel="Original game project title"
          value={title} onChangeText={value => { setTitle(value); setSuccess(''); }}
          maxLength={80} editable={!busy}
          placeholder="Original homebrew title" placeholderTextColor="#8895a6" />
        <Text style={stylesUi.label}>World seed</Text>
        <TextInput testID="dragon-native-seed" accessibilityLabel="Original game world seed"
          style={stylesUi.input} value={seed} onChangeText={setSeed} keyboardType="number-pad"
          maxLength={10} editable={!busy} />
        <Text style={stylesUi.hint}>A whole number from 0 to 4294967295. Reopening this project keeps the same seed.</Text>
        <Text style={stylesUi.label}>Project notes</Text>
        <TextInput testID="dragon-native-notes" accessibilityLabel="Original game project notes"
          style={stylesUi.input} value={projectNotes} onChangeText={setProjectNotes}
          maxLength={200} editable={!busy} />
        <TouchableOpacity accessibilityRole="button" testID="dragon-native-brief-toggle"
          accessibilityState={{expanded: showBrief}} onPress={() => setShowBrief(value => !value)}
          style={stylesUi.counterButton}>
          <Text style={stylesUi.actionText}>{showBrief ? 'Hide' : 'Show'} design brief and source references</Text>
        </TouchableOpacity>
        {showBrief && <View style={stylesUi.preview}>
          <Text style={stylesUi.label}>Design brief</Text>
          <TextInput testID="dragon-native-brief" accessibilityLabel="Saved original game design brief"
            multiline style={[stylesUi.input, {minHeight: 120}]} value={briefText}
            onChangeText={setBriefText} maxLength={12000} editable={!busy} />
          <DragonCreatorCitations key={editorEpoch} raw={citationText} disabled={busy} readOnly={!isEditor}
            onChange={(previous, next) => setCitationText(current => current === previous ? next : current)} />
          <Text style={stylesUi.label}>Advanced citation references (JSON)</Text>
          <Text style={stylesUi.hint}>Optional references from a cited brief: source_id, revision_digest, title and URL. Stored references do not restore source approval or permission.</Text>
          <TextInput testID="dragon-native-citations" accessibilityLabel="Saved citation reference JSON"
            multiline style={[stylesUi.input, {minHeight: 90}]} value={citationText}
            onChangeText={setCitationText} maxLength={100000} editable={!busy} autoCapitalize="none" />
        </View>}
        <Text style={stylesUi.label}>Implemented gameplay styles</Text>
        <ScrollView horizontal showsHorizontalScrollIndicator={false}
          contentContainerStyle={stylesUi.chips}>
          {styles.map(item => (
            <TouchableOpacity key={item} accessibilityRole="button" testID={'dragon-native-style-' + item}
              accessibilityState={{ selected: item === style }}
              disabled={busy} onPress={() => chooseStyle(item)}
              style={[stylesUi.chip, item === style && stylesUi.selected]}>
              <Text style={stylesUi.chipText}>{formatStyle(item)}</Text>
            </TouchableOpacity>
          ))}
        </ScrollView>
        <Text style={stylesUi.label}>Choose up to {MAX_TARGETS} supported targets ({targets.length} selected)</Text>
        <Text style={stylesUi.hint}>
          Only platforms with a real existing emitter for this gameplay mode are selectable.
          An emitter alone does not prove that a ROM or a game has compiled.
        </Text>
        {loading && <ActivityIndicator color="#70bd9c" />}
        {!loading && eligible.length === 0 &&
          <Text style={stylesUi.warning}>No native source emitters for this style.</Text>}
        {eligible.map(item => (
          <TouchableOpacity key={item.id} accessibilityRole="checkbox" testID={'dragon-native-target-' + item.id}
            accessibilityState={{ checked: targets.includes(item.id),
              disabled: busy || (!targets.includes(item.id) && targets.length >= MAX_TARGETS) }}
            disabled={busy || (!targets.includes(item.id) && targets.length >= MAX_TARGETS)}
            onPress={() => chooseTarget(item.id)} style={stylesUi.platform}>
            <Text style={stylesUi.platformTitle}>
              {targets.includes(item.id) ? '☑ ' : '☐ '}{item.id.replace(/_/g, ' ')}
            </Text>
            <Text style={stylesUi.hint}>
              {item.family} · {item.toolchain} ·
              {item.local_verified_rom_compiler ? ' local ROM toolchain adapter' : ' source generator only'}
            </Text>
          </TouchableOpacity>
        ))}

        <Text style={stylesUi.label}>Game design controls</Text>
        <Text style={stylesUi.hint}>
          These controls are applied where the destination emitter implements them.
          Retro cartridge emitters use one stage and one candidate and may not
          apply the protagonist, theme, palette or difficulty visually.
          The release receipt records these adaptations.
        </Text>
        <Text style={stylesUi.label}>Protagonist</Text>
        <ScrollView horizontal showsHorizontalScrollIndicator={false}
          contentContainerStyle={stylesUi.chips}>
          {HEROES.map(item => (
            <TouchableOpacity key={item} accessibilityRole="button"
              accessibilityState={{ selected: hero === item }} disabled={busy}
              onPress={() => setHero(item)}
              style={[stylesUi.chip, hero === item && stylesUi.selected]}>
              <Text style={stylesUi.chipText}>{formatStyle(item)}</Text>
            </TouchableOpacity>
          ))}
        </ScrollView>
        <Text style={stylesUi.label}>World theme</Text>
        <ScrollView horizontal showsHorizontalScrollIndicator={false}
          contentContainerStyle={stylesUi.chips}>
          {THEMES.map(item => (
            <TouchableOpacity key={item} accessibilityRole="button"
              accessibilityState={{ selected: questTheme === item }} disabled={busy}
              onPress={() => setQuestTheme(item)}
              style={[stylesUi.chip, questTheme === item && stylesUi.selected]}>
              <Text style={stylesUi.chipText}>{formatStyle(item)}</Text>
            </TouchableOpacity>
          ))}
        </ScrollView>
        <Text style={stylesUi.label}>Color palette</Text>
        <ScrollView horizontal showsHorizontalScrollIndicator={false}
          contentContainerStyle={stylesUi.chips}>
          {PALETTES.map(item => (
            <TouchableOpacity key={item} accessibilityRole="button"
              accessibilityState={{ selected: palette === item }} disabled={busy}
              onPress={() => setPalette(item)}
              style={[stylesUi.chip, palette === item && stylesUi.selected]}>
              <Text style={stylesUi.chipText}>{formatStyle(item)}</Text>
            </TouchableOpacity>
          ))}
        </ScrollView>
        <View style={stylesUi.preview}>
          <Text style={stylesUi.label}>Actual original cartridge sprite source</Text>
          <Text style={stylesUi.hint}>
            Eight-by-eight 2bpp actor, collectible and enemy tiles generated
            by Dragon&apos;s native art compiler. Tones below illustrate pixel
            indices, not certified device color output.
          </Text>
          {artLoading && <ActivityIndicator color="#84a8a3" />}
          {artPreview && (
            <>
              <View style={stylesUi.artSprites}>
                <OriginalSprite label="Hero" bitmap={artPreview.frames.hero} />
                <OriginalSprite label="Blink" bitmap={artPreview.frames.hero_blink} />
                <OriginalSprite label="Collectible" bitmap={artPreview.frames.collectible} />
                <OriginalSprite label="Enemy" bitmap={artPreview.frames.enemy} />
              </View>
              <Text style={stylesUi.hint}>
                Target: {artPreview.target.replace(/_/g, ' ')}
                {' · '}applied 2bpp palette: {formatStyle(artPreview.applied_palette)}
              </Text>
            </>
          )}
          {!artLoading && !artPreview && (
            <Text style={stylesUi.hint}>
              Native sprite preview unavailable; no artwork or playable ROM
              is being assumed.
            </Text>
          )}
        </View>

        {([
          ['Difficulty', difficulty, 1, 10, setDifficulty],
          ['Campaign stages', stageCount, 1, 8, setStageCount],
          ['Candidate search budget', searchBudget, 1, 24, setSearchBudget],
        ] as const).map(([name, value, low, high, setter]) => (
          <View style={stylesUi.counter} key={name}>
            <View style={{ flex: 1 }}>
              <Text style={stylesUi.label}>{name}</Text>
              <Text style={stylesUi.hint}>{value} / {high}</Text>
            </View>
            <TouchableOpacity accessibilityRole="button"
              accessibilityLabel={'Reduce ' + name} disabled={busy || value <= low}
              style={stylesUi.counterButton} onPress={() => setter(
                Math.max(low, value - 1))}>
              <Text style={stylesUi.actionText}>−</Text>
            </TouchableOpacity>
            <TouchableOpacity accessibilityRole="button"
              accessibilityLabel={'Increase ' + name} disabled={busy || value >= high}
              style={stylesUi.counterButton} onPress={() => setter(
                Math.min(high, value + 1))}>
              <Text style={stylesUi.actionText}>+</Text>
            </TouchableOpacity>
          </View>
        ))}
        {style === 'fixed_screen_puzzle' && !usesCartridgeTargets && (
          <TouchableOpacity accessibilityRole="checkbox"
            accessibilityState={{ checked: proceduralLevels }}
            disabled={busy} style={stylesUi.consent}
            onPress={() => {
              setProceduralLevels(current => !current);
              setSuccess('');
            }}>
            <Text style={stylesUi.copy}>
              {proceduralLevels ? '☑ ' : '☐ '}
              Build novel solver-proven puzzle routes. Each stage adds bounded
              original obstacles and accepts only layouts proven solvable.
              This may increase source generation time.
            </Text>
          </TouchableOpacity>
        )}
        {style === 'fixed_screen_puzzle' && !usesCartridgeTargets && (
          <View style={stylesUi.section}>
            <Text style={stylesUi.label}>Campaign path topology</Text>
            <Text style={stylesUi.copy}>
              Branching chapters provide real optional stages, different endings and
              independent player choices. The native game follows those same forks.
            </Text>
            <View style={stylesUi.chips}>
              {(['branching','linear'] as const).map(mode => (
                <TouchableOpacity key={mode} accessibilityRole="button"
                  accessibilityState={{selected:campaignPathing===mode}}
                  disabled={busy}
                  onPress={() => { setCampaignPathing(mode); setSuccess(''); }}
                  style={[stylesUi.chip, campaignPathing===mode && stylesUi.selected]}>
                  <Text style={stylesUi.copy}>{mode === 'branching'
                    ? 'Branching game + alternate endings' : 'Single linear campaign'}</Text>
                </TouchableOpacity>
              ))}
            </View>
            <Text style={stylesUi.label}>Player challenge and tension profile</Text>
            <View style={stylesUi.chips}>
              {(['gentle','balanced','challenging','spicy'] as const).map(mode => (
                <TouchableOpacity key={mode} accessibilityRole="button"
                  accessibilityState={{selected:challengeProfile===mode}}
                  disabled={busy}
                  onPress={() => { setChallengeProfile(mode); setSuccess(''); }}
                  style={[stylesUi.chip, challengeProfile===mode && stylesUi.selected]}>
                  <Text style={stylesUi.copy}>{mode}</Text>
                </TouchableOpacity>
              ))}
            </View>
            <Text style={stylesUi.copy}>
              Spicy requests deliberate tension peaks with recoveries and optional paths.
              Solver complexity is measurable; actual player enjoyment and frustration
              require playtests and consent—not assumed AI certainty.
            </Text>
          </View>
        )}
        {style === 'fixed_screen_puzzle' && !usesCartridgeTargets && (
          <>
            <TouchableOpacity accessibilityRole="checkbox" testID="dragon-native-authored"
              accessibilityState={{ checked: customGame }}
              disabled={busy} style={stylesUi.consent}
              onPress={() => {
                setCustomGame(current => !current);
                setProceduralLevels(false);
                setValidatedBoards(null);
                setSuccess('');
              }}>
              <Text style={stylesUi.copy}>
                {customGame ? '☑ ' : '☐ '}Author and solve my own real native puzzle boards
              </Text>
            </TouchableOpacity>
            <DragonOriginalPuzzleEditor
              key={'creator-editor-' + editorEpoch}
              enabled={customGame} stages={stageCount}
              campaignPathing={campaignPathing}
              challengeProfile={challengeProfile}
              onApprovedLevels={handleApprovedBoards}
              initialLevels={initialBoards}
              onDraftLevels={handleDraftBoards}
            />
          </>
        )}
        {usesCartridgeTargets && (
          <Text style={stylesUi.warning}>
            Cartridge adaptation: one stage and one candidate per original
            console template. Full cinematic campaigns, character/theme
            customization and equivalent cross-console mechanics are not claimed.
          </Text>
        )}
        {usesDesktopTargets && (
          <Text style={stylesUi.hint}>
            Desktop targets use the requested seed and bounded stage, candidate,
            difficulty, world theme and hero settings where implemented.
          </Text>
        )}

        <TouchableOpacity accessibilityRole="checkbox"
          accessibilityState={{ checked: attested }} disabled={busy}
          style={stylesUi.consent} onPress={() => setAttested(!attested)}>
          <Text style={stylesUi.copy}>
            {attested ? '☑ ' : '☐ '}I attest this project uses my original work,
            or content I am authorized to use. This is not legal clearance.
          </Text>
        </TouchableOpacity>
        <TouchableOpacity accessibilityRole="checkbox"
          accessibilityState={{ checked: approved }} disabled={busy}
          style={stylesUi.consent} onPress={() => setApproved(!approved)}>
          <Text style={stylesUi.copy}>
            {approved ? '☑ ' : '☐ '}I authorize generation of these native source artifacts.
          </Text>
        </TouchableOpacity>

        <TouchableOpacity accessibilityRole="button"
          testID="dragon-native-preview"
          disabled={busy || loading || !isEditor || !attested ||
            targets.length < 1 || !title.trim() || !projectDocument}
          style={[stylesUi.counterButton, { padding: 13 },
            (busy || !isEditor || !attested || loading) && stylesUi.disabled]}
          onPress={previewTargets}>
          <Text style={stylesUi.actionText}>Preview hardware adaptations (no build)</Text>
        </TouchableOpacity>
        {preview && (
          <View style={stylesUi.preview}>
            <Text style={stylesUi.label}>Source-only readiness</Text>
            <Text style={preview.can_export_sources ? stylesUi.ok : stylesUi.warning}>
              {preview.can_export_sources ? 'All selected source emitters available' : 'At least one target is blocked'}
            </Text>
            {preview.targets.map(item => (
              <View key={item.target} style={stylesUi.platform}>
                <Text style={stylesUi.platformTitle}>
                  {item.target.replace(/_/g, ' ')} · {item.state.replace(/_/g, ' ')}
                </Text>
                <Text style={stylesUi.hint}>{item.reason}</Text>
                {item.target_palette && (
                  <Text style={stylesUi.hint}>
                    Actual palette: {formatStyle(item.target_palette)}
                    {' · '}stages: {item.target_stages}
                    {' · '}candidates: {item.target_candidates}
                  </Text>
                )}
                {item.adaptations.map(adaptation => (
                  <Text key={adaptation} style={stylesUi.warning}>
                    Adaptation: {formatStyle(adaptation)}
                  </Text>
                ))}
              </View>
            ))}
            <Text style={stylesUi.hint}>
              Preview estimates source feasibility only. It does not create,
              compile, execute or legally approve a game.
            </Text>
          </View>
        )}

        <TouchableOpacity accessibilityRole="button" testID="dragon-native-export"
          disabled={busy || loading || !isEditor || !attested || !approved ||
            targets.length < 1 || !title.trim() || !projectDocument ||
            (customGame && style === "fixed_screen_puzzle" &&
              (!validatedBoards || validatedBoards.length !== stageCount))}
          style={[stylesUi.action, (busy || !isEditor || !attested || !approved ||
            targets.length < 1 || loading) && stylesUi.disabled]} onPress={generate}>
          <Text style={stylesUi.actionText}>
            {busy ? 'Generating source ZIP…' : 'Generate original native source ZIP'}
          </Text>
        </TouchableOpacity>
        {failure ? <Text accessibilityRole="alert" style={stylesUi.warning}>{failure}</Text> : null}
        {success ? <Text accessibilityRole="alert" style={stylesUi.ok}>{success}</Text> : null}
        <Text style={stylesUi.hint}>
          Your source ZIP is produced in memory and returned directly to this device.
          The app does not compile console binaries, approve third-party rights,
          promote Dragon knowledge, or grant progression XP.
        </Text>
      </ScrollView>
    </SafeAreaView>
  );
}

export default function DragonNativeProductionRoute() {
  return <StudioLoginGate><NativeSourceEditor /></StudioLoginGate>;
}

const stylesUi = StyleSheet.create({
  root: { flex: 1, backgroundColor: '#0c1420' },
  page: { padding: 20, gap: 13, paddingBottom: 42, maxWidth: 940, width: '100%', alignSelf: 'center' },
  heading: { fontSize: 26, color: '#e5f4ed', fontWeight: '700' },
  label: { fontWeight: '700', fontSize: 16, color: '#d5e7dc', marginTop: 10 },
  copy: { fontSize: 14, lineHeight: 21, color: '#c2d3cd' },
  hint: { fontSize: 12, lineHeight: 19, color: '#9aaabb' },
  link: { fontSize: 15, color: '#9fddbc', paddingVertical: 8 },
  chips: { gap: 8, paddingVertical: 8 },
  chip: { borderRadius: 16, paddingHorizontal: 12, paddingVertical: 9, backgroundColor: '#253d4b' },
  selected: { backgroundColor: '#416d58' },
  chipText: { fontSize: 13, color: '#effff7' },
  input: { borderWidth: 1, borderColor: '#45675b', borderRadius: 10,
    padding: 12, color: '#f7fffc', backgroundColor: '#182833' },
  platform: { backgroundColor: '#192a34', borderRadius: 12, padding: 12, gap: 5 },
  preview: { backgroundColor: '#142834', borderWidth: 1, borderColor: '#345660',
    borderRadius: 14, padding: 14, gap: 10 },
  artSprites: { flexDirection: 'row', flexWrap: 'wrap', gap: 16, justifyContent: 'space-around' },
  pixelCanvas: { width: 122, height: 122, flexDirection: 'row', flexWrap: 'wrap',
    borderWidth: 1, borderColor: '#4e756e', backgroundColor: '#09131b' },
  counter: { flexDirection: 'row', alignItems: 'center', gap: 10, paddingVertical: 4 },
  counterButton: { backgroundColor: '#326f56', borderRadius: 10, minWidth: 42,
    padding: 10, alignItems: 'center' },
  platformTitle: { fontWeight: '700', color: '#e4f7ec', fontSize: 15 },
  section: { padding: 14, borderRadius: 12, gap: 8, backgroundColor: '#162a36' },
  consent: { padding: 14, borderRadius: 12, backgroundColor: '#1d3540' },
  action: { backgroundColor: '#326f56', borderRadius: 12, alignItems: 'center', padding: 15 },
  disabled: { opacity: 0.45 },
  actionText: { fontWeight: '700', color: '#fff' },
  warning: { color: '#f6bab1', fontSize: 14, lineHeight: 22 },
  ok: { color: '#aff2c8', fontSize: 14, lineHeight: 22 },
});
