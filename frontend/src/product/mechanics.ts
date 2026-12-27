/** Typed, bounded inputs for read-only Jeeves mechanic previews. */
export type MechanicControl = {
  key: string; label: string; min: number; max: number; step: number; initial: number;
};
export type MechanicFamily = {
  key: string; title: string; count: number; controls: MechanicControl[];
};
export type MechanicCatalog = {
  schema_version: 'skeleton.jeeves.mechanics.v1'; families: MechanicFamily[];
};
export type MechanicInput = {
  family: string; variant: number; controls: Record<string, number>;
};
export type MechanicPreview = {
  schema_version: 'skeleton.jeeves.mechanic_preview.v1';
  family: string; variant: number; name: string; summary: string; lines: string[]; note: string;
};
export type MechanicRun = { input: MechanicInput; preview: MechanicPreview };

function line(value: unknown, max: number): value is string {
  return typeof value === 'string' && value.length <= max && !!value.trim()
    && !/[\p{Cc}\u2028\u2029]/u.test(value);
}

function key(value: unknown): value is string {
  return typeof value === 'string' && /^[a-z][a-z0-9_]{0,29}$/.test(value) && !Object.hasOwn(Object.prototype, value);
}

function within(n: number, min: number, max: number) {
  return Number.isSafeInteger(n) && n >= min && n <= max;
}

function validFamily(family: MechanicFamily) {
  return key(family?.key) && line(family.title, 64) && within(family.count, 1, 150)
    && Array.isArray(family.controls) && family.controls.length <= 3
    && family.controls.every(c => key(c?.key) && line(c.label, 48) && c.step === 1
      && within(c.min, -100, 10000) && within(c.max, c.min, 10000) && within(c.initial, c.min, c.max))
    && new Set(family.controls.map(c => c.key)).size === family.controls.length;
}

export function validMechanics(catalog: MechanicCatalog) {
  return catalog?.schema_version === 'skeleton.jeeves.mechanics.v1'
    && Array.isArray(catalog.families) && catalog.families.length > 0 && catalog.families.length <= 256
    && catalog.families.every(validFamily)
    && new Set(catalog.families.map(f => f.key)).size === catalog.families.length;
}

export function parseSetting(value: string, min: number, max: number) {
  if (typeof value !== 'string' || !/^-?\d{1,5}$/.test(value)) return null;
  const n = Number(value);
  return within(n, min, max) ? n : null;
}

/** Construct the payload from the selected controls only. Never forward a form wholesale. */
export function mechanicInput(family: MechanicFamily, ordinal: string, values: Record<string, string>): MechanicInput | null {
  if (!validFamily(family)) return null;
  const variant = parseSetting(ordinal, 1, family.count);
  if (variant === null) return null;
  const controls: Record<string, number> = {};
  for (const control of family.controls) {
    const n = parseSetting(values[control.key], control.min, control.max);
    if (n === null) return null;
    controls[control.key] = n;
  }
  return { family: family.key, variant, controls };
}

export function validPreview(preview: MechanicPreview, input: MechanicInput) {
  return preview?.schema_version === 'skeleton.jeeves.mechanic_preview.v1'
    && preview.family === input.family && preview.variant === input.variant
    && line(preview.name, 64) && line(preview.summary, 200) && Array.isArray(preview.lines)
    && preview.lines.length > 0 && preview.lines.length <= 16 && preview.lines.every(v => line(v, 200))
    && typeof preview.note === 'string' && preview.note.length <= 1500 && line(preview.note.replaceAll('\n', ' '), 1500);
}

export function mechanicNotes(current: MechanicRun, baseline?: MechanicRun) {
  return baseline
    ? ['A · Baseline', baseline.preview.note, '', 'B · Comparison', current.preview.note].join('\n')
    : current.preview.note;
}

