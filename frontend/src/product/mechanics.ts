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
