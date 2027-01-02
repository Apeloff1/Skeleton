/** A player's observations remain plain project notes with no execution authority. */
export type PlaytestTrack = {
  key: string;
  title: string;
  checks: { criterion: string; guidance: string[] }[];
};

export type PlaytestCatalog = {
  schema_version: 'skeleton.jeeves.manual_playtest.v1';
  observer_notes: string[];
  evidence_to_capture: string[];
  tracks: PlaytestTrack[];
};

export const outcomes = ['Works', 'Fix', 'Untested'] as const;
type Finding = { outcome: typeof outcomes[number]; observation: string };
export type Playtest = { track: PlaytestTrack; build: string; findings: Finding[] };

function singleLine(value: unknown, max: number): value is string {
  return typeof value === 'string' && !!value && value === value.trim() && value.length <= max
    && !/[\r\n\u2028\u2029]/.test(value);
}

function lines(value: unknown) {
  return Array.isArray(value) && value.length > 0 && value.length <= 10
    && value.every(line => singleLine(line, 180));
}

export function validPlaytestCatalog(c: PlaytestCatalog): boolean {
  return c?.schema_version === 'skeleton.jeeves.manual_playtest.v1'
    && lines(c.observer_notes) && lines(c.evidence_to_capture)
    && Array.isArray(c.tracks) && c.tracks.length > 0 && c.tracks.length <= 20
    && c.tracks.every(t => singleLine(t?.key, 24) && /^[a-z]+$/.test(t.key) && singleLine(t.title, 48)
      && Array.isArray(t.checks) && t.checks.length > 0 && t.checks.length <= 10
      && t.checks.every(x => singleLine(x?.criterion, 72) && lines(x.guidance))
      && new Set(t.checks.map(x => x.criterion)).size === t.checks.length)
    && new Set(c.tracks.map(t => t.key)).size === c.tracks.length
    && new Set(c.tracks.map(t => t.title)).size === c.tracks.length;
}

export function newPlaytest(track: PlaytestTrack): Playtest {
  return { track, build: '', findings: track.checks.map(() => ({ outcome: 'Untested', observation: '' })) };
}

export const playtestPrefix = 'Manual playtest · ';

export function reviewReport({ track, build, findings }: Playtest): string {
  const rows = [playtestPrefix + track.title, 'Build · ' + build.trim()];
  track.checks.forEach(({ criterion }, i) => {
    const { outcome, observation } = findings[i];
    rows.push('[' + outcome + '] ' + criterion);
    if (observation.trim()) rows.push('  • ' + observation.trim());
  });
  return rows.join('\n');
}

/** Accept only the current exact worksheet. A stale or hand-edited note stays readable. */
export function readPlaytest(catalog: PlaytestCatalog, text: string): Playtest | null {
  const rows = text.split('\n');
  const track = catalog.tracks.find(item => rows[0] === playtestPrefix + item.title);
  if (!track || !rows[1]?.startsWith('Build · ')) return null;
  const build = rows[1].slice('Build · '.length);
  if (!singleLine(build, 80)) return null;
  const findings: Finding[] = [];
  let pos = 2;
  for (const { criterion } of track.checks) {
    const outcome = outcomes.find(label => rows[pos] === '[' + label + '] ' + criterion);
    if (!outcome) return null;
    pos++;
    let observation = '';
    if (rows[pos]?.startsWith('  • ')) {
      observation = rows[pos++].slice('  • '.length);
      if (!singleLine(observation, 140)) return null;
    }
    findings.push({ outcome, observation });
  }
  return pos === rows.length ? { track, build, findings } : null;
}

export function playtestProgress(review: Playtest, previous?: Playtest) {
  let fixes = 0, working = 0, resolved = 0, regressions = 0, awaitingRetest = 0;
  review.findings.forEach(({ outcome }, index) => {
    const prior = previous?.findings[index]?.outcome;
    if (outcome === 'Fix') fixes++;
    if (outcome === 'Works') working++;
    if (prior === 'Fix' && outcome === 'Works') resolved++;
    if (prior === 'Works' && outcome === 'Fix') regressions++;
    if (prior === 'Fix' && outcome === 'Untested') awaitingRetest++;
  });
  return { working, fixes, untested: review.findings.length - fixes - working, resolved, regressions, awaitingRetest };
}
