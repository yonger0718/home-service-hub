/// <reference types="node" />
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { describe, expect, it } from 'vitest';

import { PANES_QUERY, PHONE_QUERY } from '../services/layout-mode.service';

/**
 * Token conformance (polish-frontend-foundations, design D2 – D6).
 *
 * Type sizes and radii come from the `--fs-*` / `--radius-*` tokens, the phone / wide boundary from one definition,
 * overlay layers from the `--z-*` tokens. What does not conform is listed, and the lists only shrink: a new
 * off-token value fails, and so does a listed one that is gone (lower its count or drop the entry).
 *
 * `token-conformance.allowlist.json` holds the type-size and radius list: per file, per value, how many declarations.
 * A value that equals a token, or that belongs to a cluster snapped to one, is listed as `{ count, reason }`: the
 * reason says why the token's purpose does not apply there (an icon glyph, a numeric display, a circle). Any other
 * value (a one-off size outside the ramp) is listed as a plain count.
 * The width and layer lists are short and sit below, each entry with its reason.
 */

const ROOT = process.cwd();
const SRC = join(ROOT, 'src');
const read = (path: string): string => readFileSync(join(ROOT, path), 'utf8');

type Kind = 'font-size' | 'border-radius';
const KINDS: readonly Kind[] = ['font-size', 'border-radius'];
/** file → value → number of declarations. */
type Census = Record<string, Record<string, number>>;

/** A listed value: how many declarations, and for a value that equals or sits beside a token, why it stays. */
type Entry = number | { count: number; reason: string };
type Allowlist = Record<string, Record<string, Entry>>;

const ALLOWLIST = JSON.parse(read('src/app/theme/token-conformance.allowlist.json')) as Record<Kind, Allowlist>;

const countOf = (entry: Entry): number => (typeof entry === 'number' ? entry : entry.count);

/** The list as file → value → count, for comparing with what the sources hold. */
const censusOf = (list: Allowlist): Census =>
  Object.fromEntries(
    Object.entries(list).map(([file, values]) => [file, Object.fromEntries(Object.entries(values).map(([value, entry]) => [value, countOf(entry)]))]),
  );

/**
 * Literals that equal a token at the browser's default 16 px root size (design D2, and D3 / D4 for the tokens PR C
 * added). A declaration with one of these values uses the token where the token's purpose is its purpose; where
 * the number is only a coincidence it stays a literal, listed with a reason (owner's ruling, 2026-12-25).
 */
const EXACT: Record<Kind, Record<string, string>> = {
  'font-size': {
    '1.75rem': '--fs-display',
    '28px': '--fs-display',
    '2rem': '--fs-value',
    '32px': '--fs-value',
    '1.25rem': '--fs-h2',
    '20px': '--fs-h2',
    '1.15rem': '--fs-h3',
    '1rem': '--fs-card-title',
    '16px': '--fs-card-title',
    '0.95rem': '--fs-body',
    '0.875rem': '--fs-md',
    '14px': '--fs-md',
    '0.85rem': '--fs-sm',
    '0.8125rem': '--fs-xs',
    '13px': '--fs-xs',
    '0.75rem': '--fs-label',
    '12px': '--fs-label',
    '0.72rem': '--fs-micro',
  },
  'border-radius': {
    '8px': '--radius-sm',
    '0.5rem': '--radius-sm',
    '10px': '--radius-ctl',
    '12px': '--radius-md',
    '0.75rem': '--radius-md',
    '16px': '--radius-lg',
    '20px': '--radius-xl',
    '24px': '--radius-sheet',
    '999px': '--radius-pill',
  },
};

/**
 * Literals beside a token that PR C snapped to it (design D3 / D4): the 12.5–13 px and 14–14.4 px type clusters,
 * the old 0.7rem micro size, and the radii one or two px off a token. They moved by up to MAX_SNAP_PX. One that is
 * still listed is not text or not a control (an icon glyph, a circle) and says so.
 */
