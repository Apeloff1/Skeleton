/** One designer for the saved-source section in Studio and Forge. */
import React from 'react';
import { StyleSheet, Text, TextInput, View } from 'react-native';
import {
  ARCHETYPES, buildRunRequest, FALLBACK_BEATS, PLAYABLE_SLICES, PLAYABLE_TUNING_EFFECTS,
  questionnaireReducer, VISION_MAX, type QuestionnaireAction, type QuestionnaireState,
} from '../questionnaire';
import {
  editSourceRequest, sourceEditorState, sourceReviewKey, sourceSettings,
} from '../sourceDraft';
import type { DraftSnapshot } from '../sourceDraftStorage';
import type { ForgeProject, SavedForgeRequest } from '../durableForgeClient';
import type { RunRequest } from '../types';
import { Banner, Button, Chip } from './primitives';
import DesignInstruments from './DesignInstruments';
import { C } from './theme';

type Request = RunRequest | SavedForgeRequest;
type Props = {
  project: ForgeProject;
  epoch: number;
  request: Request;
  busy: string;
  blocked: boolean;
  onSubmit: (request: Request, review: string) => Promise<void>;
  onQuestionnaire?: () => void;
  onProtectEdits?: (protectedEdits: boolean) => void;
};

export function SourceSettingsEditor({ editor, dispatch, disabled }: {
  editor: QuestionnaireState;
  dispatch: (action: QuestionnaireAction) => void;
  disabled: boolean;
}) {
  const [tuning, setTuning] = React.useState(false);
  const [answers, setAnswers] = React.useState(false);
  const scene = editor.playable;
  const mode = PLAYABLE_SLICES.find(item => item.id === scene?.mode);
  const quest = editor.quest;
  return <View style={s.stack} testID="forge-draft-editor">
    <Text style={s.title}>Game brief</Text>
    <TextInput accessibilityLabel="Source draft game brief" testID="forge-draft-vision"
      multiline editable={!disabled} maxLength={VISION_MAX} style={s.input}
      placeholder="Describe the world, the player and the goal" placeholderTextColor={C.mute}
      value={editor.vision} onChangeText={vision => dispatch({ type: 'setVision', vision })} />
    <Text style={s.hint}>{editor.vision.length} / {VISION_MAX} characters</Text>
    <Text style={s.title}>World systems</Text>
    <View style={s.row} accessibilityRole="radiogroup" accessibilityLabel="Source world systems">
      {ARCHETYPES.map(({ id, label }) => <Chip key={id} label={label} disabled={disabled}
        selected={editor.options.archetype === id} testID={'forge-draft-world-' + id}
        onPress={() => dispatch({ type: 'setOption', key: 'archetype', value: id })} />)}
    </View>
    <Text style={s.title}>Playable scene</Text>
    <View style={s.row} accessibilityRole="radiogroup" accessibilityLabel="Playable source scene">
      <Chip label="World only" disabled={disabled} selected={!scene?.enabled} testID="forge-draft-scene-off"
        onPress={() => dispatch({ type: 'setPlayableEnabled', value: false })} />
      {[{ id: 'auto', label: 'Automatic' }, ...PLAYABLE_SLICES].map(item => (
        <Chip key={item.id} label={item.label} selected={!!scene?.enabled && (scene.mode ?? 'auto') === item.id}
          disabled={disabled} testID={'forge-draft-scene-' + item.id}
          onPress={() => {
            dispatch({ type: 'setPlayableEnabled', value: true });
            dispatch({ type: 'setPlayableMode', value: item.id });
          }} />
      ))}
    </View>
    {scene?.enabled ? <>
      <Text style={s.copy}>{mode ? mode.hint : 'Forge picks a scene from the world systems.'}</Text>
      {mode ? <Text style={s.hint}>{PLAYABLE_TUNING_EFFECTS[mode.id].join(' · ')}</Text> : null}
      <Chip label="Start in the playable scene" role="checkbox" disabled={disabled || quest?.enabled}
        selected={!!scene.launch} testID="forge-draft-launch"
        onPress={() => dispatch({ type: 'setPlayableMainScene', value: !scene.launch })} />
    </> : null}
    <Chip label="Add a room quest" role="checkbox" selected={!!quest?.enabled} disabled={disabled}
      onPress={() => dispatch({ type: 'setQuestEnabled', value: !quest?.enabled })} testID="forge-draft-quest" />
    {quest?.enabled ? <>
      <Text style={s.hint}>The game starts in the world. Choose how many rooms to visit.</Text>
      <View style={s.row} accessibilityRole="radiogroup" accessibilityLabel="Quest objectives">
        {[1, 2, 3, 4, 5, 6, 7, 8].map(length => <Chip key={length} label={String(length)}
          a11yLabel={length === 1 ? 'One room' : length + ' rooms'} disabled={disabled}
          selected={quest.length === length} testID={'forge-draft-quest-' + length}
          onPress={() => dispatch({ type: 'setQuestLength', value: length })} />)}
      </View>
    </> : null}
    <Button compact tone="ghost" label={(answers ? 'Hide' : 'Edit') + ' design answers (' + Object.keys(editor.beats).length + ')'}
      onPress={() => setAnswers(!answers)} testID="forge-draft-answers" />
    {answers ? <>
      <Text style={s.hint}>Select a choice again to clear it. Existing questionnaire answers stay with the brief.</Text>
      {FALLBACK_BEATS.map(beat => <View key={beat.id} style={s.stack}>
        <Text style={s.copy}>{beat.prompt}</Text>
        <View style={s.row} accessibilityRole="radiogroup" accessibilityLabel={beat.prompt}>
          {beat.options.map(value => <Chip key={value} label={value.replace(/_/g, ' ')}
            disabled={disabled} selected={editor.beats[beat.id] === value}
            onPress={() => dispatch({ type: 'setBeat', beat: beat.id, value })} />)}
        </View>
      </View>)}
      {Object.entries(editor.beats).filter(([id, value]) => !FALLBACK_BEATS.some(beat => beat.id === id && beat.options.includes(value)))
        .map(([id, value]) => <Button key={id} label={'Clear ' + id + ' · ' + value} compact tone="ghost" disabled={disabled}
          onPress={() => dispatch({ type: 'setBeat', beat: id, value: null })} />)}
      {editor.galaxyProfile ? <Button label="Detach Galaxy profile" compact tone="ghost" disabled={disabled}
        onPress={() => dispatch({ type: 'clearGalaxyProfile' })} /> : null}
      {(['era', 'generation'] as const).map(key => editor.options[key] && <Button key={key} compact tone="ghost"
        label={'Unpin ' + key + ' · ' + editor.options[key]} disabled={disabled}
        onPress={() => dispatch({ type: 'setOption', key, value: null })} />)}
    </> : null}
    <Button compact tone="ghost" label={(tuning ? 'Hide' : 'Tune') + ' design instruments (' + Object.keys(editor.instruments).length + '/10)'}
      onPress={() => setTuning(!tuning)} testID="forge-draft-tune" />
    {tuning && !disabled ? <DesignInstruments axes={editor.instruments}
      onAxis={(axis, value) => dispatch({ type: 'setAxis', axis, value })}
      onReset={() => dispatch({ type: 'resetAxes' })} /> : null}
  </View>;
}

