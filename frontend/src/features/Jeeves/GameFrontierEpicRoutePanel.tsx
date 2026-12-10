/** Authenticated source-derived Epic travel audits, no fictitious native portal claims. */
import React, { useMemo, useState } from 'react';
import { ScrollView, Text, TextInput, TouchableOpacity, View } from 'react-native';
import {
  auditForgeRoutes, type ForgeDocument,
  type ForgeRouteAudit, type ForgeRouteAuditRequest,
} from '../../product/gameFrontierAuthoringClient';

type Props = {
  projectId: string;
  document: ForgeDocument | null;
  selectedLayer: string;
  siblingLayers: string[];
  disabled: boolean;
};

function SampleButton({label, press, disabled}: {
  label: string; press: () => void; disabled: boolean;
}) {
  return <TouchableOpacity accessibilityRole="button" accessibilityLabel={label}
      disabled={disabled} onPress={press}
      style={{borderWidth:1, borderRadius:7, borderColor:'#52748c',
              padding:10, opacity:disabled ? .5 : 1}}>
    <Text style={{color:'#e2f1ff'}}>{label}</Text>
  </TouchableOpacity>;
}

export default function GameFrontierEpicRoutePanel({
  projectId, document: source, selectedLayer, siblingLayers, disabled,
}: Props) {
  const [payload, setPayload] = useState('');
  const [busy, setBusy] = useState(false);
  const [report, setReport] = useState<ForgeRouteAudit | null>(null);
  const [error, setError] = useState('');
  const scopedLayers = useMemo(
    () => [selectedLayer, ...siblingLayers.filter(name => name !== selectedLayer)]
      .filter((name, index, selected) => selected.indexOf(name) === index).slice(0,8),
    [selectedLayer, siblingLayers],
  );
  const sample = () => {
    const layers = scopedLayers.map(id => source?.layers.find(x => x.id === id))
      .filter((layer): layer is NonNullable<typeof layer> => !!layer)
      .filter(layer => layer.size[0] > 1 && layer.size[1] > 0);
    if (!layers.length) return;
    const data: ForgeRouteAuditRequest = {
      scenarios: layers.map((layer, index) => {
        const row = Math.floor((layer.size[1] - 1) / 2);
        return {
          scenario_id: 'epic_route_' + (index + 1),
          layer: layer.id,
          start: [0, row],
          goal: [layer.size[0] - 1, row],
          require_alternate: false,
        };
      }),
    };
    setPayload(JSON.stringify(data, null, 2));
    setReport(null); setError('');
  };
  const run = async () => {
    if (!source || busy || disabled) return;
    setBusy(true); setError(''); setReport(null);
    try {
      const parsed: unknown = JSON.parse(payload);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        throw new Error('Supply valid route scenarios as JSON.');
      }
      const result = await auditForgeRoutes(projectId,
        parsed as ForgeRouteAuditRequest);
      if (result.project_sha256 !== source.source_sha256 ||
          result.source_version !== source.expected_version) {
        throw new Error('The saved game revision changed. Reload before interpreting witnesses.');
      }
      setReport(result);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally { setBusy(false); }
  };
  return <View style={{gap:7}}>
    <Text style={{color:'#e4f0ff', fontWeight:'700'}}>
      Epic authored-route assurance
    </Text>
    <Text style={{color:'#a8c3d8', fontSize:12}}>
      Inspect source-bound tile routes in up to eight authored layers.
      These reference witnesses do not test cross-layer transfers or certify
      movement in a native Godot game.
    </Text>
    <View style={{flexDirection:'row', flexWrap:'wrap', gap:8}}>
      <SampleButton label="Generate routes from selected layers"
        disabled={disabled || busy || !source} press={sample}/>
      <SampleButton label={busy ? 'Checking source…' : 'Audit Epic routes'}
        disabled={disabled || busy || !source || !payload} press={() => {void run();}}/>
    </View>
    <TextInput accessibilityLabel="Epic authored route scenarios JSON"
      value={payload} onChangeText={setPayload} multiline
      autoCapitalize="none" autoCorrect={false}
      editable={!busy && !disabled} maxLength={64000}
      style={{color:'#e7f3ff', backgroundColor:'#202936',
              fontFamily:'monospace', padding:12,
              minHeight:130, textAlignVertical:'top', borderRadius:8}}
    />
    {!!error && <Text accessibilityRole="alert" style={{color:'#ffb0a8'}}>{error}</Text>}
    {report && <View style={{gap:5}}>
      <Text style={{color:report.failed_count ? '#f3cc88' : '#b9dfc8'}}>
        {report.passed_count}/{report.scenario_count} source routes reachable
        {' · '}{new Set(report.scenarios.map(scenario => scenario.layer)).size} live layers
      </Text>
      {report.scenarios.map(scenario => <Text key={scenario.scenario_id}
        style={{color:scenario.passed ? '#b6ddeb' : '#e9c096'}}>
        {scenario.scenario_id}: {scenario.primary.reachable
          ? scenario.primary.steps + ' tile moves'
          : 'unreachable'}
        {scenario.require_alternate
          ? scenario.alternate?.reachable ? ' · independent alternate verified'
            : ' · no independent alternate' : ''}
        {scenario.failure ? ' · '+scenario.failure : ''}
      </Text>)}
      <ScrollView horizontal>
        <Text selectable style={{color:'#91a9bf', fontSize:11}}>
          Source SHA-256: {report.project_sha256}{'\n'}
          Verified source version: {report.source_version}{'\n'}
          Replay receipt: {report.receipt_sha256}
        </Text>
      </ScrollView>
      <Text style={{color:'#9fb3c8',fontSize:11}}>
        Source-only reference replay; this report is not a native-engine
        playthrough, movement-controller test, or release certification.
      </Text>
    </View>}
  </View>;
}
