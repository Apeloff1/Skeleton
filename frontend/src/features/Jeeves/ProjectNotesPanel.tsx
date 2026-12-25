import React, { useEffect, useRef, useState } from 'react';
import { ScrollView, StyleSheet, Text, TextInput, TouchableOpacity, View } from 'react-native';
import * as Clipboard from 'expo-clipboard';
import {
  newPlaytest, outcomes, playtestPrefix, playtestProgress, readPlaytest, reviewReport,
  type Playtest, type PlaytestCatalog,
} from '../../product/manualPlaytest';
import { getAuthEpoch } from '../../auth/gameforgeAuth';
import { useStudioAuth } from '../../auth/StudioLoginGate';
import {
  newProjectNote, projectNoteClient, ProjectNoteError, type NewNote, type SavedNote,
} from '../../product/projectNoteClient';
import type { MechanicCatalog } from '../../product/mechanics';
import MechanicsLab from './MechanicsLab';
import s, { colors as C } from './ChatWorkspace.styles';

function Action({ label, action, disabled, danger, primary }: {
  label: string; action: () => void; disabled?: boolean; danger?: boolean; primary?: boolean;
}) {
  return <TouchableOpacity accessibilityRole="button" accessibilityState={{ disabled: !!disabled }}
    onPress={action} disabled={disabled} style={[s.button, primary && s.primaryButton, danger && s.dangerButton, disabled && s.disabled]}>
    <Text style={[s.buttonText, danger && s.dangerText]}>{label}</Text>
  </TouchableOpacity>;
}

