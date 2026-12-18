import React, { useEffect, useRef, useState } from 'react';
import { ScrollView, StyleSheet, Text, TextInput, TouchableOpacity, View } from 'react-native';
import { getAuthEpoch } from '../../auth/gameforgeAuth';
import { useStudioAuth } from '../../auth/StudioLoginGate';
import {
  newProjectNote, projectNoteClient, ProjectNoteError, type NewNote, type SavedNote,
} from '../../product/projectNoteClient';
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
    setContext(''); setCode(''); setDecision(''); setRetry(null); setWriting(false);
  };
  const run = async (action: 'load' | 'save' | 'retire', id = '') => {
    if (request.current || epoch !== getAuthEpoch()) return;
    const ctl = new AbortController();
    const current = () => !ctl.signal.aborted && epoch === getAuthEpoch();
    request.current = ctl;
    setPending(true);
    resetResults();
    try {
      const client = projectNoteClient(project, epoch, ctl.signal);
      if (action === 'load') {
        const notes = await client.list(query);
        if (current()) {
          setRows(notes);
          setStatus(query.trim() ? 'Closest matches by meaning, up to five.' : 'Most recent notes, up to twenty.');
        }
      } else if (action === 'save') {
        const input = retry ?? newProjectNote(project, context, code, decision);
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
        clearDraft(); setCleanup(''); setQuery('');
      }
      if (action === 'retire' && cause instanceof ProjectNoteError && cause.status === 404) setCleanup('');
      if (action === 'save' && cause instanceof ProjectNoteError && [409, 422].includes(cause.status)) setRetry(null);
      setError(cause instanceof ProjectNoteError ? cause.message : 'Request interrupted. Check saved notes before trying again.');
    } finally {
      if (current()) { request.current = null; setPending(false); }
    }
  };

  return <ScrollView keyboardShouldPersistTaps="handled" style={s.dialogScroll} contentContainerStyle={p.content}>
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
          <Action label={expanded === note.session_id ? 'Collapse' : 'Read note'} action={() => {
            setConfirm(''); setExpanded(expanded === note.session_id ? '' : note.session_id);
          }} />
          {editor && !cleanup && <Action danger label="Remove" action={() => setConfirm(note.session_id)} />}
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