type Confirmation = 'delete' | 'replace' | 'reopen' | 'close';

/** The parent keys this component to the active account and exact project revision. */
export default function SourceDraftPanel({ project, epoch, request, busy, blocked, onSubmit, onQuestionnaire, onProtectEdits }: Props) {
  const [snapshot, setSnapshot] = React.useState<DraftSnapshot | null>(null);
  const [editor, setEditor] = React.useState<QuestionnaireState | null>(null);
  const [review, setReview] = React.useState<string | null>(null);
  const [working, setWorking] = React.useState(false);
  const [confirmation, setConfirmation] = React.useState<Confirmation | null>(null);
  const [error, setError] = React.useState('');
  const [message, setMessage] = React.useState('');
  const generation = React.useRef(0);
  const lock = React.useRef(false);
  const selected = editor ? buildRunRequest(editor) : request;
  const key = sourceReviewKey(project, epoch, selected);
  const reviewed = key === review;
  const disabled = !!busy || working;
  const dirty = React.useMemo(() => {
    if (!editor) return false;
    if (snapshot?.status !== 'ready') return true;
    try { return JSON.stringify(sourceSettings(editor)) !== JSON.stringify(snapshot.draft.settings); }
    catch { return true; }
  }, [editor, snapshot]);

  React.useEffect(() => {
    onProtectEdits?.(dirty || working);
    return () => onProtectEdits?.(false);
  }, [dirty, working, onProtectEdits]);

  // Storage is deliberately lazy. An unavailable device store cannot disable
  // the server library or open a compiler request.
  const device = React.useCallback(async (action: 'read' | 'reopen' | 'save' | 'delete',
    change?: Parameters<typeof import('../sourceDraftStorage').sourceDraftOperation>[3]) => {
    if (lock.current) return;
    const op = ++generation.current;
    const current = () => generation.current === op;
    lock.current = true;
    setWorking(true); setError(''); setConfirmation(null); setMessage('');
    try {
      const { sourceDraftOperation } = await import('../sourceDraftStorage');
      const next = await sourceDraftOperation(project, epoch, current, change);
      if (!current()) return;
      setSnapshot(next);
      if (action === 'reopen') {
        if (next.status !== 'ready') throw new Error('This draft is no longer available. Your current choices are unchanged.');
        setEditor(sourceEditorState(next.draft.settings)); setReview(null);
        setMessage('Restored this device’s saved design. Review before starting a build.');
      } else if (action === 'save') {
        setMessage('Saved on this device. Your project history is unchanged.');
      } else if (action === 'delete') {
        setEditor(null); setReview(null); setMessage('Device draft removed. Your saved builds are unchanged.');
      }
    } catch (reason) {
      if (current()) setError(reason instanceof Error ? reason.message.slice(0, 220) : 'Device drafts are unavailable.');
    } finally {
      if (current()) { lock.current = false; setWorking(false); }
    }
  }, [project, epoch]);
  React.useEffect(() => {
    void device('read');
    return () => { generation.current++; lock.current = false; };
  }, [device]);

  function edit() {
    try {
      setEditor(editSourceRequest(request)); setReview(null); setConfirmation(null); setError(''); setMessage('');
    } catch {
      setError('This brief uses settings the editor cannot change. You can still build the exact saved brief or use the questionnaire.');
    }
  }
  function dispatch(action: QuestionnaireAction) {
    if (disabled || lock.current) return;
    setEditor(previous => previous && questionnaireReducer(previous, action));
    setConfirmation(null); setReview(null); setMessage(''); setError('');
  }
  function confirm(action: Confirmation) {
    if (disabled || lock.current) return;
    setConfirmation(null);
    if (action === 'close') { setEditor(null); setReview(null); setMessage(''); setError(''); return; }
    if (!snapshot) return;
    if (action === 'reopen') { void device('reopen'); return; }
    try {
      const draft = action === 'replace' && editor ? {
        settings: sourceSettings(editor), version: project.version, updatedAt: Date.now(),
      } : null;
      if (action === 'replace' && !draft) return;
      void device(action === 'delete' ? 'delete' : 'save', { revision: snapshot.revision, draft });
    } catch { setError('Check the draft size and remove any credentials before saving.'); }
  }
  const question = confirmation && {
    delete: 'Delete the device draft and discard any open edits?',
    replace: 'Replace the previous draft on this device?',
    reopen: 'Discard unsaved changes and reopen the device draft?',
    close: 'Discard unsaved changes and return to the original brief?',
  }[confirmation];

  async function build() {
    if (!reviewed || disabled || blocked || lock.current) return;
    lock.current = true;
    setReview(null); setConfirmation(null);
    try { await onSubmit(selected, key); }
    finally { lock.current = false; }
  }

  return <View style={s.stack} testID="forge-source-designer">
    <Text style={s.title} accessibilityRole="header">{editor ? 'Source editor' : onQuestionnaire ? 'Selected saved brief' : 'Current questionnaire'}</Text>
    {!editor ? <Text style={s.copy}>{selected.vision || 'Edit the brief below to describe your game.'}</Text> : null}
    {editor ? <SourceSettingsEditor editor={editor} dispatch={dispatch} disabled={disabled} /> : null}
    <View style={s.device}>
      <Text style={s.title}>Device draft{dirty ? ' · Unsaved changes' : ''}</Text>
      <Text style={s.hint}>Only this project version on this device. Anyone with device storage access can read it. Keep credentials out of your brief.</Text>
      {snapshot?.status === 'ready' ? <Text testID="forge-draft-date" style={s.hint}>Last saved {new Date(snapshot.draft.updatedAt).toLocaleString()}</Text> : null}
      {snapshot?.status === 'damaged' ? <Banner tone="warn">The draft failed verification. Remove it to save a new one.</Banner> : null}
      <View style={s.row}>
        {!editor && request.target === 'godot' ? <Button compact label="Edit a copy" testID="forge-draft-edit" onPress={edit} disabled={disabled} /> : null}
        {editor ? <Button compact label="Save device draft" testID="forge-draft-save"
          disabled={disabled || !dirty || !snapshot || snapshot.status === 'damaged'}
          onPress={() => snapshot?.status === 'ready' ? setConfirmation('replace') : confirm('replace')} /> : null}
        {snapshot?.status === 'ready' ? <Button compact tone="secondary" label="Reopen draft" testID="forge-draft-reopen"
          onPress={() => dirty ? setConfirmation('reopen') : confirm('reopen')} disabled={disabled} /> : null}
        {editor ? <Button compact tone="ghost" label="Close editor" testID="forge-draft-close"
          onPress={() => dirty ? setConfirmation('close') : confirm('close')} disabled={disabled} /> : null}
        {snapshot && snapshot.status !== 'empty' ? <Button compact tone="ghost" label="Delete draft" testID="forge-draft-delete"
          onPress={() => setConfirmation('delete')} disabled={disabled} /> : null}
        {error ? <Button compact tone="ghost" label="Check device storage" onPress={() => void device('read')} disabled={disabled} /> : null}
      </View>
      {confirmation ? <>
        <Text style={s.copy} accessibilityRole="alert">{question}</Text>
        <View style={s.row}>
          <Button compact label="Confirm" testID="forge-draft-confirm" tone={confirmation === 'delete' ? 'danger' : 'secondary'}
            disabled={disabled} onPress={() => confirm(confirmation)} />
          <Button compact label="Keep editing" tone="ghost" onPress={() => setConfirmation(null)} />
        </View>
      </> : null}
      {error ? <Banner tone="bad" testID="forge-draft-error">{error}</Banner> : null}
      {message ? <Text style={s.hint} accessibilityLiveRegion="polite">{message}</Text> : null}
    </View>
    {!editor && onQuestionnaire ? <Button label="Use current questionnaire instead" tone="ghost" compact onPress={onQuestionnaire} disabled={disabled} /> : null}
    <Text style={s.title}>Source build · v{project.version}</Text>
    <Text style={s.copy}>Godot · {selected.archetype} · {selected.era || 'Automatic era'} · {selected.generation || 'Automatic hardware'}</Text>
    <Text style={s.hint}>{selected.playable_content ? (selected.playable_archetype || 'Automatic scene') + (selected.playable_main_scene ? ' at startup' : ' from the world') : 'World only'}
      {selected.quest_content ? ' · ' + (selected.quest_length || 3) + ' quest steps' : ''}
      {' · ' + Object.keys(selected.answers).length + ' answers · ' + Object.keys(selected.operator_axes || {}).length + ' instruments'}
      {selected.galaxy_profile ? ' · Galaxy profile attached' : ''}</Text>
    <Text style={s.hint}>Starting a build sends this brief to your local server for a source ZIP. Run the game and native tests separately.</Text>
    <Chip label="I reviewed this source build" role="checkbox" selected={reviewed} color={C.green}
      onPress={() => setReview(reviewed ? null : key)} disabled={disabled || !!confirmation || selected.target !== 'godot' || !selected.vision.trim()}
      testID="forge-source-scope" />
    <Button label="Start saved source build" onPress={() => void build()}
      disabled={disabled || blocked || !!confirmation || !reviewed || selected.target !== 'godot' || !selected.vision.trim()}
      busy={busy === 'submit'} testID="forge-saved-build-start" />
    {selected.target !== 'godot' ? <Text style={s.hint}>Select Godot in the questionnaire to use this source-build library.</Text> : null}
  </View>;
}

const s = StyleSheet.create({
  stack: { gap: 10, marginVertical: 6 },
  row: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  device: { borderRadius: 12, borderColor: C.borderStrong, borderWidth: 1, backgroundColor: C.cardAlt, padding: 12, gap: 8 },
  title: { color: C.textStrong, fontSize: 14, fontWeight: '700' },
  copy: { color: C.text, fontSize: 14, lineHeight: 21 },
  hint: { color: C.mute, fontSize: 13, lineHeight: 19 },
  input: { color: C.textStrong, backgroundColor: C.cardAlt, borderColor: C.border, borderWidth: 1,
    borderRadius: 10, minHeight: 112, padding: 12, fontSize: 15, lineHeight: 21, textAlignVertical: 'top' },
});