const SNAPPED: Record<Kind, Record<string, string>> = {
  'font-size': {
    '0.78rem': '--fs-xs',
    '0.8rem': '--fs-xs',
    '0.82rem': '--fs-xs',
    '0.88rem': '--fs-md',
    '0.9rem': '--fs-md',
    '0.7rem': '--fs-micro',
  },
  'border-radius': {
    '9px': '--radius-ctl',
    '11px': '--radius-ctl',
    '14px': '--radius-lg',
    '18px': '--radius-lg',
  },
};
/** The furthest a snapped literal sits from its token, in px at a 16 px root: 0.78rem → 13 px, 14 / 18 px → 16 px. */
const MAX_SNAP_PX: Record<Kind, number> = { 'font-size': 0.52, 'border-radius': 2 };

/** A reason shorter than this says nothing ("icon", "n/a"). */
const MIN_REASON = 12;

/**
 * Listed values that need a reason and have none. A value needs one when any of its lengths equals a token or was
 * snapped to one: such a declaration normally uses the token.
 */
function unreasoned(kind: Kind, list: Allowlist): string[] {
  const out: string[] = [];
  for (const [file, values] of Object.entries(list)) {
    for (const [value, entry] of Object.entries(values)) {
      const token = value
        .split(/[\s/]+/)
        .map((word) => EXACT[kind][word] ?? SNAPPED[kind][word])
        .find(Boolean);
      const reason = typeof entry === 'number' ? '' : (entry.reason ?? '').trim();
      if (token && reason.length < MIN_REASON) out.push(`${file}: ${kind} ${value} is listed without a reason; use ${token} or say why not`);
      // A reason is written on purpose; an empty one on any entry is a slip.
      else if (typeof entry !== 'number' && reason.length < MIN_REASON) out.push(`${file}: ${kind} ${value} has an empty reason`);
    }
  }
  return out.sort();
}

interface Listed {
  file: string;
  /** The media feature (`max-width: 768px`) or the `z-index` value. */
  value: string;
  count: number;
  reason: string;
}

/** The boundaries every stylesheet may write: phone / wide and sheet / panes, as `layout-mode.service.ts` has them. */
const SHARED_WIDTHS = ['max-width: 759.98px', 'min-width: 760px', 'max-width: 1023.98px', 'min-width: 1024px'];

/**
 * Width media queries at any other value. The Bootstrap-era ones were reviewed for design D5 and kept: none can
 * become the phone boundary without changing what a 760–768 px wide screen shows. The content-driven ones stay.
 */
const WIDTH_ALLOWLIST: readonly Listed[] = [
  { file: 'src/styles.scss', value: 'max-width: 768px', count: 1, reason: 'PrimeNG dialogs dock to the bottom edge up to 768 px (Bootstrap md); at the phone boundary a 760–768 px screen would get the centred dialog' },
  { file: 'src/styles.scss', value: 'max-width: 767.98px', count: 1, reason: 'Bootstrap md boundary of the legacy .ui-kpi-grid rule' },
  { file: 'src/styles.scss', value: 'max-width: 960px', count: 1, reason: "PrimeNG's stacked-table boundary, not the phone boundary" },
  { file: 'src/styles.scss', value: 'max-width: 576px', count: 1, reason: 'Bootstrap sm boundary of the legacy .hub-modern-list rule, narrower than a phone' },
  { file: 'src/app/app.scss', value: 'max-width: 576px', count: 1, reason: 'Bootstrap sm boundary of the legacy .sub-text rule, narrower than a phone' },
  { file: 'src/app/app.scss', value: 'max-width: 991.98px', count: 1, reason: 'Bootstrap lg boundary of the legacy top-header shell' },
  { file: 'src/app/components/portfolio/accounts/account-detail.scss', value: 'max-width: 767.98px', count: 1, reason: 'the account header stacks up to 767.98 px (Bootstrap md); at the phone boundary a 760–767 px screen would get the row layout' },
  { file: 'src/app/components/accounting/accounting-settings/accounting-settings.scss', value: 'max-width: 479.98px', count: 1, reason: 'content-driven: the label is dropped where it no longer fits' },
  { file: 'src/app/components/accounting/statements/statement-detail/statement-detail.scss', value: 'max-width: 390px', count: 1, reason: 'content-driven: the comparison goes to one column' },
  { file: 'src/app/components/portfolio/networth-chart/networth-chart.scss', value: 'max-width: 640px', count: 1, reason: 'content-driven: the chart header stacks' },
  { file: 'src/app/components/ui/timeline/timeline.scss', value: 'max-width: 480px', count: 1, reason: 'content-driven: a row with an action wraps' },
];