export default function ProjectNotesPanel({ epoch }: { epoch: number }) {
  const { role } = useStudioAuth();
  const editor = role === 'admin' || role === 'editor';
  const [mechanics, setMechanics] = useState<MechanicCatalog | null>(null);
  const [playtest, setPlaytest] = useState<{ catalog: PlaytestCatalog; previous?: Playtest } | null>(null);
  const [project, setProject] = useState('game-builder');
  const [query, setQuery] = useState('');
  const [rows, setRows] = useState<SavedNote[] | null>(null);
  const [expanded, setExpanded] = useState('');
  const [confirm, setConfirm] = useState('');
  const [writing, setWriting] = useState(false);
  const [context, setContext] = useState('');
  const [code, setCode] = useState('');
  const [decision, setDecision] = useState('');
  const [retry, setRetry] = useState<NewNote | null>(null);
  const [cleanup, setCleanup] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => { request.current?.abort(); request.current = null; }, []);

  const resetResults = () => {
    setError(''); setStatus(''); setRows(null); setConfirm(''); setExpanded('');
  };
  const clearDraft = () => {
    setContext(''); setCode(''); setDecision(''); setMechanics(null); setPlaytest(null); setRetry(null); setWriting(false);
  };
  const run = async (action: 'load' | 'save' | 'retire' | 'playtest' | 'mechanics', id = '', report = '') => {
    if (request.current || epoch !== getAuthEpoch()) return;
    const ctl = new AbortController();
    const current = () => !ctl.signal.aborted && epoch === getAuthEpoch();
    request.current = ctl;
    setPending(true);
    if (action === 'playtest' || action === 'mechanics') { setError(''); setStatus(''); setConfirm(''); }
    else resetResults();
    try {
      const client = projectNoteClient(project, epoch, ctl.signal);
      if (action === 'mechanics') {
        const catalog = await client.mechanics();
        if (current()) setMechanics(catalog);
      } else if (action === 'playtest') {
        const catalog = await client.playtest();
        if (!current()) return;
        const old = rows?.find(row => row.session_id === id);
        const previous = old && readPlaytest(catalog, old.context);
        if (id && !previous) {
          setError('The saved checks differ from this edition. Start a new playtest to use the current guide.');
          return;
        }
        setPlaytest({ catalog, previous: previous ?? undefined });
      } else if (action === 'load') {
        const term = retry ? '' : query;
        const notes = await client.list(term);
        if (current()) {
          setRows(notes);
          setStatus(term.trim() ? 'Closest matches by meaning, up to five.' : 'Most recent notes, up to twenty.');
        }
      } else if (action === 'save') {
        const input = retry ?? (playtest ? newProjectNote(project, report, '', '')
          : newProjectNote(project, context, code, decision));
        setRetry(input);
        const { note, indexed } = await client.save(input);
        if (!current()) return;
        setQuery('');
        if (indexed) {
          clearDraft(); setRows([note]); setExpanded(note.session_id);
          setStatus('Note saved. Use Recent to see the rest of this project.');
        } else {
          setStatus('Saved to the project. Search indexing is pending. Retry to index the same note.');
        }
      } else {
        setCleanup(id);
        const removed = await client.retire(id);
        if (!current()) return;
        setCleanup(removed ? '' : id);
        setStatus(removed ? 'Note retired and removed from search.' : 'Note retired. Retry to clear its search index.');
      }
    } catch (cause) {
      if (!current()) return;
      if (cause instanceof ProjectNoteError && [401, 403].includes(cause.status)) {
        clearDraft(); setRows(null); setCleanup(''); setQuery('');
      }
      if (action === 'retire' && cause instanceof ProjectNoteError && cause.status === 404) setCleanup('');
      if (action === 'save' && cause instanceof ProjectNoteError && [409, 422].includes(cause.status)) setRetry(null);
      setError(cause instanceof ProjectNoteError ? cause.message : 'Request interrupted. Check saved notes before trying again.');
    } finally {
      if (current()) { request.current = null; setPending(false); }
    }
  };

  if (mechanics) return <MechanicsLab catalog={mechanics} project={project} epoch={epoch} editor={editor}
    close={message => {
      setMechanics(null);
      if (message) { clearDraft(); resetResults(); setQuery(''); setError(message); }
    }}
    draft={text => {
      if (!editor || epoch !== getAuthEpoch()) return;
      clearDraft(); resetResults(); setQuery(''); setContext(text); setWriting(true);
    }} />;

  if (playtest) return <ScrollView key="playtest" keyboardShouldPersistTaps="handled" style={s.dialogScroll} contentContainerStyle={p.content}>
    <Text style={s.muted}>Manual playtest · {project}</Text>
    {!!error && <Text style={s.errorText} accessibilityRole="alert">{error}</Text>}
    {(pending || !!status) && <Text accessibilityLiveRegion="polite" style={s.muted}>{pending ? 'Saving…' : status}</Text>}
    <PlaytestSheet {...playtest} editor={editor} pending={pending} retry={!!retry}
      save={report => void run('save', '', report)}
      close={() => {
        clearDraft(); setError(''); setStatus('');
        if (retry) { setQuery(''); void run('load'); }
      }} />
  </ScrollView>;

  return <ScrollView key="notes" keyboardShouldPersistTaps="handled" style={s.dialogScroll} contentContainerStyle={p.content}>
    <Text style={s.muted}>Private to your account. Notes stay out of chat and are never sent as prompts. Use the same project key to reopen them.</Text>
    <Text style={p.label}>Project key</Text>
    <TextInput accessibilityLabel="Notes project key" placeholder="game-builder" placeholderTextColor={C.textDim}
      value={project} maxLength={64} editable={!pending && !writing && !cleanup} autoCorrect={false} autoCapitalize="none"
      onChangeText={text => { resetResults(); setProject(text); setQuery(''); }} style={s.input} />
    {!!error && <Text style={s.errorText} accessibilityRole="alert">{error}</Text>}
    {(pending || !!status) && <Text accessibilityLiveRegion="polite" style={s.muted}>{pending ? 'Working…' : status}</Text>}
    {writing && editor ? <>
      <Text style={p.label}>Note</Text>
      <TextInput accessibilityLabel="Project note" value={context} editable={!pending && !retry} onChangeText={setContext}
        placeholder="What should you remember about this project?" placeholderTextColor={C.textDim}
        maxLength={4096} multiline style={[s.input, p.note]} />
      <TextInput accessibilityLabel="Optional code snippet" editable={!pending && !retry} value={code} onChangeText={setCode}
        placeholder="Optional code snippet" placeholderTextColor={C.textDim} maxLength={2048} multiline autoCapitalize="none" autoCorrect={false} style={s.input} />
      <TextInput accessibilityLabel="Optional design decision" editable={!pending && !retry} value={decision} onChangeText={setDecision}
        placeholder="Optional design decision" placeholderTextColor={C.textDim} maxLength={512} multiline style={s.input} />
      <Text style={s.muted}>Keep credentials out of notes. Only Save writes to memory. Closing discards unsaved text.</Text>
      <View style={p.actions}>
        <Action primary label={retry ? 'Retry same save' : 'Save note'} disabled={pending || !context.trim()} action={() => void run('save')} />
        <Action label={retry ? 'Check saved notes' : 'Cancel'} disabled={pending} action={() => {
          clearDraft(); resetResults(); setQuery(''); if (retry) void run('load');
        }} />
      </View>
    </> : <>
      <TextInput accessibilityLabel="Search private notes" placeholder="Search by meaning" placeholderTextColor={C.textDim}
        value={query} onChangeText={text => { resetResults(); setQuery(text); }} maxLength={240} editable={!pending}
        returnKeyType="search" onSubmitEditing={() => void run('load')} style={s.input} />
      <View style={p.actions}>
        <Action primary label={query.trim() ? 'Search' : 'Recent'} disabled={pending} action={() => void run('load')} />
        {!!query && <Action label="Clear" disabled={pending} action={() => { setQuery(''); resetResults(); }} />}
        <Action label="Mechanic lab" disabled={pending || !!cleanup} action={() => void run('mechanics')} />
        <Action label="Playtest" disabled={pending || !!cleanup} action={() => void run('playtest')} />
        {editor && <Action label="New note" disabled={pending || !!cleanup} action={() => { resetResults(); setQuery(''); setWriting(true); }} />}
        {!!cleanup && <Action label="Retry removal" disabled={pending} action={() => void run('retire', cleanup)} />}
      </View>
      {!editor && <Text style={s.muted}>Editors and administrators can save or retire notes.</Text>}
      {rows?.length === 0 && <Text style={s.muted}>{query.trim() ? 'No indexed matches. Clear the search and check Recent.' : 'No saved notes for this project.'}</Text>}
      {rows?.map(note => <View key={note.session_id} style={p.card}>
        <Text style={s.muted}>{new Date(note.timestamp).toLocaleString()}</Text>
        <Text selectable style={p.text} numberOfLines={expanded === note.session_id ? undefined : 3}>
          {expanded === note.session_id ? note.context : note.excerpt ?? note.context}
        </Text>
        {expanded === note.session_id && <>
          {note.code_snippets.map((line, i) => <Text key={i} style={p.code} selectable>{line}</Text>)}
          {note.decisions.map((line, i) => <Text key={i} style={p.text} selectable>• {line}</Text>)}
        </>}
        {confirm === note.session_id ? <>
          <Text style={s.muted}>Permanently remove this note and its search entries?</Text>
          <View style={p.actions}>
            <Action danger label="Confirm removal" action={() => void run('retire', note.session_id)} />
            <Action label="Keep note" action={() => setConfirm('')} />
          </View>
        </> : <View style={p.actions}>
          <Action disabled={pending} label={expanded === note.session_id ? 'Collapse' : 'Read note'} action={() => {
            setConfirm(''); setExpanded(expanded === note.session_id ? '' : note.session_id);
          }} />
          {expanded === note.session_id && note.context.startsWith(playtestPrefix) && !cleanup &&
            <Action label="Retest build" disabled={pending} action={() => void run('playtest', note.session_id)} />}
          {editor && !cleanup && <Action disabled={pending} danger label="Remove" action={() => setConfirm(note.session_id)} />}
        </View>}
      </View>)}
    </>}
  </ScrollView>;
}

