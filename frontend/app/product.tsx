import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  SafeAreaView,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  useWindowDimensions,
  View,
} from 'react-native';
import { useRouter } from 'expo-router';
import { markBootClean } from '../src/utils/bootTracer';
import StudioOfficePanel from '../src/features/Office/StudioOfficePanel';

import {
  PRODUCT_CAPABILITIES,
  PRODUCT_HOME_SHORTCUTS,
  ProductPillar,
  capabilitiesFor,
} from '../src/product/productCatalog';
import { INSTALLED_SURFACES } from '../src/product/surfaceAtlas';
import { probeAppHealth } from '../src/product/appHealthClient';
import type { AppHealthSnapshot } from '../src/product/appHealthClient';

const PILLARS: readonly { id: ProductPillar; title: string; subtitle: string }[] = [
  { id: 'create', title: 'Create', subtitle: 'Design, generate and ship worlds and playable projects.' },
  { id: 'play', title: 'Play', subtitle: 'Launch builds, simulations and generated game experiences.' },
  { id: 'learn', title: 'Learn', subtitle: 'Use Jeeves and Academy to reason, practice and improve.' },
  { id: 'operate', title: 'Operate', subtitle: 'Observe agents, builds, policy, audit and runtime health.' },
];

const pillarSearchText = (pillar: ProductPillar) => {
  const definition = PILLARS.find((candidate) => candidate.id === pillar);
  return definition ? `${definition.title} ${definition.subtitle}` : pillar;
};