/** `z-index` up to this is stacking inside one component and stays a literal (design D6). */
const LOCAL_Z_MAX = 99;
const Z_TOKENS = { '--z-sheet': 1100, '--z-picker': 1200, '--z-toast': 10000 } as const;

/**
 * Layer values without a token. A read for design D6 found a ladder, not one layer: the navigation at 1000, what
 * covers it at 1001 and 1002, a legacy header under it at 990. They keep their literals until that ladder has names.
 */
const Z_ALLOWLIST: readonly Listed[] = [
  { file: 'src/app/app.scss', value: '990', count: 1, reason: 'legacy top header, under the navigation' },
  { file: 'src/app/app.scss', value: '1000', count: 1, reason: 'legacy bottom navigation shell (navigation layer)' },
  { file: 'src/app/components/mobile-nav/mobile-nav.scss', value: '1000', count: 1, reason: 'tab bar (navigation layer)' },
  { file: 'src/app/components/sidebar/sidebar.scss', value: '1000', count: 1, reason: 'sidebar (navigation layer)' },
  { file: 'src/app/components/accounting/accounting-layout/accounting-layout.scss', value: '1001', count: 1, reason: 'backdrop of the right-hand sheet, one above the navigation' },
  { file: 'src/app/components/accounting/accounting-layout/accounting-layout.scss', value: '1002', count: 1, reason: 'the right-hand sheet, above its backdrop' },
  { file: 'src/app/components/accounting/entry-form/entry-form.scss', value: '1001', count: 1, reason: 'phone entry form, a full-screen layer over the tab bar' },
];

/* ---- Reading the sources -------------------------------------------------------------------------------------- */

function walk(dir: string, keep: (name: string) => boolean): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = join(dir, e.name);
    if (e.isDirectory()) return walk(p, keep);
    return keep(e.name) ? [p] : [];
  });
}

/** Stylesheets, plus templates and components (inline `styles` and `style` attributes); paths relative to the project. */
const styleSources = (): string[] =>
  walk(SRC, (n) => /\.(scss|css|html)$/.test(n) || (n.endsWith('.ts') && !n.endsWith('.spec.ts'))).map((p) => relative(ROOT, p));

const blank = (text: string): string => text.replace(/[^\n]/g, ' ');