const p = StyleSheet.create({
  content: { gap: 10, paddingBottom: 8 },
  label: { color: C.text, fontWeight: '700', fontSize: 14 },
  actions: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  note: { minHeight: 88, textAlignVertical: 'top' },
  card: { borderRadius: 12, borderWidth: 1, borderColor: C.border, backgroundColor: C.bg, padding: 12, gap: 8 },
  text: { color: C.text, fontSize: 15, lineHeight: 22 },
  code: { color: C.textMuted, fontSize: 13, backgroundColor: C.surfaceAlt, padding: 8 },
});

function PlaytestSheet({ catalog, previous, editor, pending, retry, save, close }: {
  catalog: PlaytestCatalog; previous?: Playtest; editor: boolean; pending: boolean; retry: boolean;
  save: (report: string) => void; close: () => void;
}) {
  const [review, setReview] = useState<Playtest | null>(() => previous ? newPlaytest(previous.track) : null);
  const [index, setIndex] = useState(() => Math.max(0, previous?.findings.findIndex(row => row.outcome === 'Fix') ?? 0));
  const [guidance, setGuidance] = useState(false);
  const [preview, setPreview] = useState(false);
  const [copyStatus, setCopyStatus] = useState('');
  if (!review) return <>
    <Text style={s.suggestionTitle}>What are you testing?</Text>
    <Text style={s.muted}>Play your build and record what you see. Jeeves suggests what to inspect. These are your observations and cannot qualify a release.</Text>
    <View style={p.actions}>
      {catalog.tracks.map(track =>
        <Action key={track.key} label={track.title} action={() => setReview(newPlaytest(track))} />)}
    </View>
    <Text style={p.label}>Watch the player</Text>
    {catalog.observer_notes.map(line => <Text style={s.muted} key={line}>• {line}</Text>)}
    <Text style={p.label}>Evidence to collect</Text>
    {catalog.evidence_to_capture.map(line => <Text style={s.muted} key={line}>• {line}</Text>)}
    <Action label="Back to notes" action={close} />
  </>;

  const { track, findings, build } = review;
  const { criterion, guidance: steps } = track.checks[index];
  const finding = findings[index];
  const prior = previous?.findings[index];
  const summary = playtestProgress(review, previous);
  const previousIssue = findings.map((_, n) => (n + index + 1) % findings.length)
    .find(n => n !== index && previous?.findings[n].outcome === 'Fix' && findings[n].outcome === 'Untested');
  const locked = pending || retry;
  const ready = !!build.trim() && (summary.fixes + summary.working > 0 || findings.some(row => row.observation.trim()));
  const report = reviewReport(review);
  const select = (n: number) => { setIndex(n); setGuidance(false); setPreview(false); setCopyStatus(''); };
  const update = (change: Partial<typeof finding>) => {
    setReview({ ...review, findings: findings.map((row, n) => n === index ? { ...row, ...change } : row) });
  };
  const copy = async () => {
    try {
      if (await Clipboard.setStringAsync(report)) { setCopyStatus('Report copied to the device clipboard.'); return; }
    } catch { /* Keep the selectable preview available. */ }
    setCopyStatus('Select and copy the report text below.');
  };

  return <>
    <View style={p.actions}>
      <Text style={s.suggestionTitle}>{track.title}</Text>
      <Text style={s.muted} accessibilityLiveRegion="polite">{summary.working} work · {summary.fixes} to fix · {summary.untested} untested</Text>
    </View>
    {!!previous && <Text style={s.muted}>Since {previous.build} · {summary.resolved} fixed · {summary.regressions} regressed · {summary.awaitingRetest} issues to retest</Text>}
    {preview || locked ? <>
      <View style={p.actions}>
        {!locked && <Action label="Edit findings" action={() => select(index)} />}
        <Action label="Copy report" action={() => void copy()} />
      </View>
      {!!copyStatus && <Text style={s.muted} accessibilityLiveRegion="polite">{copyStatus}</Text>}
      <Text selectable style={p.text}>{report}</Text>
    </> : <>
      <TextInput accessibilityLabel="Build name or version" placeholder={previous ? 'New build name or version' : 'Build name or version'}
        value={build} maxLength={80} autoCapitalize="none" autoCorrect={false}
        onChangeText={value => setReview({ ...review, build: value.replace(/[\r\n\u2028\u2029]/g, ' ') })}
        style={s.input} placeholderTextColor={C.textDim} />
      <View style={p.card}>
        <Text style={s.muted}>Check {index + 1} of {findings.length}</Text>
        <Text style={s.suggestionTitle} accessibilityLiveRegion="polite">{criterion}</Text>
        {prior && <Text style={s.muted}>Last time · {prior.outcome}{prior.observation && ' · ' + prior.observation}</Text>}
        <View style={p.actions}>
          {outcomes.map(label => {
            const selected = label === finding.outcome;
            return <TouchableOpacity key={label} accessibilityRole="radio" accessibilityState={{ checked: selected }}
              onPress={() => update({ outcome: label })} style={[s.button, selected && s.selectedModel]}>
              <Text style={s.buttonText}>{selected ? '✓ ' : ''}{label}</Text>
            </TouchableOpacity>;
          })}
        </View>
        <TextInput accessibilityLabel="Observation for this check" value={finding.observation} maxLength={140}
          placeholder="What happened? Include time or scene." placeholderTextColor={C.textDim} style={s.input}
          onChangeText={value => update({ observation: value.replace(/[\r\n\u2028\u2029]/g, ' ') })} />
        <View style={p.actions}>
          <Action label="Previous" disabled={index === 0} action={() => select(index - 1)} />
          <Action label="Next" primary disabled={index === findings.length - 1} action={() => select(index + 1)} />
          {previousIssue !== undefined && <Action label="Next issue to retest" action={() => select(previousIssue)} />}
          <Action label={guidance ? 'Hide guide' : 'Jeeves guide'} action={() => setGuidance(!guidance)} />
        </View>
        {guidance && steps.map(line => <Text key={line} style={s.muted}>• {line}</Text>)}
      </View>
      <Text style={s.muted}>Enter the build and record at least one finding. Closing discards unsaved work.{editor ? ' Save creates a new private note.' : ''}</Text>
    </>}
    <View style={p.actions}>
      {!preview && !locked && <Action label="Preview report" disabled={!ready} action={() => setPreview(true)} />}
      {editor && (preview || locked) && <Action label={retry ? 'Retry same save' : 'Save playtest'} primary
        disabled={pending || !ready} action={() => save(report)} />}
      <Action label={retry ? 'Check saved notes' : 'Back to notes'} disabled={pending} action={close} />
    </View>
    {!editor && <Text style={s.muted}>You can copy the report. Saving requires an editor or administrator.</Text>}
  </>;
}
