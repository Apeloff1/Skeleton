import React, { useEffect, useRef, useState } from 'react';
import { ScrollView, StyleSheet, Text, TextInput, TouchableOpacity, View } from 'react-native';
import * as Clipboard from 'expo-clipboard';
import { getAuthEpoch } from '../../auth/gameforgeAuth';
import {
  mechanicInput, mechanicNotes, parseSetting, type MechanicCatalog, type MechanicFamily, type MechanicRun,
} from '../../product/mechanics';
import { projectNoteClient, ProjectNoteError } from '../../product/projectNoteClient';
import s, { colors as C } from './ChatWorkspace.styles';

const PAGE_SIZE = 6;

function Button({ label, action, hint, primary, disabled }: {
  label: string; action: () => void; hint?: string; primary?: boolean; disabled?: boolean;
}) {
  return <TouchableOpacity accessibilityRole="button" accessibilityLabel={hint ?? label}
    accessibilityState={{ disabled: !!disabled }} disabled={disabled} onPress={action}
    style={[s.button, p.button, primary && s.primaryButton, disabled && s.disabled]}>
    <Text style={[s.buttonText, p.wrap, primary && p.onPrimary]}>{label}</Text>
  </TouchableOpacity>;
}

function Setting({ label, min, max, value, update, pending }: {
  label: string; min: number; max: number; value: string; update: (text: string) => void; pending: boolean;
}) {
  const parsed = parseSetting(value, min, max);
  return <View style={p.setting}>
    <View style={p.caption}>
      <Text style={s.suggestionTitle}>{label}</Text>
      <Text style={[s.muted, parsed === null && p.invalid]}>{min} to {max}</Text>
    </View>
    <View style={s.row}>
      <Button label="−" hint={'Decrease ' + label} disabled={pending || parsed === null || parsed === min}
        action={() => update(String(Number(value) - 1))} />
      <TextInput accessibilityLabel={label} accessibilityHint={'Whole number from ' + min + ' to ' + max}
        value={value} onChangeText={update} keyboardType={min < 0 ? 'numbers-and-punctuation' : 'number-pad'}
        editable={!pending} selectTextOnFocus maxLength={6} autoCorrect={false}
        style={[s.input, p.number, parsed === null && p.invalidBorder]} />
      <Button label="+" hint={'Increase ' + label} disabled={pending || parsed === null || parsed === max}
        action={() => update(String(Number(value) + 1))} />
    </View>
  </View>;
}

function Result({ family, run, heading }: { family: MechanicFamily; run: MechanicRun; heading: string }) {
  const { input, preview } = run;
  return <View style={p.card}>
    <Text style={p.accent}>{heading} · Variant {input.variant}</Text>
    <Text style={s.suggestionTitle} selectable>{preview.name}</Text>
    {family.controls.length > 0 && <Text style={s.muted}>
      {family.controls.map(c => c.label + ' ' + input.controls[c.key]).join(' · ')}
    </Text>}
    <Text selectable style={p.summary}>{preview.summary}</Text>
    {preview.lines.map((line, i) => <Text key={i} selectable style={s.muted}>{line}</Text>)}
  </View>;
}