export default function ProductShellRoute() {
  const router = useRouter();
  const { width } = useWindowDimensions();
  const [query, setQuery] = useState('');
  const [health, setHealth] = useState<AppHealthSnapshot | null>(null);
  const [healthLoading, setHealthLoading] = useState(false);
  const normalizedQuery = query.trim().toLowerCase();
  const isWide = width >= 760;

  const refreshHealth = useCallback(async (signal?: AbortSignal) => {
    setHealthLoading(true);
    try {
      const snapshot = await probeAppHealth(2_500, signal);
      if (!signal?.aborted) setHealth(snapshot);
    } finally {
      if (!signal?.aborted) setHealthLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    // Health checks are advisory; an unreachable backend must not create an
    // unhandled rejection or block the local-first product shell.
    void refreshHealth(controller?.signal).catch(() => {});
    return () => {
      try { controller?.abort(); } catch {}
    };
  }, [refreshHealth]);

  useEffect(() => {
    // Only an actually committed product screen counts as a clean boot.
    // Two paint frames avoid clearing a real crash-loop inside the launcher.
    let cancelled = false;
    let firstFrame = 0;
    let secondFrame = 0;
    firstFrame = requestAnimationFrame(() => {
      if (cancelled) return;
      secondFrame = requestAnimationFrame(() => {
        if (!cancelled) void markBootClean().catch(() => {});
      });
    });
    return () => {
      cancelled = true;
      cancelAnimationFrame(firstFrame);
      cancelAnimationFrame(secondFrame);
    };
  }, []);

  const visibleCapabilities = useMemo(() => {
    if (!normalizedQuery) return PRODUCT_CAPABILITIES;

    const searchTerms = normalizedQuery.split(/\s+/).filter(Boolean);

    return PRODUCT_CAPABILITIES.filter((capability) => {
      const searchable = [
        capability.title,
        capability.description,
        capability.pillar,
        pillarSearchText(capability.pillar),
        capability.backendSurface ?? '',
        ...capability.actions.flatMap((action) => [action.title, action.description, action.operation ?? action.navigationId]),
      ]
        .join(' ')
        .toLowerCase();

      return searchTerms.every((term) => searchable.includes(term));
    });
  }, [normalizedQuery]);

  const visibleIds = useMemo(
    () => new Set(visibleCapabilities.map((capability) => capability.id)),
    [visibleCapabilities],
  );

  const counts = useMemo(
    () => Object.fromEntries(
      PILLARS.map((pillar) => [
        pillar.id,
        capabilitiesFor(pillar.id).filter((capability) => visibleIds.has(capability.id)).length,
      ]),
    ) as Record<ProductPillar, number>,
    [visibleIds],
  );

  const visiblePillars = useMemo(
    () => PILLARS.filter((pillar) => counts[pillar.id] > 0),
    [counts],
  );

  const matchingSurfaces = useMemo(() => {
    if (!normalizedQuery) return [];
    const searchTerms = normalizedQuery.split(/\s+/).filter(Boolean);
    return INSTALLED_SURFACES.filter((surface) => {
      const haystack = `${surface.title} ${surface.description} ${surface.href} ${surface.pillar}`.toLowerCase();
      return searchTerms.every((term) => haystack.includes(term));
    }).slice(0, 8);
  }, [normalizedQuery]);

  const clearSearch = () => setQuery('');

  return (
    <SafeAreaView style={styles.safe}>
      <ScrollView
        contentContainerStyle={[styles.page, isWide && styles.pageWide]}
        keyboardShouldPersistTaps="handled"
      >
        <View style={styles.hero}>
          <Text style={styles.eyebrow}>SKELETON</Text>
          <Text style={styles.title}>One product. Four pillars.</Text>
          <Text style={styles.subtitle}>
            The consolidated runtime is surfaced as Create, Play, Learn and Operate while mined systems remain behind stable product contracts.
          </Text>
          <View style={styles.metricsRow}>
            <Metric label={normalizedQuery ? 'Matches' : 'Capabilities'} value={String(visibleCapabilities.length)} />
            <Metric label="Pillars" value={String(normalizedQuery ? visiblePillars.length : PILLARS.length)} />
            <Metric
              label="Runtime"
              value={
                healthLoading && !health
                  ? 'Checking'
                  : health?.ok
                    ? 'Healthy'
                    : health?.contractSource && health.contractSource !== 'runtime'
                      ? 'Partial'
                      : health
                        ? 'Degraded'
                        : 'Unknown'
              }
            />
            <Metric
              label="Actions"
              value={health?.product?.available ? `${health.product.ready_actions}/${health.product.canonical_actions}` : '—'}
            />
          </View>
        </View>

        <TouchableOpacity
          testID="product-surface-atlas"
          accessibilityRole="button"
          accessibilityLabel="Open every installed surface"
          accessibilityHint="Search routes that are installed in this build, including tools outside the pillar cards"
          onPress={() => router.push('/surfaces' as never)}
          style={styles.atlasBanner}
        >
          <View style={styles.journeysCopy}>
            <Text style={styles.journeysTitle}>Every installed surface →</Text>
            <Text style={styles.journeysText}>
              {INSTALLED_SURFACES.length} routes ship with this build. Open the index when a tool is not on a pillar card.
            </Text>
          </View>
        </TouchableOpacity>

        <TouchableOpacity
          testID="product-guided-journeys"
          accessibilityRole="button"
          accessibilityLabel="Open guided workflows and resume your work"
          accessibilityHint="Connect creating, learning, game knowledge and Studio without losing your place"
          onPress={() => router.push('/journeys' as never)}
          style={styles.journeysBanner}
        >
          <View style={styles.journeysCopy}>
            <Text style={styles.journeysTitle}>Build with guided workflows →</Text>
            <Text style={styles.journeysText}>Research → create → refine → release. Choose a goal, select a build and resume across connected tools.</Text>
          </View>
        </TouchableOpacity>

        <StudioOfficePanel variant="compact" />

        <View style={styles.shortcutSection}>
          <Text style={styles.searchTitle}>Open a workspace</Text>
          <Text style={styles.searchSubtitle}>
            Direct access to existing Studio, Academy and Jeeves tools; no duplicate interface.
          </Text>
          <View style={styles.shortcutGrid}>
            {PRODUCT_HOME_SHORTCUTS.map((shortcut) => (
              <TouchableOpacity
                key={shortcut.id}
                testID={`product-shortcut-${shortcut.id}`}
                accessibilityRole="button"
                accessibilityLabel={`Open ${shortcut.title}`}
                onPress={() => router.push(shortcut.href as never)}
                style={styles.shortcutButton}
              >
                <Text style={styles.shortcutText}>{shortcut.title} →</Text>
              </TouchableOpacity>
            ))}
          </View>
        </View>

        <View style={styles.healthPanel}>
          <View style={styles.healthHeader}>
            <View style={styles.healthCopy}>
              <Text style={styles.healthTitle}>Application runtime</Text>
              <Text style={styles.healthSubtitle}>
                {health?.application
                  ? `${health.application.name} v${health.application.version} · ${health.contractSource} contract · assembled runtime health`
                  : 'Canonical application runtime health from the assembly contract.'}
              </Text>
            </View>
            <TouchableOpacity
              accessibilityRole="button"
              accessibilityLabel="Refresh application runtime health"
              disabled={healthLoading}
              onPress={() => void refreshHealth()}
              style={[styles.healthRefresh, healthLoading && styles.healthRefreshDisabled]}
              activeOpacity={0.78}
            >
              <Text style={styles.healthRefreshText}>{healthLoading ? 'Checking…' : 'Refresh'}</Text>
            </TouchableOpacity>
          </View>
          <View style={styles.healthServices}>
            {(health?.services.length ? health.services : [
              { name: 'backend' as const },
              { name: 'skeleton' as const },
            ]).map((item) => {
              const name = item.name;
              const service = 'ok' in item ? item : health?.services.find((candidate) => candidate.name === name);
              const state = healthLoading && !service ? 'checking' : service?.ok ? 'healthy' : service ? 'degraded' : 'unknown';
              const label = name === 'backend'
                ? 'Application API'
                : name === 'skeleton'
                  ? 'Skeleton engine'
                  : 'Mongo state';
              return (
                <View key={name} style={styles.healthService}>
                  <View style={styles.healthServiceTop}>
                    <Text style={styles.healthServiceName}>{label}</Text>
                    <Text style={[
                      styles.healthState,
                      state === 'healthy' ? styles.healthGood : state === 'degraded' ? styles.healthBad : styles.healthMuted,
                    ]}>
                      {state.toUpperCase()}
                    </Text>
                  </View>
                  <Text style={styles.healthDetail}>
                    {service
                      ? `${service.status ?? '—'} · ${service.latencyMs} ms · ${service.detail}`
                      : 'Awaiting first probe'}
                  </Text>
                </View>
              );
            })}
          </View>
        </View>

        <View style={styles.searchPanel}>
          <View style={styles.searchHeader}>
            <View style={styles.searchCopy}>
              <Text style={styles.searchTitle}>Find a capability</Text>
              <Text style={styles.searchSubtitle}>
                Search names, pillars, descriptions, operations and backend surfaces.
              </Text>
            </View>
            {normalizedQuery ? (
              <TouchableOpacity
                accessibilityRole="button"
                accessibilityLabel="Clear capability search"
                onPress={clearSearch}
                hitSlop={{ top: 10, bottom: 10, left: 10, right: 10 }}
                style={styles.clearButton}
              >
                <Text style={styles.clearButtonText}>Clear</Text>
              </TouchableOpacity>
            ) : null}
          </View>
          <TextInput
            accessibilityLabel="Search capabilities"
            accessibilityHint="Filters capabilities across all four product pillars"
            value={query}
            onChangeText={setQuery}
            placeholder="Try “build”, “agents”, “academy”…"
            placeholderTextColor="#667085"
            autoCapitalize="none"
            autoCorrect={false}
            returnKeyType="search"
            style={styles.searchInput}
          />
          <Text style={styles.resultSummary} accessibilityLiveRegion="polite">
            {normalizedQuery
              ? `${visibleCapabilities.length} ${visibleCapabilities.length === 1 ? 'capability' : 'capabilities'} and ${matchingSurfaces.length} ${matchingSurfaces.length === 1 ? 'direct surface' : 'direct surfaces'} for “${query.trim()}”`
              : `${PRODUCT_CAPABILITIES.length} capabilities · ${INSTALLED_SURFACES.length} installed surfaces`}
          </Text>
          {matchingSurfaces.length > 0 ? (
            <View style={styles.surfaceHits}>
              {matchingSurfaces.map((surface) => (
                <TouchableOpacity
                  key={surface.id}
                  testID={`product-surface-${surface.id}`}
                  accessibilityRole="button"
                  accessibilityLabel={`Open ${surface.title}`}
                  onPress={() => router.push(surface.href as never)}
                  style={styles.surfaceHit}
                >
                  <Text style={styles.surfaceHitTitle}>{surface.title}</Text>
                  <Text style={styles.surfaceHitHref}>{surface.href}</Text>
                </TouchableOpacity>
              ))}
              <TouchableOpacity
                accessibilityRole="button"
                accessibilityLabel="Show every match in the index"
                onPress={() => router.push(`/surfaces?q=${encodeURIComponent(query.trim())}` as never)}
                style={styles.surfaceMore}
              >
                <Text style={styles.surfaceMoreText}>Show every match in the index</Text>
              </TouchableOpacity>
            </View>
          ) : null}
        </View>

        {visiblePillars.map((pillar) => (
          <View key={pillar.id} style={styles.section}>
            <View style={styles.sectionHeader}>
              <View style={styles.sectionCopy}>
                <Text style={styles.sectionTitle}>{pillar.title}</Text>
                <Text style={styles.sectionSubtitle}>{pillar.subtitle}</Text>
              </View>
              <Text style={styles.count} accessibilityLabel={`${counts[pillar.id]} capabilities`}>
                {counts[pillar.id]}
              </Text>
            </View>
            <View style={styles.grid}>
              {capabilitiesFor(pillar.id)
                .filter((capability) => visibleIds.has(capability.id))
                .map((capability) => (
                  <TouchableOpacity
                    key={capability.id}
                    accessibilityRole="button"
                    accessibilityLabel={`${capability.title}${capability.experimental ? ', lab' : ''}`}
                    accessibilityHint={`Open ${capability.title}. ${capability.description}`}
                    style={[styles.card, isWide ? styles.cardWide : styles.cardNarrow]}
                    activeOpacity={0.78}
                    onPress={() => router.push(capability.href as never)}
                  >
                    <View style={styles.cardTop}>
                      <Text style={styles.cardTitle}>{capability.title}</Text>
                      {capability.experimental ? <Text style={styles.badge}>LAB</Text> : null}
                    </View>
                    <Text style={styles.cardDescription}>{capability.description}</Text>
                    <Text style={styles.surface}>{capability.backendSurface ?? 'local runtime'}</Text>
                  </TouchableOpacity>
                ))}
            </View>
          </View>
        ))}

        {normalizedQuery && visibleCapabilities.length === 0 ? (
          <View style={styles.emptyState} accessibilityLiveRegion="polite">
            <Text style={styles.emptyTitle}>No capabilities found</Text>
            <Text style={styles.emptySubtitle}>
              Try a broader term, a feature name, an operation, or a backend surface.
            </Text>
            <TouchableOpacity
              accessibilityRole="button"
              accessibilityLabel="Clear search and show all capabilities"
              onPress={clearSearch}
              style={styles.emptyButton}
              activeOpacity={0.78}
            >
              <Text style={styles.emptyButtonText}>Show all capabilities</Text>
            </TouchableOpacity>
          </View>
        ) : null}

        <TouchableOpacity
          accessibilityRole="button"
          accessibilityLabel="Open full legacy hub"
          accessibilityHint="Opens accumulated tools that have not yet been folded into the four product pillars"
          style={styles.legacyButton}
          onPress={() => router.push('/hub' as never)}
          activeOpacity={0.78}
        >
          <Text style={styles.legacyTitle}>Open full legacy hub</Text>
          <Text style={styles.legacySubtitle}>All accumulated tools remain available while they are progressively folded behind the product pillars.</Text>
        </TouchableOpacity>
      </ScrollView>
    </SafeAreaView>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <View style={styles.metric}>
      <Text style={styles.metricValue}>{value}</Text>
      <Text style={styles.metricLabel}>{label}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: '#080A0F' },
  shortcutSection: { gap: 9 },
  shortcutGrid: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  shortcutButton: { minHeight: 44, borderWidth: 1, borderColor: '#323B56', borderRadius: 12, backgroundColor: '#141C2A', paddingHorizontal: 12, paddingVertical: 12, justifyContent: 'center' },
  shortcutText: { color: '#D8DEFF', fontSize: 12, fontWeight: '800' },
  page: { paddingHorizontal: 18, paddingTop: 22, paddingBottom: 48, gap: 22 },
  pageWide: { width: '100%', maxWidth: 1180, alignSelf: 'center', paddingHorizontal: 28 },
  hero: { borderWidth: 1, borderColor: '#232838', borderRadius: 24, padding: 22, backgroundColor: '#0D111A' },
  eyebrow: { color: '#8B9AFF', fontSize: 11, fontWeight: '800', letterSpacing: 2.2, marginBottom: 8 },
  title: { color: '#F8FAFC', fontSize: 30, lineHeight: 35, fontWeight: '800' },
  subtitle: { color: '#AAB3C5', fontSize: 14, lineHeight: 21, marginTop: 10 },
  metricsRow: { flexDirection: 'row', gap: 8, marginTop: 20 },
  metric: { flex: 1, borderRadius: 14, backgroundColor: '#121827', paddingHorizontal: 12, paddingVertical: 12 },
  metricValue: { color: '#F8FAFC', fontSize: 16, fontWeight: '800' },
  metricLabel: { color: '#748096', fontSize: 10, marginTop: 3, textTransform: 'uppercase', letterSpacing: 0.7 },
  journeysBanner: { borderRadius: 18, backgroundColor: '#24204B', borderColor: '#655CC5', borderWidth: 1, padding: 17, minHeight: 80, justifyContent: 'center' },
  atlasBanner: { borderRadius: 18, backgroundColor: '#142033', borderColor: '#3C5C86', borderWidth: 1, padding: 17, minHeight: 80, justifyContent: 'center' },
  surfaceHits: { marginTop: 12, gap: 8 },
  surfaceHit: { minHeight: 44, borderRadius: 12, backgroundColor: '#0A0F18', borderWidth: 1, borderColor: '#202737', paddingHorizontal: 12, paddingVertical: 10, justifyContent: 'center' },
  surfaceHitTitle: { color: '#F8FAFC', fontSize: 13, fontWeight: '800' },
  surfaceHitHref: { color: '#69758A', fontSize: 11, marginTop: 2, fontFamily: 'monospace' },
  surfaceMore: { minHeight: 44, justifyContent: 'center', paddingHorizontal: 4 },
  surfaceMoreText: { color: '#A9B2FF', fontSize: 12, fontWeight: '800' },
  journeysCopy: { gap: 6 },
  journeysTitle: { color: '#F8FAFC', fontSize: 17, fontWeight: '800' },
  journeysText: { color: '#CBD0EE', fontSize: 12, lineHeight: 19 },
  healthPanel: { borderRadius: 18, borderWidth: 1, borderColor: '#202737', backgroundColor: '#0F141F', padding: 16, gap: 12 },
  healthHeader: { flexDirection: 'row', alignItems: 'flex-start', gap: 12 },
  healthCopy: { flex: 1 },
  healthTitle: { color: '#F1F5F9', fontSize: 16, fontWeight: '800' },
  healthSubtitle: { color: '#8490A5', fontSize: 11, lineHeight: 17, marginTop: 3 },
  healthRefresh: { minHeight: 38, justifyContent: 'center', borderRadius: 10, backgroundColor: '#20284A', paddingHorizontal: 12 },
  healthRefreshDisabled: { opacity: 0.55 },
  healthRefreshText: { color: '#DDE2FF', fontSize: 11, fontWeight: '800' },
  healthServices: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  healthService: { flex: 1, minWidth: 180, borderRadius: 12, backgroundColor: '#0A0F18', borderWidth: 1, borderColor: '#202737', padding: 12 },
  healthServiceTop: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
  healthServiceName: { color: '#DDE3EE', fontSize: 12, fontWeight: '800' },
  healthState: { fontSize: 9, fontWeight: '900', letterSpacing: 0.7 },
  healthGood: { color: '#7FD9A1' },
  healthBad: { color: '#F08A9A' },
  healthMuted: { color: '#8A96AA' },
  healthDetail: { color: '#69758A', fontSize: 10, lineHeight: 15, marginTop: 6, fontFamily: 'monospace' },
  searchPanel: { borderRadius: 18, borderWidth: 1, borderColor: '#202737', backgroundColor: '#0F141F', padding: 16 },
  searchHeader: { flexDirection: 'row', alignItems: 'flex-start', gap: 12 },
  searchCopy: { flex: 1 },
  searchTitle: { color: '#F1F5F9', fontSize: 16, fontWeight: '800' },
  searchSubtitle: { color: '#8490A5', fontSize: 11, lineHeight: 17, marginTop: 3 },
  clearButton: { minHeight: 36, justifyContent: 'center', paddingHorizontal: 8 },
  clearButtonText: { color: '#A9B2FF', fontSize: 12, fontWeight: '800' },
  searchInput: {
    minHeight: 48,
    marginTop: 14,
    borderRadius: 14,
    borderWidth: 1,
    borderColor: '#30384C',
    backgroundColor: '#0A0F18',
    color: '#F8FAFC',
    paddingHorizontal: 14,
    paddingVertical: 11,
    fontSize: 14,
  },
  resultSummary: { color: '#69758A', fontSize: 10, lineHeight: 15, marginTop: 8 },
  section: { gap: 12 },
  sectionHeader: { flexDirection: 'row', alignItems: 'flex-start', gap: 12 },
  sectionCopy: { flex: 1 },
  sectionTitle: { color: '#F1F5F9', fontSize: 21, fontWeight: '800' },
  sectionSubtitle: { color: '#8490A5', fontSize: 12, lineHeight: 18, marginTop: 3 },
  count: { minWidth: 32, textAlign: 'center', color: '#A9B2FF', backgroundColor: '#171C31', borderRadius: 10, paddingVertical: 7, overflow: 'hidden', fontWeight: '800' },
  grid: { flexDirection: 'row', flexWrap: 'wrap', gap: 10 },
  card: { backgroundColor: '#0F141F', borderWidth: 1, borderColor: '#202737', borderRadius: 18, padding: 16 },
  cardNarrow: { width: '100%' },
  cardWide: { width: '49%', flexGrow: 1 },
  cardTop: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
  cardTitle: { color: '#F8FAFC', fontSize: 16, fontWeight: '800' },
  badge: { color: '#FBBF24', fontSize: 9, fontWeight: '900', letterSpacing: 1 },
  cardDescription: { color: '#9AA6BA', fontSize: 12, lineHeight: 18, marginTop: 7 },
  surface: { color: '#69758A', fontSize: 10, marginTop: 12, fontFamily: 'monospace' },
  emptyState: { alignItems: 'center', borderRadius: 18, borderWidth: 1, borderColor: '#2D3548', backgroundColor: '#0D121D', padding: 24 },
  emptyTitle: { color: '#F1F5F9', fontSize: 18, fontWeight: '800', textAlign: 'center' },
  emptySubtitle: { color: '#8490A5', fontSize: 12, lineHeight: 18, marginTop: 6, textAlign: 'center', maxWidth: 420 },
  emptyButton: { minHeight: 44, borderRadius: 999, backgroundColor: '#20284A', justifyContent: 'center', paddingHorizontal: 18, marginTop: 16 },
  emptyButtonText: { color: '#DDE2FF', fontSize: 12, fontWeight: '800' },
  legacyButton: { borderRadius: 18, borderWidth: 1, borderColor: '#30374A', padding: 16, backgroundColor: '#111622' },
  legacyTitle: { color: '#DDE3EE', fontSize: 14, fontWeight: '800' },
  legacySubtitle: { color: '#7E899B', fontSize: 11, lineHeight: 17, marginTop: 5 },
});
