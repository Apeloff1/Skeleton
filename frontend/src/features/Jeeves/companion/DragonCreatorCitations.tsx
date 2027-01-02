import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { StyleSheet, Text, TextInput, TouchableOpacity, View } from 'react-native';
import { useRouter } from 'expo-router';

import { getAuthEpoch, subscribeAuthChanges } from '../../../auth/gameforgeAuth';
import { validCreatorCitations, type CreatorCitation } from '../../../product/dragonCreatorProject';
import {
  dragonCreatorCitation, resolveDragonCitation, searchDragonReferences,
  dragonReviewAdvice, type DragonDesignReference, type DragonKnowledgeCandidate,
} from '../../../product/dragonKnowledgeClient';

type Props = {
  raw: string; disabled: boolean; readOnly: boolean;
  onChange: (previous: string, next: string) => void;
};
type Inspection = { index: number; review: DragonKnowledgeCandidate };
type ActionProps = { label: string; onPress: () => void; disabled?: boolean; secondary?: boolean; testID?: string };

function Action({ label, onPress, disabled = false, secondary = false, testID }: ActionProps) {
  return <TouchableOpacity accessibilityRole="button" accessibilityLabel={label} accessibilityState={{ disabled }}
    disabled={disabled} onPress={onPress} testID={testID} style={[s.button, secondary && s.secondary, disabled && s.disabled]}>
    <Text style={s.action}>{label}</Text>
  </TouchableOpacity>;
}