export default function MechanicsLab({ catalog, project, epoch, editor, close, draft }: {
  catalog: MechanicCatalog; project: string; epoch: number; editor: boolean;
  close: (error?: string) => void; draft: (note: string) => void;
}) {
  const [filter, setFilter] = useState('');
  const [page, setPage] = useState(0);
  const [family, setFamily] = useState<MechanicFamily | null>(null);
  const [variant, setVariant] = useState('1');
  const [values, setValues] = useState<Record<string, string>>({});
  const [baseline, setBaseline] = useState<MechanicRun>();
  const [result, setResult] = useState<MechanicRun>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [copyStatus, setCopyStatus] = useState('');
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  const defaults = (selected: MechanicFamily) => {
    setError(''); setVariant('1');
    setValues(Object.fromEntries(selected.controls.map(c => [c.key, String(c.initial)])));
  };
  const preview = async () => {
    if (!family || request.current || epoch !== getAuthEpoch()) return;
    const ctl = new AbortController();
    const active = () => !ctl.signal.aborted && epoch === getAuthEpoch();
    request.current = ctl;
    setPending(true); setError(''); setCopyStatus('');
    try {
      const client = projectNoteClient(project, epoch, ctl.signal);
      const run = await client.previewMechanic(family, variant, values);
      if (active()) setResult(run);
    } catch (cause) {
      if (!active()) return;
      if (cause instanceof ProjectNoteError && [401, 403].includes(cause.status)) {
        close(cause.message);
        return;
      }
      setError(cause instanceof ProjectNoteError ? cause.message : 'The preview was interrupted. Run it again.');
    } finally {
      if (active()) { request.current = null; setPending(false); }
    }
  };

  if (!family) {
    const term = filter.trim().toLowerCase();
    const matches = catalog.families.filter(f =>
      [f.title, f.key, ...f.controls.map(c => c.label)].some(name => name.toLowerCase().includes(term)));
    const start = page * PAGE_SIZE;
    return <ScrollView key={'library-' + page} keyboardShouldPersistTaps="handled" style={s.dialogScroll} contentContainerStyle={p.content}>
      <View style={p.row}>
        <Text style={s.suggestionTitle} accessibilityRole="header">Mechanic lab</Text>
        <Button label="Back to notes" action={() => close()} />
      </View>
      <Text style={s.muted}>Try a rule, tune the numbers and compare the results. Previews use sample data and leave your game unchanged.</Text>
      <TextInput accessibilityLabel="Find a mechanic" value={filter} onChangeText={q => { setFilter(q); setPage(0); }}
        placeholder="Search mechanics or controls" placeholderTextColor={C.textDim}
        autoCorrect={false} autoCapitalize="none" maxLength={64} style={s.input} />
      <Text style={s.muted} accessibilityLiveRegion="polite">
        {matches.length ? (start + 1) + '–' + Math.min(start + PAGE_SIZE, matches.length) + ' of ' + matches.length
          + ' mechanics · ' + matches.reduce((sum, f) => sum + f.count, 0) + ' variants' : 'No matches. Try another term.'}
      </Text>
      {matches.slice(start, start + PAGE_SIZE).map(item =>
        <TouchableOpacity key={item.key} accessibilityRole="button" accessibilityLabel={item.title}
          accessibilityHint={'Choose from ' + item.count + ' variants'}
          onPress={() => { defaults(item); setFamily(item); }} style={p.item}>
          <Text style={[s.suggestionTitle, p.wrap]}>{item.title}</Text>
          <Text style={p.accent}>{item.count} ›</Text>
        </TouchableOpacity>)}
      <View style={p.row}>
        {matches.length > PAGE_SIZE && <>
          <Button label="Previous" disabled={!page} action={() => setPage(page - 1)} />
          <Button label="Next" disabled={start + PAGE_SIZE >= matches.length} action={() => setPage(page + 1)} />
        </>}
        {!!filter && <Button label="Clear search" action={() => { setPage(0); setFilter(''); }} />}
      </View>
    </ScrollView>;
  }

  const input = mechanicInput(family, variant, values);
  const same = !!baseline && !!input && input.variant === baseline.input.variant
    && family.controls.every(c => input.controls[c.key] === baseline.input.controls[c.key]);
  const choose = () => {
    setBaseline(undefined); setResult(undefined); setFamily(null); setError('');
  };
  const copy = async (text: string) => {
    if (epoch !== getAuthEpoch()) return;
    try {
      if (await Clipboard.setStringAsync(text)) { setCopyStatus('Copied to the device clipboard.'); return; }
    } catch { /* The user can still select the displayed results. */ }
    setCopyStatus('Clipboard unavailable. Select the result text to copy it.');
  };
  return <ScrollView key={result ? 'result' : 'tune'} keyboardShouldPersistTaps="handled"
    style={s.dialogScroll} contentContainerStyle={p.content}>
    <View style={p.row}>
      <Text style={[s.suggestionTitle, p.wrap]} accessibilityRole="header">{family.title}</Text>
      <Button label="All mechanics" disabled={pending} action={choose} />
    </View>
    {result ? <>
      <Text style={s.muted} accessibilityLiveRegion="polite">{baseline ? 'Comparison ready' : 'Preview ready'} · {project}</Text>
      {baseline && <Result family={family} heading="A · Baseline" run={baseline} />}
      <Result family={family} heading={baseline ? 'B · Comparison' : 'Preview'} run={result} />
      <View style={p.row}>
        {(family.count > 1 || family.controls.some(c => c.max > c.min)) &&
          <Button primary label={baseline ? 'Use B as baseline' : 'Compare changes'} action={() => {
            setBaseline(result); setResult(undefined);
            if (family.count > 1) setVariant(String(result.input.variant % family.count + 1));
          }} />}
        <Button label={baseline ? 'Adjust B' : 'Adjust inputs'} action={() => setResult(undefined)} />
        <Button label="Copy results" action={() => void copy(mechanicNotes(result, baseline))} />
        {editor && <Button label="Draft note" action={() => {
          if (epoch === getAuthEpoch()) draft(mechanicNotes(result, baseline));
        }} />}
      </View>
      {!!copyStatus && <Text style={s.muted} accessibilityLiveRegion="polite">{copyStatus}</Text>}
      {editor && <Text style={s.muted}>Review and edit the draft before saving it to this project.</Text>}
    </> : <>
      {!!baseline && <Text style={s.muted}>Comparing with variant {baseline.input.variant} · {baseline.preview.summary}</Text>}
      <Setting label="Variant" min={1} max={family.count} value={variant} pending={pending} update={setVariant} />
      {family.controls.map(c => <Setting key={c.key} label={c.label} min={c.min} max={c.max} pending={pending}
        value={values[c.key]} update={v => setValues(old => ({ ...old, [c.key]: v }))} />)}
      {!family.controls.length && <Text style={s.muted}>This mechanic has fixed inputs.</Text>}
      {!input && <Text style={p.invalid} accessibilityRole="alert">Enter a whole number in each range.</Text>}
      {same && <Text style={s.muted}>Change a setting to compare against the baseline.</Text>}
      {!!error && <Text style={s.errorText} accessibilityRole="alert">{error}</Text>}
      <View style={p.row}>
        <Button primary label={pending ? 'Running…' : baseline ? 'Compare results' : 'Run preview'}
          disabled={pending || !input || same} action={() => void preview()} />
        <Button label="Reset inputs" disabled={pending} action={() => defaults(family)} />
        {!!baseline && <Button label="Clear baseline" disabled={pending} action={() => setBaseline(undefined)} />}
      </View>
    </>}
    <Button label={pending ? 'Cancel preview' : 'Back to notes'} action={() => { request.current?.abort(); close(); }} />
  </ScrollView>;
}