/** `text` with its comments blanked out; line breaks stay, so an offset still gives the line. */
function withoutComments(text: string, file: string): string {
  const out = text.replace(/\/\*[\s\S]*?\*\//g, blank);
  if (file.endsWith('.html')) return out.replace(/<!--[\s\S]*?-->/g, blank);
  if (file.endsWith('.css')) return out;
  // Sass and TypeScript line comments. `//` straight after another character (`https://`) is not one.
  return out.replace(/(^|[\s;{}])\/\/[^\n]*/gm, (all: string, lead: string) => lead + blank(all.slice(lead.length)));
}

const lineAt = (text: string, index: number): number => text.slice(0, index).split('\n').length;

interface Found {
  file: string;
  line: number;
  value: string;
}

const DECLARATION: Record<Kind | 'z-index', RegExp> = {
  'font-size': /(?<![\w-])font-size\s*:\s*([^;{}'"`]+)/g,
  'border-radius': /(?<![\w-])border(?:-(?:top|bottom|start|end)-(?:left|right|start|end))?-radius\s*:\s*([^;{}'"`]+)/g,
  'z-index': /(?<![\w-])z-index\s*:\s*([^;{}'"`]+)/g,
};

/** Every declaration of `property` in `source`: its value on one line, without `!important`. */
function declarations(property: Kind | 'z-index', file: string, source: string): Found[] {
  const text = withoutComments(source, file);
  return [...text.matchAll(DECLARATION[property])].map((m) => ({
    file,
    line: lineAt(text, m.index),
    value: m[1]
      .replace(/\s+/g, ' ')
      .replace(/\s*!important\s*$/, '')
      .trim(),
  }));
}

/** The custom properties of the top-level `:root` rule of `styles.scss` (the light theme and every shared token). */
function rootTokens(styles: string): Map<string, string> {
  const open = '\n:root {\n';
  const start = styles.indexOf(open);
  if (start === -1) throw new Error('no top-level ":root" rule in styles.scss');
  const block = withoutComments(styles.slice(start + open.length, styles.indexOf('\n}', start)), 'styles.scss');
  return new Map([...block.matchAll(/(?<![\w-])(--[a-z0-9-]+)\s*:\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]));
}

const TOKENS = rootTokens(read('src/styles.scss'));

/** `var(--name)` with nothing else (no fallback) → the name. */
const tokenOf = (word: string): string | null => /^var\((--[a-z0-9-]+)\)$/.exec(word)?.[1] ?? null;

/** Does the value take every length from a token of its kind? `inherit` and a radius of `0` name no size. */
function onToken(kind: Kind, value: string): boolean {
  const prefix = kind === 'font-size' ? '--fs-' : '--radius-';
  const ok = (word: string): boolean => {
    const token = tokenOf(word);
    if (token) return token.startsWith(prefix) && TOKENS.has(token);
    return word === 'inherit' || (kind === 'border-radius' && word === '0');
  };
  const words = value.split(/[\s/]+/).filter(Boolean);
  if (words.length === 0 || (kind === 'font-size' && words.length !== 1)) return false;
  return words.every(ok);
}

const offToken = (kind: Kind, file: string, source: string): Found[] =>
  declarations(kind, file, source).filter((d) => !onToken(kind, d.value));

/** The width features of every `@media` query in `source`, as `max-width: 768px`. */
function widthQueries(file: string, source: string): Found[] {
  const text = withoutComments(source, file);
  const out: Found[] = [];
  for (const media of text.matchAll(/@media\b([^{;]*)/g)) {
    for (const feature of media[1].matchAll(/\(([^()]*\bwidth\b[^()]*)\)/g)) {
      out.push({ file, line: lineAt(text, media.index), value: feature[1].replace(/\s+/g, ' ').replace(/\s*:\s*/, ': ').trim() });
    }
  }
  return out;
}

/** `z-index` declarations that are neither local stacking nor a `--z-*` token. */
function offTokenLayers(file: string, source: string): Found[] {
  return declarations('z-index', file, source).filter(({ value }) => {
    if (/^(auto|inherit|initial|unset)$/.test(value)) return false;
    if (/^-?\d+$/.test(value)) return Math.abs(Number(value)) > LOCAL_Z_MAX;
    const token = tokenOf(value);
    return !(token !== null && token in Z_TOKENS);
  });
}

/* ---- Comparing with a list ------------------------------------------------------------------------------------ */

/**
 * What differs between the declarations found and the list (file → value → count). Empty when they agree: more than
 * listed is a new off-token value, fewer is a list that must shrink.
 */
function differences(
  found: readonly Found[],
  listed: Census,
  what: string,
  exists: (file: string) => boolean = (file) => existsSync(join(ROOT, file)),
): string[] {
  const out: string[] = [];
  const seen = new Map<string, Found[]>();
  for (const f of found) {
    const key = `${f.file}\n${f.value}`;
    seen.set(key, [...(seen.get(key) ?? []), f]);
  }
  for (const [key, hits] of seen) {
    const [file, value] = key.split('\n');
    const allowed = listed[file]?.[value] ?? 0;
    if (hits.length > allowed) {
      const where = hits.map((h) => `${h.file}:${h.line}`).join(', ');
      out.push(`${where}: ${what} ${value} is not on the list (${hits.length} in the file, ${allowed} listed)`);
    }
  }
  for (const [file, values] of Object.entries(listed)) {
    if (!exists(file)) {
      out.push(`${file}: listed for ${what} but the file is gone; drop it from the list`);
      continue;
    }
    for (const [value, allowed] of Object.entries(values)) {
      const now = seen.get(`${file}\n${value}`)?.length ?? 0;
      if (now < allowed) out.push(`${file}: the list has ${allowed} × ${what} ${value}, the file has ${now}; shrink the list`);
    }
  }
  return out.sort();
}

const asCensus = (list: readonly Listed[]): Census => {
  const out: Census = {};
  for (const { file, value, count } of list) (out[file] ??= {})[value] = count;
  return out;
};

/** A length in px at the default 16 px root. */
function px(length: string): number {
  const m = /^([\d.]+)(px|rem)$/.exec(length);
  if (!m) throw new Error(`not a px / rem length: ${length}`);
  return Number(m[1]) * (m[2] === 'rem' ? 16 : 1);
}

describe('token conformance (polish-frontend-foundations)', () => {
  // The scans walk every stylesheet, template and component; under a full parallel run that can pass vitest's 5 s.
  const SCAN = { timeout: 30_000 };
  const sources = styleSources().map((file) => ({ file, text: read(file) }));

  describe('type size and radius', () => {
    it('tells a token from a literal', () => {
      const values = (kind: Kind, css: string) => offToken(kind, 'sample.scss', css).map((d) => d.value);
      expect(values('font-size', 'a { font-size: var(--fs-label); } b { font-size: inherit; } c { font-size: var(--fs-sm) !important; }')).toEqual([]);
      expect(values('font-size', 'a { font-size: 0.8rem; }')).toEqual(['0.8rem']);
      expect(values('font-size', 'a { font-size: 13px !important }')).toEqual(['13px']);
      // A fallback can disagree with its token; a token of another kind or an unknown one is not a type size.
      expect(values('font-size', 'a { font-size: var(--fs-micro, 0.72rem); }')).toEqual(['var(--fs-micro, 0.72rem)']);
      expect(values('font-size', 'a { font-size: var(--radius-sm); } b { font-size: var(--fs-nope); }')).toEqual(['var(--radius-sm)', 'var(--fs-nope)']);
      expect(values('font-size', 'a { font-size: clamp(16px, 9cqi, var(--fs-value)); }')).toEqual(['clamp(16px, 9cqi, var(--fs-value))']);
      expect(values('font-size', '/* font-size: 13px; */ a { color: red; } // font-size: 13px;\nb { font-size: var(--fs-sm); }')).toEqual([]);

      expect(values('border-radius', 'a { border-radius: var(--radius-md); } b { border-radius: 0; } c { border-radius: inherit; }')).toEqual([]);
      expect(values('border-radius', 'a { border-radius: var(--radius-sheet) var(--radius-sheet) 0 0; }')).toEqual([]);
      expect(values('border-radius', 'a { border-radius: 10px; } b { border-radius: 50%; }')).toEqual(['10px', '50%']);
      expect(values('border-radius', 'a { border-radius: var(--radius-md) 10px; }')).toEqual(['var(--radius-md) 10px']);
      expect(values('border-radius', 'a { border-top-left-radius: 6px; }')).toEqual(['6px']);
      expect(values('border-radius', 'a { border-radius: var(--radius-md, 0.75rem); }')).toEqual(['var(--radius-md, 0.75rem)']);
      // In a component's inline styles the string ends the value.
      expect(offToken('font-size', 'sample.ts', "styles: ['a { font-size: 13px }']").map((d) => d.value)).toEqual(['13px']);
    });

    it('names the file and line of a new literal, and a list that has to shrink', () => {
      const found = offToken('font-size', 'src/sample.scss', 'a { font-size: 0.8rem; }\nb { font-size: 0.8rem; }');
      const there = () => true;
      expect(differences(found, { 'src/sample.scss': { '0.8rem': 2 } }, 'font-size', there)).toEqual([]);
      expect(differences(found, { 'src/sample.scss': { '0.8rem': 1 } }, 'font-size', there)).toEqual([
        'src/sample.scss:1, src/sample.scss:2: font-size 0.8rem is not on the list (2 in the file, 1 listed)',
      ]);
      expect(differences(found, {}, 'font-size', there).length).toBe(1);
      expect(differences(found.slice(0, 1), { 'src/sample.scss': { '0.8rem': 2 } }, 'font-size', there)).toEqual([
        'src/sample.scss: the list has 2 × font-size 0.8rem, the file has 1; shrink the list',
      ]);
      expect(differences([], { 'src/sample.scss': { '0.8rem': 1 } }, 'font-size', there).length).toBe(1);
      expect(differences([], { 'src/no-such-file.scss': { '0.8rem': 1 } }, 'font-size')).toEqual([
        'src/no-such-file.scss: listed for font-size but the file is gone; drop it from the list',
      ]);
    });

    for (const kind of KINDS) {
      it(`every ${kind} is a token, or is on the list exactly as often as the list says`, SCAN, () => {
        const found = sources.flatMap(({ file, text }) => offToken(kind, file, text));
        expect(differences(found, censusOf(ALLOWLIST[kind]), kind)).toEqual([]);
      });
    }

    it('the exact literals equal their tokens at a 16 px root, and every type and radius token has one', () => {
      for (const kind of KINDS) {
        for (const [literal, token] of Object.entries(EXACT[kind])) {
          expect(TOKENS.has(token), token).toBe(true);
          expect(px(literal), `${literal} → ${token}`).toBe(px(TOKENS.get(token)!));
        }
        // A token added to styles.scss without its literal here would let an equal literal be listed with no reason.
        const prefix = kind === 'font-size' ? '--fs-' : '--radius-';
        const named = new Set(Object.values(EXACT[kind]));
        expect([...TOKENS.keys()].filter((token) => token.startsWith(prefix) && !named.has(token))).toEqual([]);
      }
    });

    it('the snapped literals sit beside their tokens, none on one', () => {
      for (const kind of KINDS) {
        for (const [literal, token] of Object.entries(SNAPPED[kind])) {
          expect(TOKENS.has(token), token).toBe(true);
          expect(literal in EXACT[kind], literal).toBe(false);
          const shift = Math.abs(px(literal) - px(TOKENS.get(token)!));
          expect(shift, `${literal} → ${token}`).toBeGreaterThan(0);
          expect(shift, `${literal} → ${token}`).toBeLessThanOrEqual(MAX_SNAP_PX[kind] + 1e-9);
        }
      }
    });

    it('--fs-micro is one value, 0.72rem, on every page', () => {
      expect(TOKENS.get('--fs-micro')).toBe('0.72rem');
    });

    it('tells a listed value that needs a reason from one that does not', () => {
      const file = 'src/sample.scss';
      const why = 'icon glyph size, not text';
      // One-off sizes outside the ramp are plain counts.
      expect(unreasoned('font-size', { [file]: { '1.4rem': 2, '11px': 1 } })).toEqual([]);
      expect(unreasoned('border-radius', { [file]: { '50%': 3, '6px': 1, '7px': 1 } })).toEqual([]);
      // Equal to a token: a reason, or the token.
      expect(unreasoned('font-size', { [file]: { '1rem': 1 } })).toEqual([`${file}: font-size 1rem is listed without a reason; use --fs-card-title or say why not`]);
      expect(unreasoned('font-size', { [file]: { '1rem': { count: 1, reason: why } } })).toEqual([]);
      expect(unreasoned('font-size', { [file]: { '13px': 1, '14px': 1, '0.72rem': 1 } }).length).toBe(3);
      expect(unreasoned('border-radius', { [file]: { '10px': 1 } })).toEqual([`${file}: border-radius 10px is listed without a reason; use --radius-ctl or say why not`]);
      // Any length of a shorthand counts.
      expect(unreasoned('border-radius', { [file]: { '24px 24px 0 0': 2 } }).length).toBe(1);
      expect(unreasoned('border-radius', { [file]: { '24px 24px 0 0': { count: 2, reason: why } } })).toEqual([]);
      // Snapped to a token: the same.
      expect(unreasoned('font-size', { [file]: { '0.8rem': 1, '0.9rem': 1, '0.7rem': 1 } }).length).toBe(3);
      expect(unreasoned('border-radius', { [file]: { '9px': 1, '14px': 1 } }).length).toBe(2);
      expect(unreasoned('font-size', { [file]: { '0.9rem': { count: 1, reason: why } } })).toEqual([]);
      // A reason that says nothing is none.
      expect(unreasoned('font-size', { [file]: { '1rem': { count: 1, reason: '' } } }).length).toBe(1);
      expect(unreasoned('font-size', { [file]: { '1rem': { count: 1, reason: '  icon  ' } } }).length).toBe(1);
      expect(unreasoned('font-size', { [file]: { '1.4rem': { count: 1, reason: '' } } })).toEqual([`${file}: font-size 1.4rem has an empty reason`]);
    });

    it('every listed value that equals a token, or was snapped to one, says why it stays a literal', () => {
      for (const kind of KINDS) expect(unreasoned(kind, ALLOWLIST[kind])).toEqual([]);
    });

    it('a listed entry counts at least one declaration', () => {
      for (const kind of KINDS) {
        for (const [file, values] of Object.entries(ALLOWLIST[kind])) {
          for (const [value, entry] of Object.entries(values)) expect(countOf(entry), `${file}: ${value}`).toBeGreaterThan(0);
        }
      }
    });

    it('the type, radius and layer tokens are set in styles.scss, once each, and nowhere else', SCAN, () => {
      const set = sources.flatMap(({ file, text }) =>
        [...withoutComments(text, file).matchAll(/(?<![\w-])(--(?:fs|radius|z)-[a-z0-9-]+)\s*:/g)].map((m) => `${file}: ${m[1]}`),
      );
      const inStyles = set.filter((s) => s.startsWith('src/styles.scss: '));
      expect(inStyles.length).toBeGreaterThan(0);
      expect(new Set(inStyles).size).toBe(inStyles.length);
      for (const s of inStyles) expect(TOKENS.has(s.slice('src/styles.scss: '.length)), s).toBe(true);
      // A subtree that sets a token again changes what `var()` gives there, so a token would not be one value.
      expect(set.filter((s) => !s.startsWith('src/styles.scss: '))).toEqual([]);
    });
  });

  describe('one phone boundary', () => {
    const partial = read('src/app/theme/_breakpoints.scss');
    const sass = (name: string): string => new RegExp(`^\\$${name}:\\s*([^;]+);`, 'm').exec(partial)?.[1].trim() ?? '';

    it('_breakpoints.scss has the boundaries of layout-mode.service.ts', () => {
      expect(`(max-width: ${sass('phone-max')})`).toBe(PHONE_QUERY);
      expect(`(min-width: ${sass('panes')})`).toBe(PANES_QUERY);
      // Wide starts where phone ends: the next 1/100 px.
      expect(px(sass('wide-min'))).toBeCloseTo(px(sass('phone-max')) + 0.02, 5);
      const flat = partial.replace(/\s+/g, ' ');
      expect(flat).toContain('@mixin phone { @media (max-width: $phone-max) { @content; } }');
      expect(flat).toContain('@mixin wide { @media (min-width: $wide-min) { @content; } }');
    });

    it('the shared widths are those boundaries', () => {
      expect(SHARED_WIDTHS).toEqual([
        `max-width: ${sass('phone-max')}`,
        `min-width: ${sass('wide-min')}`,
        `max-width: ${px(sass('panes')) - 0.02}px`,
        `min-width: ${sass('panes')}`,
      ]);
    });

    it('reads the width features of a media query', () => {
      const values = (css: string) => widthQueries('sample.scss', css).map((q) => q.value);
      expect(values('@media (max-width: 760px) { a { color: red; } }')).toEqual(['max-width: 760px']);
      expect(values('@media (min-width: 760px) and (max-width:1023.98px) { a { color: red; } }')).toEqual(['min-width: 760px', 'max-width: 1023.98px']);
      expect(values('@media (min-width: 760px) and (max-height: 820px) { a { color: red; } }')).toEqual(['min-width: 760px']);
      expect(values('@media (width < 760px) { a { color: red; } }')).toEqual(['width < 760px']);
      expect(values('@media (prefers-reduced-motion: reduce) { a { color: red; } } @container card (min-width: 600px) { a { color: red; } }')).toEqual([]);
      expect(values('a { @include bp.phone { color: red; } }')).toEqual([]);
    });

    it('no max-width query writes the phone boundary as 760px or 759px', SCAN, () => {
      const wrong = sources
        .flatMap(({ file, text }) => widthQueries(file, text))
        .filter((q) => /^max-width: 7(59|60)px$/.test(q.value))
        .map((q) => `${q.file}:${q.line}`);
      expect(wrong).toEqual([]);
    });

    it('every width query is a shared boundary, or is on the list exactly as often as the list says', SCAN, () => {
      const found = sources
        .filter(({ file }) => file !== 'src/app/theme/_breakpoints.scss')
        .flatMap(({ file, text }) => widthQueries(file, text))
        .filter((q) => !SHARED_WIDTHS.includes(q.value));
      expect(differences(found, asCensus(WIDTH_ALLOWLIST), '@media')).toEqual([]);
      for (const entry of WIDTH_ALLOWLIST) expect(entry.reason.length, entry.file).toBeGreaterThan(0);
    });
  });

  describe('layer scale', () => {
    it('the layer tokens keep the values the overlays had, sheet < picker < toast', () => {
      for (const [token, value] of Object.entries(Z_TOKENS)) expect(TOKENS.get(token), token).toBe(String(value));
      expect(Z_TOKENS['--z-sheet']).toBeLessThan(Z_TOKENS['--z-picker']);
      expect(Z_TOKENS['--z-picker']).toBeLessThan(Z_TOKENS['--z-toast']);
    });

    it('tells an overlay layer from local stacking', () => {
      const values = (css: string) => offTokenLayers('sample.scss', css).map((d) => d.value);
      expect(values('a { z-index: 1; } b { z-index: 30; } c { z-index: -1; } d { z-index: auto; }')).toEqual([]);
      expect(values('a { z-index: var(--z-sheet); } b { z-index: var(--z-toast) !important; }')).toEqual([]);
      expect(values('a { z-index: 1100; } b { z-index: 100; }')).toEqual(['1100', '100']);
      expect(values('a { z-index: var(--z-nope); } b { z-index: calc(var(--z-sheet) + 1); }')).toEqual(['var(--z-nope)', 'calc(var(--z-sheet) + 1)']);
    });

    it('every overlay z-index is a layer token, or is on the list exactly as often as the list says', SCAN, () => {
      const found = sources.flatMap(({ file, text }) => offTokenLayers(file, text));
      expect(differences(found, asCensus(Z_ALLOWLIST), 'z-index')).toEqual([]);
      for (const entry of Z_ALLOWLIST) expect(entry.reason.length, entry.file).toBeGreaterThan(0);
    });

    it('each layer token is used by an overlay', SCAN, () => {
      const used = new Set(sources.flatMap(({ file, text }) => declarations('z-index', file, text)).map((d) => tokenOf(d.value)));
      for (const token of Object.keys(Z_TOKENS)) expect(used.has(token), token).toBe(true);
    });
  });
});
