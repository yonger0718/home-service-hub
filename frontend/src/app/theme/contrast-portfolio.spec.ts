/// <reference types="node" />
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';

import { describe, expect, it } from 'vitest';

/**
 * Portfolio objective visual rules (add-frontend-visual-rules, design D5):
 * guards for contrast (A2 `--app-primary` on `--app-primary-soft`, white on bare `--app-primary`, warning-tint links,
 * small trend figures), elevation `box-shadow` tokens, colour literals and non-disabled text `opacity` across
 * `src/app/components/portfolio/**`.
 *
 * Kept separate from `contrast.spec.ts` so the accounting and portfolio batches do not edit the same file on parallel
 * branches.
 */

const src = (path: string) => readFileSync(join(process.cwd(), path), 'utf8');
const styles = src('src/styles.scss');

const stripComments = (css: string) => css.replace(/\/\*[\s\S]*?\*\//g, '');
const stripScssComments = (css: string): string =>
  stripComments(css).replace(/(^|[\s;{}])\/\/[^\n]*/gm, '$1');

/** Body of the first rule whose selector line starts (at column 0) with `selector {`, braces matched. */
function block(css: string, selector: string): string {
  const text = stripComments(css);
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const m = new RegExp(`^${escaped}\\s*\\{`, 'm').exec(text);
  if (!m) throw new Error(`block not found: ${selector}`);
  let depth = 1;
  let i = m.index + m[0].length;
  const start = i;
  for (; i < text.length && depth > 0; i++) {
    if (text[i] === '{') depth++;
    else if (text[i] === '}') depth--;
  }
  return text.slice(start, i - 1);
}

/** Custom properties declared directly in a block body (nested rules are dropped). */
function tokens(body: string): Record<string, string> {
  let flat = '';
  let depth = 0;
  for (const ch of body) {
    if (ch === '{') depth++;
    else if (ch === '}') depth--;
    else if (depth === 0) flat += ch;
  }
  const out: Record<string, string> = {};
  for (const m of flat.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) out[m[1]] = m[2].trim();
  return out;
}

function hex(map: Record<string, string>, name: string): string {
  const value = map[name];
  expect(value, `${name} declared`).toBeDefined();
  expect(value, `${name} is a hex literal`).toMatch(/^#[0-9a-f]{6}$/i);
  return value;
}

function luminance(color: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(color.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function ratio(fg: string, bg: string): number {
  const [hi, lo] = [luminance(fg), luminance(bg)].sort((a, b) => b - a);
  return (hi + 0.05) / (lo + 0.05);
}

type Rgba = [r: number, g: number, b: number, a: number];

function parseRgba(value: string): Rgba {
  const m = /^rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*([\d.]+)\s*\)$/.exec(value.trim());
  if (!m) throw new Error(`not an rgba() literal: ${value}`);
  return [Number(m[1]), Number(m[2]), Number(m[3]), Number(m[4])];
}

function rgba(map: Record<string, string>, name: string): Rgba {
  const value = map[name];
  expect(value, `${name} declared`).toBeDefined();
  return parseRgba(value);
}

function composite([r, g, b, a]: Rgba, bg: string): string {
  return (
    '#' +
    [r, g, b]
      .map((c, k) => {
        const under = parseInt(bg.slice(1 + 2 * k, 3 + 2 * k), 16);
        return Math.round(a * c + (1 - a) * under)
          .toString(16)
          .padStart(2, '0');
      })
      .join('')
  );
}

function resolve(map: Record<string, string>, value: string): string {
  const m = /^var\((--[\w-]+)\)$/.exec(value);
  return m ? resolve(map, map[m[1]] ?? value) : value;
}

const light = tokens(block(styles, ':root'));
const dark = tokens(block(styles, '.app-dark-mode'));

describe('portfolio objective visual rules (contrast, shadows, colours, text opacity)', () => {
  const PORTFOLIO = join(process.cwd(), 'src/app/components/portfolio');
  const walkScss = (dir: string): string[] =>
    readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
      const path = join(dir, entry.name);
      if (entry.isDirectory()) return walkScss(path);
      return entry.name.endsWith('.scss') ? [path] : [];
    });
  const portfolioFiles = walkScss(PORTFOLIO)
    .map((path) => ({
      path: relative(process.cwd(), path).replace(/\\/g, '/'),
      text: stripScssComments(readFileSync(path, 'utf8')),
    }))
    .sort((a, b) => a.path.localeCompare(b.path));

  interface RuleBlock {
    selector: string;
    body: string;
    inheritedPrimarySoft: boolean;
    hasDarkInkBg: boolean;
    inKeyframes: boolean;
  }

  /** Direct declarations of every `{ ... }` rule block (nested rule bodies excluded from their parent). */
  function ruleBlocks(css: string): RuleBlock[] {
    const out: RuleBlock[] = [];
    const stack: RuleBlock[] = [];
    let header = '';
    for (let i = 0; i < css.length; i++) {
      const ch = css[i];
      if (ch === '#' && css[i + 1] === '{') {
        const end = css.indexOf('}', i + 2);
        if (end !== -1) {
          header += css.slice(i, end + 1);
          i = end;
          continue;
        }
      }
      if (ch === '{') {
        const inheritedPrimarySoft = stack.some((s) => /(?<![\w-])background(?:-color)?\s*:\s*var\(--app-primary-soft\b/.test(s.body));
        const inKeyframes = stack.some((s) => /^@keyframes\b/i.test(s.selector));
        stack.push({ selector: header.trim(), body: '', inheritedPrimarySoft, hasDarkInkBg: false, inKeyframes });
        header = '';
      } else if (ch === '}') {
        const top = stack.pop();
        if (top) {
          top.body += header;
          if (
            stack.length > 0 &&
            top.selector.includes('.app-dark-mode') &&
            /(?<![\w-])background(?:-color)?\s*:\s*var\(--app-primary-ink-bg\b/.test(top.body)
          ) {
            stack[stack.length - 1].hasDarkInkBg = true;
          }
          out.push(top);
        }
        header = '';
      } else if (ch === ';') {
        if (stack.length > 0) stack[stack.length - 1].body += header + ';';
        header = '';
      } else {
        header += ch;
      }
    }
    return out;
  }

  const normalize = (s: string): string => s.replace(/\s+/g, ' ').trim();

  it('no portfolio rule sets --app-primary text on --app-primary-soft (use --app-primary-soft-ink)', () => {
    const offenders: string[] = [];
    for (const { path, text } of portfolioFiles) {
      for (const rule of ruleBlocks(text)) {
        const ownPrimarySoft = /(?<![\w-])background(?:-color)?\s*:\s*var\(--app-primary-soft\b/.test(rule.body);
        const overridesBg = /(?<![\w-])background(?:-color)?\s*:\s*(?!none\b|transparent\b)/.test(rule.body);
        const onPrimarySoft = ownPrimarySoft || (rule.inheritedPrimarySoft && !overridesBg);
        const usesPrimaryInk = /(?<![\w-])color\s*:\s*var\(--app-primary(?:\s*,|\))/.test(rule.body);
        if (onPrimarySoft && usesPrimaryInk) {
          offenders.push(`${path}: ${normalize(rule.selector)}`);
        }
      }
    }
    expect(offenders).toEqual([]);
  });

  it('no portfolio rule puts white / --app-on-primary text on bare --app-primary without --app-primary-ink-bg', () => {
    const offenders: string[] = [];
    for (const { path, text } of portfolioFiles) {
      for (const rule of ruleBlocks(text)) {
        const barePrimaryBg = /(?<![\w-])background(?:-color)?\s*:\s*var\(--app-primary\)/.test(rule.body);
        const whiteText = /(?<![\w-])color\s*:\s*(?:#fff(?:fff)?\b|white\b|var\(--app-on-primary\b)/i.test(rule.body);
        if (barePrimaryBg && whiteText && !rule.hasDarkInkBg) {
          offenders.push(`${path}: ${normalize(rule.selector)}`);
        }
      }
    }
    expect(offenders).toEqual([]);
  });

  it('warning-tint banner links (.futures-stale-link, .fd-findings-link) use --app-primary-soft-ink and keep ≥ 4.5:1 in both themes', () => {
    const links = [
      { file: 'src/app/components/portfolio/dashboard/futures-card/futures-card.scss', selector: '.futures-stale-link' },
      { file: 'src/app/components/portfolio/futures-detail/futures-detail.scss', selector: '.fd-findings-link' },
    ];
    for (const { file, selector } of links) {
      expect(block(src(file), selector), `${file} ${selector}`).toMatch(/(?<![\w-])color\s*:\s*var\(--app-primary-soft-ink\)/);
    }
    for (const [name, theme] of [
      ['light', light],
      ['dark', dark],
    ] as const) {
      const ink = resolve(theme, theme['--app-primary-soft-ink']);
      const bg = composite(rgba(theme, '--app-state-warning-bg'), hex(theme, '--app-surface'));
      expect(ratio(ink, bg), `${name} --app-primary-soft-ink on --app-state-warning-bg over --app-surface`).toBeGreaterThanOrEqual(4.5);
    }
  });

  it('realized-pnl .bar-amount (11.5 px) uses the small-text trend ink tokens', () => {
    const css = stripScssComments(src('src/app/components/portfolio/realized-pnl/realized-pnl.scss'));
    const bar = block(css, '.bar');
    expect(bar).toMatch(/&\.up\s*\{[^{}]*\.bar-amount\s*\{[^}]*color\s*:\s*var\(--app-trend-positive-ink\)/);
    expect(bar).toMatch(/&\.down\s*\{[^{}]*\.bar-amount\s*\{[^}]*color\s*:\s*var\(--app-trend-negative-ink\)/);
  });

  it('every portfolio box-shadow uses an elevation token or a 0-blur ring (no hard-coded or colour-literal shadows)', () => {
    const ALLOWED_SHADOW_LAYER =
      /^(?:var\(--app-(?:card|raised)-shadow\)|inset 0 1px 0 var\(--app-inset-line\)|(?:inset )?0 0 0 \d+(?:px)? var\(--app-(?:focus-ring|primary)\))$/;
    const offenders: string[] = [];
    for (const { path, text } of portfolioFiles) {
      for (const m of text.matchAll(/(?<![\w-])box-shadow\s*:\s*([^;{}]+)/g)) {
        const value = normalize(m[1]).replace(/\s*!important\s*$/, '');
        const layers = value.split(',').map((s) => s.trim());
        if (layers.some((layer) => !ALLOWED_SHADOW_LAYER.test(layer))) {
          offenders.push(`${path}: box-shadow: ${value}`);
        }
      }
    }
    expect(offenders).toEqual([]);
  });

  it('no portfolio stylesheet contains hard-coded colour literals (#hex, rgb, rgba, hsl, hsla)', () => {
    const COLOR_LITERAL = /#[0-9a-f]{3,8}\b|(?<![\w-])(?:rgba?|hsla?)\s*\(/i;
    const offenders: string[] = [];
    for (const { path, text } of portfolioFiles) {
      for (const rule of ruleBlocks(text)) {
        for (const m of rule.body.matchAll(/(?<![\w-])[\w-]+\s*:\s*([^;]+)/g)) {
          const value = normalize(m[1]).replace(/\s*!important\s*$/, '');
          if (COLOR_LITERAL.test(value)) {
            offenders.push(`${path}: ${value}`);
          }
        }
      }
    }
    expect(offenders).toEqual([]);
  });

  it('no portfolio rule dims non-disabled text with opacity (non-text, loading and inverse-card exceptions stay on the shrinking allowlist)', () => {
    const OPACITY_ALLOWLIST: readonly { file: string; selector: string; reason: string }[] = [
      {
        file: 'src/app/components/portfolio/accounts/account-detail.scss',
        selector: '&.is-loading',
        reason: 'loading / non-interactive list state (pointer-events: none), not secondary text',
      },
      {
        file: 'src/app/components/portfolio/accounts/accounts-list.scss',
        selector: '&.is-loading',
        reason: 'loading state while refreshing account list, not secondary text',
      },
      {
        file: 'src/app/components/portfolio/accounts/accounts-list.scss',
        selector: '.acct-total-label',
        reason: 'inverse --app-accent card; styles.scss has no inverse muted text token (keeps ≥ 9:1 contrast)',
      },
      {
        file: 'src/app/components/portfolio/accounts/accounts-list.scss',
        selector: '.acct-total-note',
        reason: 'inverse --app-accent card; styles.scss has no inverse muted text token (keeps ≥ 9:1 contrast)',
      },
      {
        file: 'src/app/components/portfolio/dashboard/dashboard.scss',
        selector: 'i',
        reason: 'decorative 4rem empty-state icon, not text',
      },
      {
        file: 'src/app/components/portfolio/dividend-list/dividend-list.scss',
        selector: 'i',
        reason: 'decorative 4rem empty-state icon, not text',
      },
      {
        file: 'src/app/components/portfolio/import/import.scss',
        selector: 'i',
        reason: 'decorative upload dropzone icon (aria-hidden), not text',
      },
      {
        file: 'src/app/components/portfolio/realized-pnl/realized-pnl.scss',
        selector: '&.is-loading',
        reason: 'loading / non-interactive list state (pointer-events: none), not secondary text',
      },
      {
        file: 'src/app/components/portfolio/realized-pnl/realized-pnl.scss',
        selector: '.future &',
        reason: 'future-month state on the realized P&L chart: a future month has no bar, the dimmed label is the only marker (state, like disabled)',
      },
      {
        file: 'src/app/components/portfolio/transaction-list/transaction-list.scss',
        selector: 'i',
        reason: 'decorative 4rem empty-state icon, not text',
      },
    ];
    const STATE_SELECTOR = /:disabled\b|\[aria-disabled=['"]true['"]\]|\[aria-busy=['"]true['"]\]|\.disabled\b/;
    const found: string[] = [];
    for (const { path, text } of portfolioFiles) {
      for (const rule of ruleBlocks(text)) {
        if (rule.inKeyframes) continue;
        if (!/(?<![\w-])opacity\s*:\s*([^;]+)/.test(rule.body)) continue;
        const selector = normalize(rule.selector);
        if (STATE_SELECTOR.test(selector)) continue;
        found.push(`${path}: ${selector}`);
      }
    }
    const expected = OPACITY_ALLOWLIST.map((e) => `${e.file}: ${e.selector}`).sort();
    expect(found.sort()).toEqual(expected);
    for (const entry of OPACITY_ALLOWLIST) expect(entry.reason.length, entry.file).toBeGreaterThan(12);
  });

  it('import preview tr.dimmed de-emphasises row surface, border, side tag and result tag without text opacity', () => {
    const importScss = stripScssComments(src('src/app/components/portfolio/import/import.scss'));
    const blocks = ruleBlocks(importScss);
    const findRule = (sel: string) => blocks.find((r) => normalize(r.selector) === sel);

    const dimmedCell = findRule('tr.dimmed td');
    expect(dimmedCell, 'tr.dimmed td rule exists in import.scss').toBeDefined();
    expect(dimmedCell!.body).toMatch(/(?<![\w-])background\s*:\s*var\(--app-surface-soft\)/);
    expect(dimmedCell!.body).toMatch(/(?<![\w-])border-bottom-style\s*:\s*dashed\b/);
    expect(dimmedCell!.body).toMatch(/(?<![\w-])color\s*:\s*var\(--app-text-muted\)/);
    expect(dimmedCell!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    const dimmedStock = findRule('tr.dimmed .c-stock b');
    expect(dimmedStock, 'tr.dimmed .c-stock b rule exists in import.scss').toBeDefined();
    expect(dimmedStock!.body).toMatch(/(?<![\w-])font-weight\s*:\s*var\(--fw-regular\)/);
    expect(dimmedStock!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    const dimmedSide = findRule('tr.dimmed app-side-tag ::ng-deep .side-tag');
    expect(dimmedSide, 'tr.dimmed side tag rule exists in import.scss').toBeDefined();
    expect(dimmedSide!.body).toMatch(/(?<![\w-])background\s*:\s*transparent\b/);
    expect(dimmedSide!.body).toMatch(/(?<![\w-])border\s*:\s*1px dashed var\(--app-border\)/);
    expect(dimmedSide!.body).toMatch(/(?<![\w-])color\s*:\s*var\(--app-text-muted\)/);
    expect(dimmedSide!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    const dimmedTag = findRule('tr.dimmed app-tag ::ng-deep .tag');
    expect(dimmedTag, 'tr.dimmed result tag rule exists in import.scss').toBeDefined();
    expect(dimmedTag!.body).toMatch(/(?<![\w-])background\s*:\s*transparent\b/);
    expect(dimmedTag!.body).toMatch(/(?<![\w-])border-color\s*:\s*var\(--app-border\)/);
    expect(dimmedTag!.body).toMatch(/(?<![\w-])border-style\s*:\s*dashed\b/);
    expect(dimmedTag!.body).toMatch(/(?<![\w-])color\s*:\s*var\(--app-text-muted\)/);
    expect(dimmedTag!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    for (const [name, theme] of [
      ['light', light],
      ['dark', dark],
    ] as const) {
      expect(
        ratio(hex(theme, '--app-text-muted'), hex(theme, '--app-surface-soft')),
        `${name} dimmed row text on --app-surface-soft`,
      ).toBeGreaterThanOrEqual(4.5);
    }
  });
});