const p = StyleSheet.create({
  content: { gap: 10, paddingBottom: 10 },
  row: { flexDirection: 'row', alignItems: 'center', flexWrap: 'wrap', gap: 8 },
  caption: { flexGrow: 1, flexShrink: 1, flexBasis: 108 },
  wrap: { flexShrink: 1 },
  button: { maxWidth: '100%', minWidth: 44, paddingHorizontal: 11 },
  onPrimary: { color: C.onPrimary },
  item: { flexDirection: 'row', justifyContent: 'space-between', gap: 8, alignItems: 'center',
    minHeight: 48, borderWidth: 1, borderColor: C.borderStrong, borderRadius: 10, backgroundColor: C.surface, padding: 10 },
  setting: { flexDirection: 'row', flexWrap: 'wrap', gap: 6, alignItems: 'center', justifyContent: 'space-between' },
  number: { width: 84, paddingHorizontal: 5, fontVariant: ['tabular-nums'], textAlign: 'center' },
  invalidBorder: { borderColor: C.accentGold },
  invalid: { color: C.accentGold },
  accent: { color: C.primaryHover, fontWeight: '700', fontSize: 14 },
  card: { borderWidth: 1, borderRadius: 12, borderColor: C.borderStrong, backgroundColor: C.bg, padding: 12, gap: 6 },
  summary: { color: C.text, lineHeight: 21, fontSize: 15 },
});