/** Review content is transient. Only the existing four citation fields may enter the project. */
export default function DragonCreatorCitations({ raw, disabled, readOnly, onChange }: Props) {
  const router = useRouter();
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<DragonDesignReference[] | null>(null);
  const [inspected, setInspected] = useState<Inspection | null>(null);
  const [status, setStatus] = useState('');
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const active = useRef<AbortController | null>(null);
  const citations = useMemo(() => {
    try {
      const entries: unknown = JSON.parse(raw);
      return validCreatorCitations(entries) ? entries : null;
    } catch { return null; }
  }, [raw]);

  const clear = useCallback(() => {
    active.current?.abort();
    active.current = null;
    setResults(null);
    setInspected(null);
    setStatus('');
    setError('');
    setNotice('');
  }, []);
  // Manual edits, opening a revision and identity changes always invalidate
  // in-flight requests. A stale answer must never alter another draft.
  useLayoutEffect(() => {
    clear();
    const unsubscribe = subscribeAuthChanges(() => { clear(); setQuery(''); });
    return () => { unsubscribe(); active.current?.abort(); };
  }, [clear, raw, disabled]);
  useEffect(() => {
    const sources = inspected ? [inspected.review] : results ?? [];
    if (!sources.length) return;
    const remaining = Math.min(30000, ...sources.map(row => Date.parse(row.valid_until) - Date.now()));
    const timer = setTimeout(() => {
      clear();
      setNotice('This source check expired. Search or check the saved citation again.');
    }, Math.max(0, remaining));
    return () => clearTimeout(timer);
  }, [results, inspected, clear]);

  async function read<T>(message: string, operation: (signal: AbortSignal) => Promise<T>, accept: (value: T) => void) {
    if (active.current || disabled) return;
    clear();
    const request = new AbortController();
    const epoch = getAuthEpoch();
    active.current = request;
    const current = () => !request.signal.aborted && active.current === request && getAuthEpoch() === epoch;
    setStatus(message);
    try {
      const result = await operation(request.signal);
      if (current()) accept(result);
    } catch (failure) {
      if (current()) setError(failure instanceof Error ? failure.message : 'This reference could not be checked. Try again.');
    } finally {
      if (current()) { active.current = null; setStatus(''); }
    }
  }

  const search = () => {
    if (!query.trim()) return;
    void read('Searching reviewed notes…', signal => searchDragonReferences(query, signal),
      page => setResults(page.references));
  };
  const write = (next: CreatorCitation[]) => {
    if (readOnly || disabled || !validCreatorCitations(next)) return;
    clear();
    onChange(raw, JSON.stringify(next, null, 2));
  };
  const attach = (ref: DragonDesignReference) => {
    const citation = dragonCreatorCitation(ref);
    if (readOnly || !citations || citations.length >= 32 || citations.some(entry => entry.source_id === citation.source_id)) return;
    void read('Checking the original review and permission…', signal => resolveDragonCitation(citation, signal, ref),
      () => write([...citations, citation]));
  };
  const blocked = disabled || !!status;
  return <View style={s.stack}>
    <Text style={s.heading}>Dragon design references · {citations ? citations.length + ' / 32' : 'check JSON'}</Text>
    <Text style={s.small}>Keep the title, URL and revision with your project. Write the design in your own words above. Saved citations carry no source permissions. Save the project to keep edits.</Text>
    {!citations && <Text accessibilityRole="alert" style={s.error}>Repair the citation JSON below before attaching a reference. Your text has been preserved.</Text>}
    {citations?.map((entry, index) => {
      const review = inspected?.index === index ? inspected.review : null;
      const dragon = /^crawler-review:[0-9a-f]{64}$/.test(entry.source_id);
      return <View key={entry.source_id + ':' + index} style={s.card}>
        <Text style={s.label}>{index + 1}. {entry.title || 'Untitled citation'}</Text>
        <Text selectable style={s.small}>{entry.url}</Text>
        <Text style={s.small}>{dragon ? 'Dragon revision' : 'Manual citation'} · {entry.revision_digest.slice(0, 12)}</Text>
        {review && <View style={s.stack}>
          <Text style={s.ok}>Review checked · {review.mechanic.replaceAll('_', ' ')}</Text>
          <Text style={s.label}>{review.title}</Text>
          <Text selectable style={s.text}>{review.statement}</Text>
          <Text selectable style={s.quote}>{review.exact_quote}</Text>
          <Text style={s.small}>Characters {review.start + 1}–{review.end} · {review.review?.rationale}</Text>
          <Text style={s.small}>Permission {review.review?.rights_reference} expires {new Date(review.valid_until).toLocaleString()}. Design research only. Factual accuracy is unverified and training is unauthorized.</Text>
        </View>}
        <View style={s.row}>
          {dragon && <Action label={review ? 'Hide review' : 'Check saved citation'} testID={'dragon-citation-check-' + index}
            disabled={blocked} onPress={() => review ? clear() : void read('Checking current source permission…',
              signal => resolveDragonCitation(entry, signal), value => setInspected({ index, review: value }))} />}
          {!readOnly && <Action label={'Remove citation ' + (index + 1)} disabled={blocked} secondary
            onPress={() => write(citations.filter((_, i) => i !== index))} />}
        </View>
      </View>;
    })}
    {citations?.length === 32 && <Text style={s.small}>All citation slots are in use. Remove one to attach another.</Text>}
    <TextInput testID="dragon-citation-query" accessibilityLabel="Search Dragon for design references"
      editable={!disabled} style={s.input} value={query} maxLength={300} returnKeyType="search" onSubmitEditing={search}
      onChangeText={value => { clear(); setQuery(value); }} placeholder="Try movement or level design" placeholderTextColor="#96abba" />
    <View style={s.row}>
      <Action label="Find reviewed notes" testID="dragon-citation-search" disabled={blocked || !query.trim()} onPress={search} />
      {(results || status || inspected || query) ? <Action label={status ? 'Cancel check' : 'Clear results'} secondary
        onPress={() => { clear(); setQuery(''); }} /> : null}
      <Action label="Review & practice" disabled={blocked} secondary onPress={() => {
        clear(); router.push({ pathname: '/crawler', params: { pane: 'review' } });
      }} />
    </View>
    {!!status && <Text accessibilityLiveRegion="polite" style={s.text}>{status}</Text>}
    {!!notice && <Text accessibilityLiveRegion="polite" style={s.small}>{notice}</Text>}
    {!!error && <Text accessibilityRole="alert" style={s.error}>{error}</Text>}
    {results?.length === 0 && <Text accessibilityLiveRegion="polite" style={s.small}>No current matches. Try another term or review a captured passage in Review &amp; practice.</Text>}
    {results?.map((ref, index) => {
      const existing = citations?.find(entry => entry.source_id === ref.review_pin.source_id);
      return <View key={ref.reference_id} style={s.card}>
        <Text style={s.ok}>{ref.mechanic.replaceAll('_', ' ')} · reviewed design note</Text>
        <Text selectable style={s.label}>{ref.statement}</Text>
        <Text selectable style={s.quote}>{ref.exact_quote}</Text>
        {!!dragonReviewAdvice(ref) && <Text style={s.small}>{dragonReviewAdvice(ref)}</Text>}
        <Text selectable style={s.small}>{ref.citation.source_title} · {ref.source_url}</Text>
        <Text style={s.small}>Source use expires {new Date(ref.valid_until).toLocaleString()}. Research only, with no training rights or factual verification.</Text>
        {existing ? <Text style={s.small}>This source is already in the brief. Check the saved citation above.</Text>
          : !readOnly && <Action label="Check and attach citation" disabled={blocked || !citations || citations.length >= 32}
              testID={'dragon-citation-attach-' + index} onPress={() => attach(ref)} />}
      </View>;
    })}
  </View>;
}

const s = StyleSheet.create({
  stack: { gap: 10 }, row: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  heading: { fontSize: 17, fontWeight: '700', color: '#e2f5ee', marginTop: 6 },
  label: { fontSize: 15, fontWeight: '600', color: '#e2f5ee', lineHeight: 22 },
  text: { color: '#d3e7e4', lineHeight: 21 }, small: { color: '#b6ced5', fontSize: 13, lineHeight: 19 },
  card: { borderRadius: 10, backgroundColor: '#0d202a', padding: 12, gap: 8 },
  quote: { borderLeftWidth: 2, borderLeftColor: '#82d8af', color: '#d3e7e4', lineHeight: 21, paddingLeft: 10 },
  error: { color: '#ffbeb5', lineHeight: 21 }, ok: { color: '#9ce2c3', fontWeight: '600' },
  input: { color: '#fff', backgroundColor: '#0d202a', borderColor: '#52756c', borderWidth: 1, borderRadius: 10, minHeight: 44, padding: 12 },
  button: { minHeight: 44, padding: 12, alignItems: 'center', justifyContent: 'center', borderRadius: 10, backgroundColor: '#326f56' },
  secondary: { backgroundColor: '#294555' }, action: { color: '#fff', fontWeight: '600' }, disabled: { opacity: 0.45 },
});