export const mechanicGenres = {
  platformer: 'Platformer', puzzle: 'Puzzle', top_down_shooter: 'Top-down shooter', roguelike: 'Roguelike',
} as const;
export type MechanicGenre = keyof typeof mechanicGenres;
export type MechanicGameReply = {
  schema_version: 'skeleton.jeeves.mechanic_game.v1';
  input: MechanicInput; genre: MechanicGenre; preview: MechanicPreview; effect: string;
  archive_base64: string; archive_sha256: string; bytes: number; filename: string;
};
export type MechanicGame = {
  genre: MechanicGenre; effect: string; filename: string; bytes: Uint8Array; sha256: string;
};

/** Rebuild only the displayed selection. The project, notes and comparison A stay on the device. */
export function buildSelection(family: MechanicFamily, run: MechanicRun, genre: MechanicGenre) {
  if (typeof genre !== 'string' || !Object.hasOwn(mechanicGenres, genre) || !validFamily(family)
    || !family.controls.length || family.key !== run?.input?.family
    || !validPreview(run.preview, run.input)) return null;
  const { variant, controls } = run.input;
  if (!within(variant, 1, family.count) || !controls || typeof controls !== 'object' || Array.isArray(controls)
    || Object.keys(controls).length !== family.controls.length) return null;
  const selected: Record<string, number> = {};
  for (const item of family.controls) {
    if (!Object.hasOwn(controls, item.key) || !within(controls[item.key], item.min, item.max)) return null;
    selected[item.key] = controls[item.key];
  }
  return { family: family.key, variant, controls: selected, genre };
}

/** Check the HTTP receipt and the actual bundled challenge against the same confirmed preview. */
function matchesRun(reply: MechanicRun & { genre: MechanicGenre }, run: MechanicRun, genre: MechanicGenre) {
  const { family, variant, controls } = run.input;
  const echo = reply?.input;
  return reply?.genre === genre
    && echo?.family === family && echo.variant === variant && !!echo.controls
    && typeof echo.controls === 'object' && !Array.isArray(echo.controls)
    && Object.keys(echo.controls).length === Object.keys(controls).length
    && Object.entries(controls).every(([k, v]) => echo.controls[k] === v)
    && validPreview(reply.preview, run.input)
    && reply.preview.name === run.preview.name && reply.preview.summary === run.preview.summary
    && reply.preview.note === run.preview.note && reply.preview.lines.length === run.preview.lines.length
    && reply.preview.lines.every((value, i) => value === run.preview.lines[i]);
}

export function matchesChallenge(bytes: Uint8Array, run: MechanicRun, genre: MechanicGenre): boolean {
  try {
    const record = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
    return record?.schema_version === 'skeleton.forge.field_challenge.v1' && matchesRun(record, run, genre)
      && line(record.title, 64) && line(record.prompt, 140) && line(record.hint, 150)
      && line(record.explanation, 180) && within(record.correct, 0, 2)
      && Array.isArray(record.options) && record.options.length === 3
      && record.options.every((item: unknown) => line(item, 100))
      && new Set(record.options.map((item: string) => item.trim())).size === 3;
  } catch {
    return false;
  }
}

export function matchesMechanicGame(reply: MechanicGameReply, run: MechanicRun, genre: MechanicGenre) {
  const { family, variant } = run.input;
  return reply?.schema_version === 'skeleton.jeeves.mechanic_game.v1' && matchesRun(reply, run, genre)
    && reply.filename === 'jeeves-' + family + '-' + variant + '-' + genre + '.zip'
    && line(reply.effect, 200) && within(reply.bytes, 1, 512 * 1024)
    && typeof reply.archive_sha256 === 'string' && /^[a-f0-9]{64}$/.test(reply.archive_sha256)
    && typeof reply.archive_base64 === 'string' && reply.archive_base64.length === 4 * Math.ceil(reply.bytes / 3)
    && /^[a-zA-Z0-9+/]+={0,2}$/.test(reply.archive_base64);
}
