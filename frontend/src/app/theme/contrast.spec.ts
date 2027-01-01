/// <reference types="node" />
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';

import { describe, expect, it } from 'vitest';

/**
 * Contrast (8.3): the ink variants for small trend-coloured text and the dark-mode primary button fill must keep
 * WCAG 2.x AA (4.5:1) on the surfaces they sit on, in both themes. Hex values are parsed from the stylesheets, so a
 * drifting token fails here. Pill / badge text sits on a translucent tint, so the pill ink tokens are checked against
 * that tint alpha-composited over each surface (#112).
 *
 * Semantic colours (danger / success / warning / dividend): one ink and one soft fill per role, pinned here with
 * their contrast and their distance from the market red and green (CIEDE2000, also under simulated red-green
 * colour blindness), plus a guard that state marks do not take the market colours.
 */

const src = (path: string) => readFileSync(join(process.cwd(), path), 'utf8');
const styles = src('src/styles.scss');
const btnScss = src('src/app/components/ui/btn/btn.scss');
const layoutScss = src('src/app/components/accounting/accounting-layout/accounting-layout.scss');
const timelineScss = src('src/app/components/accounting/timeline/timeline.scss');

const stripComments = (css: string) => css.replace(/\/\*[\s\S]*?\*\//g, '');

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

/** WCAG 2.x contrast ratio. */
function ratio(fg: string, bg: string): number {
  const [hi, lo] = [luminance(fg), luminance(bg)].sort((a, b) => b - a);
  return (hi + 0.05) / (lo + 0.05);
}

type Rgba = [r: number, g: number, b: number, a: number];

/** `rgba(r, g, b, a)` → channels; throws on anything else so a token switched to another syntax fails loudly. */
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

/** Alpha-blend a translucent colour over an opaque hex background (sRGB, rounded to 8 bit like the browser). */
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

/** Follow a `var(--x)` reference (no fallback) into the theme block. */
function resolve(map: Record<string, string>, value: string): string {
  const m = /^var\((--[\w-]+)\)$/.exec(value);
  return m ? resolve(map, map[m[1]] ?? value) : value;
}

const light = tokens(block(styles, ':root'));
const dark = tokens(block(styles, '.app-dark-mode'));

describe('contrast helpers', () => {
  it('ratio follows WCAG 2.x', () => {
    expect(ratio('#000000', '#ffffff')).toBeCloseTo(21, 5);
    expect(ratio('#ffffff', '#ffffff')).toBeCloseTo(1, 5);
    expect(ratio('#ffffff', '#8b7dff')).toBeCloseTo(3.24, 2);
  });

  it('composites rgba over a hex background', () => {
    expect(parseRgba('rgba(229, 72, 77, 0.12)')).toEqual([229, 72, 77, 0.12]);
    expect(() => parseRgba('#e5484d')).toThrow();
    expect(composite([0, 0, 0, 0.5], '#ffffff')).toBe('#808080');
    expect(composite([255, 0, 0, 1], '#000000')).toBe('#ff0000');
    expect(composite([255, 0, 0, 0], '#123456')).toBe('#123456');
  });

  it('slices the two theme blocks separately (a first-match regex would read the light value twice)', () => {
    expect(light['--app-surface']).toBe('#fafcff');
    expect(dark['--app-surface']).toBe('#171c24');
    expect(dark['--c-red']).toBe('#ff6369');
  });
});

describe.each([
  ['light', light],
  ['dark', dark],
])('%s theme ink tokens', (_name, theme) => {
  it.each(['--c-red-ink', '--c-green-ink'])('%s ≥ 4.5:1 on --app-surface and --app-surface-soft', (token) => {
    const ink = hex(theme, token);
    expect(ratio(ink, hex(theme, '--app-surface'))).toBeGreaterThanOrEqual(4.5);
    expect(ratio(ink, hex(theme, '--app-surface-soft'))).toBeGreaterThanOrEqual(4.5);
  });
});

describe('ink tokens keep the theme hues', () => {
  it('light ink is darker than the bright token; dark ink keeps the dark hue', () => {
    expect(luminance(hex(light, '--c-red-ink'))).toBeLessThan(luminance(hex(light, '--c-red')));
    expect(luminance(hex(light, '--c-green-ink'))).toBeLessThan(luminance(hex(light, '--c-green')));
    expect(dark['--c-red-ink']).toBe(dark['--c-red']);
    expect(dark['--c-green-ink']).toBe(dark['--c-green']);
  });
});

describe('trend ink pair follows the gain/loss convention', () => {
  it('default block (紅漲綠跌)', () => {
    expect(light['--app-trend-positive-ink']).toBe('var(--c-red-ink)');
    expect(light['--app-trend-negative-ink']).toBe('var(--c-green-ink)');
  });

  it('[data-gainloss="asian"]', () => {
    const asian = tokens(block(styles, '[data-gainloss="asian"]'));
    expect(asian['--app-trend-positive-ink']).toBe('var(--c-red-ink)');
    expect(asian['--app-trend-negative-ink']).toBe('var(--c-green-ink)');
  });

  it('[data-gainloss="western"]', () => {
    const western = tokens(block(styles, '[data-gainloss="western"]'));
    expect(western['--app-trend-positive-ink']).toBe('var(--c-green-ink)');
    expect(western['--app-trend-negative-ink']).toBe('var(--c-red-ink)');
  });
});

describe.each([
  ['light', light],
  ['dark', dark],
])('%s theme pill ink on its tint (#112)', (_name, theme) => {
  it.each([
    ['--c-red-pill-ink', '--c-red-soft'],
    ['--c-green-pill-ink', '--c-green-soft'],
  ])('%s ≥ 4.5:1 on %s over --app-surface and --app-surface-soft', (ink, tint) => {
    for (const surface of ['--app-surface', '--app-surface-soft']) {
      const bg = composite(rgba(theme, tint), hex(theme, surface));
      expect(ratio(hex(theme, ink), bg), `${ink} on ${tint} over ${surface}`).toBeGreaterThanOrEqual(4.5);
    }
  });
});

describe('trend pill ink pair follows the gain/loss convention', () => {
  it('default block (紅漲綠跌)', () => {
    expect(light['--app-trend-positive-pill-ink']).toBe('var(--c-red-pill-ink)');
    expect(light['--app-trend-negative-pill-ink']).toBe('var(--c-green-pill-ink)');
  });

  it('[data-gainloss="asian"]', () => {
    const asian = tokens(block(styles, '[data-gainloss="asian"]'));
    expect(asian['--app-trend-positive-pill-ink']).toBe('var(--c-red-pill-ink)');
    expect(asian['--app-trend-negative-pill-ink']).toBe('var(--c-green-pill-ink)');
  });

  it('[data-gainloss="western"] swaps it like the bright and ink pairs', () => {
    const western = tokens(block(styles, '[data-gainloss="western"]'));
    expect(western['--app-trend-positive-pill-ink']).toBe('var(--c-green-pill-ink)');
    expect(western['--app-trend-negative-pill-ink']).toBe('var(--c-red-pill-ink)');
  });
});

describe('accounting tone pill ink (#112)', () => {
  const host = tokens(block(layoutScss, ':host'));
  const swapped = tokens(block(layoutScss, ':host(.green-red)'));

  it('--tone-*-pill-ink are siblings of --tone-*, swapped under :host(.green-red)', () => {
    expect(host['--tone-neg-pill-ink']).toBe('var(--c-red-pill-ink)');
    expect(host['--tone-pos-pill-ink']).toBe('var(--c-green-pill-ink)');
    expect(swapped['--tone-neg-pill-ink']).toBe('var(--c-green-pill-ink)');
    expect(swapped['--tone-pos-pill-ink']).toBe('var(--c-red-pill-ink)');
  });

  describe.each([
    ['light', light],
    ['dark', dark],
  ])('%s theme', (_name, theme) => {
    it.each([
      ['default', host],
      ['.green-red', swapped],
    ])('resolved --tone-neg-pill-ink (%s) ≥ 4.5:1 on its own market tint over both surfaces', (_pref, layer) => {
      const token = layer['--tone-neg-pill-ink'];
      const ink = resolve(theme, token);
      expect(ink).toMatch(/^#[0-9a-f]{6}$/i);
      const tint = token.includes('red') ? '--c-red-soft' : '--c-green-soft';
      for (const surface of ['--app-surface', '--app-surface-soft']) {
        const bg = composite(rgba(theme, tint), hex(theme, surface));
        expect(ratio(ink, bg), `${tint} over ${surface}`).toBeGreaterThanOrEqual(4.5);
      }
    });
  });
});

describe('dark primary button', () => {
  it('white on --app-primary-ink-bg ≥ 4.5:1 (dark only; light keeps --app-primary)', () => {
    expect(ratio('#ffffff', hex(dark, '--app-primary-ink-bg'))).toBeGreaterThanOrEqual(4.5);
    expect(light['--app-primary-ink-bg']).toBeUndefined();
  });

  it('dark hover fill is distinct from (darker than) the rest fill and keeps white ≥ 4.5:1 (#113)', () => {
    const hover = hex(dark, '--app-primary-ink-bg-hover');
    const rest = hex(dark, '--app-primary-ink-bg');
    expect(ratio('#ffffff', hover)).toBeGreaterThanOrEqual(4.5);
    expect(hover.toLowerCase()).not.toBe(rest.toLowerCase());
    expect(luminance(hover)).toBeLessThan(luminance(rest));
    expect(light['--app-primary-ink-bg-hover']).toBeUndefined();
  });

  it('btn.scss paints the ink bg at rest and the hover ink bg on hover (light falls back to --app-primary / -hover)', () => {
    const primary = block(btnScss, '.btn-primary');
    const rest = primary.replace(/&[^{]*\{[^}]*\}/g, '');
    expect(rest).toMatch(/background:\s*var\(--app-primary-ink-bg,\s*var\(--app-primary\)\)/);
    const hover = /&:hover[^{]*\{([^}]*)\}/.exec(primary)![1];
    expect(hover).toMatch(/background:\s*var\(--app-primary-ink-bg-hover,\s*var\(--app-primary-hover\)\)/);
    expect(primary).not.toMatch(/&:active/);
  });
});

describe('large figures keep the bright tokens', () => {
  it('the accounting .neg / .pos rule resolves --tone-neg / --tone-pos to the bright --c-red / --c-green', () => {
    expect(block(timelineScss, '.neg')).toMatch(/color:\s*var\(--tone-neg,\s*var\(--c-red\)\)/);
    expect(block(timelineScss, '.pos')).toMatch(/color:\s*var\(--tone-pos,\s*var\(--c-green\)\)/);
    const host = tokens(block(layoutScss, ':host'));
    expect(host['--tone-neg']).toBe('var(--c-red)');
    expect(host['--tone-pos']).toBe('var(--c-green)');
    const swapped = tokens(block(layoutScss, ':host(.green-red)'));
    expect(swapped['--tone-neg']).toBe('var(--c-green)');
    expect(swapped['--tone-pos']).toBe('var(--c-red)');
  });

  it('small-text tone variants are siblings of --tone-*, swapped by the same preference', () => {
    const host = tokens(block(layoutScss, ':host'));
    expect(host['--tone-neg-ink']).toBe('var(--c-red-ink)');
    expect(host['--tone-pos-ink']).toBe('var(--c-green-ink)');
    const swapped = tokens(block(layoutScss, ':host(.green-red)'));
    expect(swapped['--tone-neg-ink']).toBe('var(--c-green-ink)');
    expect(swapped['--tone-pos-ink']).toBe('var(--c-red-ink)');
  });
});

describe('sidebar wordmark', () => {
  it.each([
    ['light', '--app-text', light],
    ['light', '--app-text-muted', light],
    ['dark', '--app-text', dark],
    ['dark', '--app-text-muted', dark],
  ])('%s theme: %s on --app-surface-glass over --app-bg ≥ 4.5', (_name, token, theme) => {
    const bg = composite(rgba(theme, '--app-surface-glass'), hex(theme, '--app-bg'));
    expect(ratio(hex(theme, token), bg)).toBeGreaterThanOrEqual(4.5);
  });
});

describe('warning pair (帳單 tag / bill dot / cap bar near)', () => {
  const calScss = src('src/app/components/accounting/calendar-month/calendar-month.scss');
  const overviewScss = src('src/app/components/accounting/month-overview/month-overview.scss');
  const capScss = src('src/app/components/ui/cap-bar/cap-bar.scss');

  it('there is one warning colour: the amber --app-warning with its soft fill; the old --app-banner-warn pair is gone', () => {
    expect(light['--app-warning']).toBe('#694902');
    expect(dark['--app-warning']).toBe('#fdcc5b');
    expect(rgba(light, '--app-state-warning-bg')).toEqual([0x69, 0x49, 0x02, 0.12]);
    expect(rgba(dark, '--app-state-warning-bg')).toEqual([0xfd, 0xcc, 0x5b, 0.16]);
    for (const theme of [light, dark]) {
      expect(theme['--app-banner-warn']).toBeUndefined();
      expect(theme['--app-banner-warn-soft']).toBeUndefined();
    }
  });

  it('the 帳單 tag, legend swatch and 這個月要處理 tag use the pair; the bill dot is solid warning', () => {
    for (const css of [calScss, overviewScss]) {
      const tag = block(css, '.tag-bill');
      expect(tag).toMatch(/background:\s*var\(--app-state-warning-bg\)/);
      expect(tag).toMatch(/color:\s*var\(--app-warning\)/);
    }
    expect(block(calScss, '.bill-dot')).toMatch(/background:\s*var\(--app-warning\)/);
  });

  it('the 發票 mark and dot are not a warning: they take the blue-grey --app-slate, so they differ from the bill dot', () => {
    expect(block(calScss, '.inv-dot')).toMatch(/background:\s*var\(--app-slate\)/);
    expect(block(calScss, '.inv-mark')).toMatch(/color:\s*var\(--app-slate\)/);
    expect(light['--app-slate']).toBe('#7b87a8');
    expect(dark['--app-slate']).toBe('#96a5c5');
  });

  it('the cap bar near state uses the pair', () => {
    const near = block(capScss, '.near');
    expect(near).toMatch(/--cap-fill:\s*var\(--app-warning\)/);
    expect(near).not.toContain('pill-ink');
  });

  // Backgrounds the text can sit on: --app-surface is the calendar card, the legend row, the 本月摘要 pane and a
  // future day (transparent); --app-surface-soft is a past day; a selected day is --app-primary-soft over the card.
  const backgrounds: [string, (theme: Record<string, string>) => string][] = [
    ['future day / legend / 本月摘要 (surface)', (t) => hex(t, '--app-surface')],
    ['past day (surface-soft)', (t) => hex(t, '--app-surface-soft')],
    ['selected day (primary-soft over surface)', (t) => composite(rgba(t, '--app-primary-soft'), hex(t, '--app-surface'))],
    ['page (bg)', (t) => hex(t, '--app-bg')],
  ];

  // Pinned ratios of the 帳單 tag text on its composited tint (2 decimals): a change of token or surface moves a
  // number and fails here. `page (bg)` is not a surface the tag sits on; it is listed for reference only.
  const pinned: Record<string, number[]> = {
    light: [6.65, 6.04, 5.75, 6.17],
    dark: [7.78, 6.8, 6.12, 8.74],
  };

  describe.each([
    ['light', light],
    ['dark', dark],
  ])('%s theme', (name, theme) => {
    it('帳單 tag text on its soft tint: pinned ratio per background', () => {
      const got = backgrounds.map(([, under]) =>
        Number(ratio(hex(theme, '--app-warning'), composite(rgba(theme, '--app-state-warning-bg'), under(theme))).toFixed(2)),
      );
      expect(got).toEqual(pinned[name]);
    });

    it('帳單 tag text ≥ 4.5:1 on its tint over every surface the tag sits on (future, past and selected day)', () => {
      for (const value of pinned[name].slice(0, 3)) {
        expect(value).toBeGreaterThanOrEqual(4.5);
      }
    });

    it.each(backgrounds)('cap bar near text on %s ≥ 4.5:1 (no tint)', (_label, under) => {
      expect(ratio(hex(theme, '--app-warning'), under(theme))).toBeGreaterThanOrEqual(4.5);
    });
  });
});

describe('toast inks on the inverse surface', () => {
  it('the ok / error inks are the other theme\'s success / danger inks (the toast surface is the inverse of the page)', () => {
    expect(light['--app-toast-ok']).toBe(dark['--app-success']);
    expect(light['--app-toast-error']).toBe(dark['--app-danger']);
    expect(dark['--app-toast-ok']).toBe(light['--app-success']);
    expect(dark['--app-toast-error']).toBe(light['--app-danger']);
  });

  describe.each([
    ['light', light],
    ['dark', dark],
  ])('%s theme', (_name, theme) => {
    const surface = (t: Record<string, string>) => hex(t, '--app-accent');

    it('text (--app-surface) and the action ink ≥ 4.5:1 on --app-accent', () => {
      expect(ratio(hex(theme, '--app-surface'), surface(theme))).toBeGreaterThanOrEqual(4.5);
      expect(ratio(hex(theme, '--app-toast-action'), surface(theme))).toBeGreaterThanOrEqual(4.5);
    });

    it('icon inks (ok / error) ≥ 4.5:1 on --app-accent', () => {
      expect(ratio(hex(theme, '--app-toast-ok'), surface(theme))).toBeGreaterThanOrEqual(4.5);
      expect(ratio(hex(theme, '--app-toast-error'), surface(theme))).toBeGreaterThanOrEqual(4.5);
    });
  });
});

describe('banner headings on their tints over the page background', () => {
  describe.each([
    ['light', light],
    ['dark', dark],
  ])('%s theme', (_name, theme) => {
    const unders: [string, (t: Record<string, string>) => string][] = [
      ['--app-bg', (t) => hex(t, '--app-bg')],
      ['--app-surface', (t) => hex(t, '--app-surface')],
    ];

    it.each(unders)('錯誤 / 注意 / 資訊 headings ≥ 4.5:1 on their tint over %s', (_label, under) => {
      const base = under(theme);
      const tint = (token: string) => composite(rgba(theme, token), base);
      expect(ratio(hex(theme, '--app-danger'), tint('--app-state-danger-bg'))).toBeGreaterThanOrEqual(4.5);
      expect(ratio(hex(theme, '--app-warning'), tint('--app-state-warning-bg'))).toBeGreaterThanOrEqual(4.5);
      expect(ratio(hex(theme, '--app-text'), tint('--app-primary-soft'))).toBeGreaterThanOrEqual(4.5);
    });

    it.each(unders)('detail text (--app-text) ≥ 4.5:1 on the 錯誤 and 注意 tints over %s', (_label, under) => {
      const base = under(theme);
      for (const token of ['--app-state-danger-bg', '--app-state-warning-bg']) {
        expect(ratio(hex(theme, '--app-text'), composite(rgba(theme, token), base))).toBeGreaterThanOrEqual(4.5);
      }
    });

    it.each(unders)('資訊 close icon (--app-text-muted) ≥ 3:1 on its tint over %s', (_label, under) => {
      const tint = composite(rgba(theme, '--app-primary-soft'), under(theme));
      expect(ratio(hex(theme, '--app-text-muted'), tint)).toBeGreaterThanOrEqual(3);
    });

    it.each(unders)('資訊 icon (--app-primary) ≥ 3:1 on its tint over %s', (_label, under) => {
      const tint = composite(rgba(theme, '--app-primary-soft'), under(theme));
      expect(ratio(hex(theme, '--app-primary'), tint)).toBeGreaterThanOrEqual(3);
    });
  });
});

describe('notification count pill', () => {
  describe.each([
    ['light', light],
    ['dark', dark],
  ])('%s theme', (_name, theme) => {
    it('--app-count-ink ≥ 4.5:1 on the alert pill (--app-danger) and on the primary pill (--app-primary)', () => {
      const ink = hex(theme, '--app-count-ink');
      expect(ratio(ink, hex(theme, '--app-danger'))).toBeGreaterThanOrEqual(4.5);
      expect(ratio(ink, hex(theme, '--app-primary'))).toBeGreaterThanOrEqual(4.5);
    });
  });

  it('the global .notif-count paints the pill from those tokens', () => {
    const rule = block(styles, '.notif-count');
    expect(rule).toContain('var(--app-count-ink)');
    expect(rule).toContain('var(--app-primary)');
    // the class keeps its name (the notification tone is called `red`); the fill is the danger ink, not the market red
    expect(block(styles, '.notif-count--red')).toContain('var(--app-danger)');
    expect(block(styles, '.notif-count--red')).not.toContain('--c-red');
  });
});

describe('futures card margin warning (spec §9: amber, never red / accent)', () => {
  const cardScss = src('src/app/components/portfolio/dashboard/futures-card/futures-card.scss');

  it('the warning value and the ⚠ 追繳 tag use the warning pair, not the danger / accent tokens', () => {
    const value = block(cardScss, '.futures-row--warn .futures-value');
    expect(value).toMatch(/color:\s*var\(--app-warning\)/);
    const tag = block(cardScss, '.margin-warn-tag');
    expect(tag).toMatch(/background:\s*var\(--app-state-warning-bg\)/);
    expect(tag).toMatch(/color:\s*var\(--app-warning\)/);
    for (const banned of ['--app-danger', '--app-primary', '--c-red', '--app-trend-']) {
      expect(value + tag).not.toContain(banned);
    }
    expect(stripComments(cardScss)).not.toContain('--app-danger');
  });

  it('columns follow the card width: an inline-size container, a 600px container query, no width cap', () => {
    const css = stripComments(cardScss);
    expect(css).toMatch(/container:\s*futures-card\s*\/\s*inline-size/);
    expect(css).toMatch(/@container futures-card \(min-width: 600px\)/);
    expect(css).not.toMatch(/max-width/);
    expect(css).not.toContain('30rem');
    expect(css).not.toMatch(/@media/);
  });

  // The card is a bento on --app-surface. Pinned (2 decimals): the value on the surface, the tag on its tint.
  const pinned: Record<string, [number, number]> = { light: [8, 6.65], dark: [11.37, 7.78] };

  it.each([
    ['light', light],
    ['dark', dark],
  ])('%s theme: warning text ≥ 4.5:1 on the card surface and on the tag tint', (name, theme) => {
    const surface = hex(theme, '--app-surface');
    const ink = hex(theme, '--app-warning');
    const got = [
      Number(ratio(ink, surface).toFixed(2)),
      Number(ratio(ink, composite(rgba(theme, '--app-state-warning-bg'), surface)).toFixed(2)),
    ];
    expect(got).toEqual(pinned[name]);
    for (const value of got) expect(value).toBeGreaterThanOrEqual(4.5);
  });
});

// ---- Semantic colours (danger / success / warning / dividend) ----------------------------------------------------

type Lab = [l: number, a: number, b: number];
type Rgb = [r: number, g: number, b: number];
type Vision = 'normal' | 'deutan' | 'protan';

const linear = (c: number): number => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
const gamma = (u: number): number => {
  const v = Math.min(1, Math.max(0, u));
  return v <= 0.0031308 ? 12.92 * v : 1.055 * v ** (1 / 2.4) - 0.055;
};
const rgbOf = (color: string): Rgb => [1, 3, 5].map((i) => parseInt(color.slice(i, i + 2), 16) / 255) as Rgb;

/** Machado, Oliveira & Fernandes 2009, severity 1.0 (full deuteranopia / protanopia), applied in linear RGB. */
const CVD: Record<Exclude<Vision, 'normal'>, number[][]> = {
  protan: [
    [0.152286, 1.052583, -0.204868],
    [0.114503, 0.786281, 0.099216],
    [-0.003882, -0.048116, 1.051998],
  ],
  deutan: [
    [0.367322, 0.860646, -0.227968],
    [0.280085, 0.672501, 0.047413],
    [-0.01182, 0.04294, 0.968881],
  ],
};

function seenAs(rgb: Rgb, vision: Vision): Rgb {
  if (vision === 'normal') return rgb;
  const lin = rgb.map(linear);
  return CVD[vision].map((row) => gamma(row[0] * lin[0] + row[1] * lin[1] + row[2] * lin[2])) as Rgb;
}

/** sRGB (0..1) → CIELAB, D65. */
function labOf(rgb: Rgb): Lab {
  const [r, g, b] = rgb.map(linear);
  const x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047;
  const y = 0.2126729 * r + 0.7151522 * g + 0.072175 * b;
  const z = (0.0193339 * r + 0.119192 * g + 0.9503041 * b) / 1.08883;
  const f = (t: number): number => (t > 216 / 24389 ? Math.cbrt(t) : ((24389 / 27) * t + 16) / 116);
  const [fx, fy, fz] = [f(x), f(y), f(z)];
  return [116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)];
}

const rad = (deg: number): number => (deg * Math.PI) / 180;
const deg = (r: number): number => (r * 180) / Math.PI;

/** CIEDE2000 colour difference (Sharma, Wu & Dalal 2005). */
function deltaE([l1, a1, b1]: Lab, [l2, a2, b2]: Lab): number {
  const cm = (Math.hypot(a1, b1) + Math.hypot(a2, b2)) / 2;
  const g = 0.5 * (1 - Math.sqrt(cm ** 7 / (cm ** 7 + 25 ** 7)));
  const [a1p, a2p] = [(1 + g) * a1, (1 + g) * a2];
  const [c1p, c2p] = [Math.hypot(a1p, b1), Math.hypot(a2p, b2)];
  const hue = (b: number, a: number, c: number): number => (c === 0 ? 0 : (deg(Math.atan2(b, a)) + 360) % 360);
  const [h1p, h2p] = [hue(b1, a1p, c1p), hue(b2, a2p, c2p)];
  let dh = 0;
  if (c1p * c2p !== 0) {
    dh = h2p - h1p;
    if (dh > 180) dh -= 360;
    else if (dh < -180) dh += 360;
  }
  const dHp = 2 * Math.sqrt(c1p * c2p) * Math.sin(rad(dh / 2));
  const [lm, cpm] = [(l1 + l2) / 2, (c1p + c2p) / 2];
  let hm = h1p + h2p;
  if (c1p * c2p !== 0) {
    hm = (h1p + h2p) / 2;
    if (Math.abs(h1p - h2p) > 180) hm += h1p + h2p < 360 ? 180 : -180;
  }
  const t = 1 - 0.17 * Math.cos(rad(hm - 30)) + 0.24 * Math.cos(rad(2 * hm)) + 0.32 * Math.cos(rad(3 * hm + 6)) - 0.2 * Math.cos(rad(4 * hm - 63));
  const rc = 2 * Math.sqrt(cpm ** 7 / (cpm ** 7 + 25 ** 7));
  const sl = 1 + (0.015 * (lm - 50) ** 2) / Math.sqrt(20 + (lm - 50) ** 2);
  const [sc, sh] = [1 + 0.045 * cpm, 1 + 0.015 * cpm * t];
  const rt = -Math.sin(rad(2 * 30 * Math.exp(-(((hm - 275) / 25) ** 2)))) * rc;
  const [dl, dc, dhh] = [(l2 - l1) / sl, (c2p - c1p) / sc, dHp / sh];
  return Math.sqrt(dl ** 2 + dc ** 2 + dhh ** 2 + rt * dc * dhh);
}

/** Colour difference of two hex colours as a person with `vision` sees them. */
const difference = (a: string, b: string, vision: Vision): number => deltaE(labOf(seenAs(rgbOf(a), vision)), labOf(seenAs(rgbOf(b), vision)));

const ROLES = ['danger', 'success', 'warning', 'dividend'] as const;
const VISIONS: readonly Vision[] = ['normal', 'deutan', 'protan'];

describe('colour difference helpers', () => {
  it('deltaE reproduces the CIEDE2000 reference pairs (Sharma et al., table 1)', () => {
    expect(deltaE([50, 2.6772, -79.7751], [50, 0, -82.7485])).toBeCloseTo(2.0425, 4);
    expect(deltaE([50, 2.5, 0], [73, 25, -18])).toBeCloseTo(27.1492, 4);
    expect(deltaE([60.2574, -34.0099, 36.2677], [60.4626, -34.1751, 39.4387])).toBeCloseTo(1.2644, 4);
    expect(deltaE([2.0776, 0.0795, -1.135], [0.9033, -0.0636, -0.5514])).toBeCloseTo(0.9082, 4);
  });

  it('a colour is at distance 0 from itself, and red and green move together under the simulations', () => {
    expect(difference('#e5484d', '#e5484d', 'protan')).toBe(0);
    const normal = difference('#e5484d', '#1f9d6b', 'normal');
    expect(difference('#e5484d', '#1f9d6b', 'deutan')).toBeLessThan(normal);
    expect(difference('#e5484d', '#1f9d6b', 'protan')).toBeLessThan(normal);
  });
});

describe('semantic colours', () => {
  const pinned: Record<string, Record<(typeof ROLES)[number], string>> = {
    light: { danger: '#a21774', success: '#0d6b82', warning: '#694902', dividend: '#824aa7' },
    dark: { danger: '#fd73c5', success: '#58c7e7', warning: '#fdcc5b', dividend: '#cc92f5' },
  };
  const tintAlpha: Record<string, number> = { light: 0.12, dark: 0.16 };

  describe.each([
    ['light', light],
    ['dark', dark],
  ])('%s theme', (name, theme) => {
    it.each(ROLES)('--app-%s is the chosen ink and its soft fill is the same colour at 12 % (light) / 16 % (dark)', (role) => {
      const ink = hex(theme, `--app-${role}`);
      expect(ink).toBe(pinned[name][role]);
      const [r, g, b] = rgbOf(ink).map((c) => Math.round(c * 255));
      expect(rgba(theme, `--app-state-${role}-bg`)).toEqual([r, g, b, tintAlpha[name]]);
    });

    it.each(ROLES)('--app-%s text ≥ 4.5:1 on the card, the soft surface and the page, bare and on its own soft fill', (role) => {
      const ink = hex(theme, `--app-${role}`);
      for (const surface of ['--app-surface', '--app-surface-soft', '--app-bg']) {
        const under = hex(theme, surface);
        expect(ratio(ink, under), `${role} on ${surface}`).toBeGreaterThanOrEqual(4.5);
        const tint = composite(rgba(theme, `--app-state-${role}-bg`), under);
        expect(ratio(ink, tint), `${role} on its soft fill over ${surface}`).toBeGreaterThanOrEqual(4.5);
      }
    });

    it.each(ROLES)('--app-on-state ≥ 4.5:1 on a solid --app-%s fill', (role) => {
      expect(ratio(hex(theme, '--app-on-state'), hex(theme, `--app-${role}`))).toBeGreaterThanOrEqual(4.5);
    });

    // The reason for the change: a state mark must not be taken for 漲 or 跌, whichever way the gain/loss setting
    // points. Both market colours, the bright one (large figures) and the ink (small text); 10 is the floor the
    // owner set for the amber under simulated red-green colour blindness, applied here to all four inks.
    it.each(ROLES)('--app-%s is at least 10 (CIEDE2000) from the market red and green, also under simulated deuteranopia / protanopia', (role) => {
      const ink = hex(theme, `--app-${role}`);
      for (const market of ['--c-red', '--c-red-ink', '--c-green', '--c-green-ink']) {
        for (const vision of VISIONS) {
          expect(difference(ink, hex(theme, market), vision), `${role} vs ${market} (${vision})`).toBeGreaterThanOrEqual(10);
        }
      }
    });
  });

  it('the dark amber keeps its distance from the market green under simulated protanopia (was 6 with a plain lightening)', () => {
    const amber = hex(dark, '--app-warning');
    expect(difference(amber, hex(dark, '--c-green'), 'protan')).toBeGreaterThanOrEqual(12);
    expect(difference('#f1c881', hex(dark, '--c-green'), 'protan')).toBeLessThan(10);
  });

  it('with normal vision the four inks are at least 14 from each other', () => {
    for (const theme of [light, dark]) {
      for (const [i, a] of ROLES.entries()) {
        for (const b of ROLES.slice(i + 1)) {
          expect(difference(hex(theme, `--app-${a}`), hex(theme, `--app-${b}`), 'normal'), `${a} vs ${b}`).toBeGreaterThanOrEqual(14);
        }
      }
    }
  });
});

describe('state marks do not take the market colours', () => {
  const APP = join(process.cwd(), 'src/app');
  const walk = (dir: string): string[] =>
    readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
      const path = join(dir, entry.name);
      if (entry.isDirectory()) return walk(path);
      return /\.(scss|html|ts)$/.test(entry.name) && !entry.name.endsWith('.spec.ts') ? [path] : [];
    });
  const files = walk(APP).map((path) => ({ path: relative(process.cwd(), path).replace(/\\/g, '/'), text: stripComments(readFileSync(path, 'utf8')) }));

  /**
   * `--c-red` / `--c-green` (and their -ink / -soft / -pill-ink variants) are for market moves and accounting amounts.
   * Outside `styles.scss` they are reached through `--app-trend-*` (market) or as the fallback of `--tone-*` (amounts);
   * the files below are the only ones that name them any other way.
   */
  const DIRECT: Record<string, string> = {
    'src/app/components/accounting/accounting-layout/accounting-layout.scss': 'defines --tone-* from the pair',
    'src/app/components/accounting/category-picker/category-picker.scss': 'the amount on the chosen-category row',
    'src/app/components/accounting/entry-form/entry-form.scss': 'the 手續費 chip: the suggested fee and the added fee, both a negative amount',
    'src/app/components/ui/timeline/timeline.scss': 'the income amount variant of a portfolio timeline row',
  };

  /**
   * Places whose text is (or carries) a formatted amount but that sit beside state marks in the same stylesheet: each
   * keeps the amount colour it had before the semantic tokens came in. `rule` captures the body of the rule.
   */
  const AMOUNTS: { what: string; file: string; rule: RegExp; expected: Record<string, string> }[] = [
    {
      what: 'entry form 手續費 chip (suggestion button and added fee)',
      file: 'src/app/components/accounting/entry-form/entry-form.scss',
      rule: /&\.fee\s*\{([^}]*)\}/,
      expected: { background: 'var(--c-red-soft)', color: 'var(--c-red-pill-ink)' },
    },
    {
      what: 'portfolio timeline income amount',
      file: 'src/app/components/ui/timeline/timeline.scss',
      rule: /^\.income\s*\{([^}]*)\}/m,
      expected: { color: 'var(--c-green)' },
    },
    {
      what: "category picker chosen row's amount",
      file: 'src/app/components/accounting/category-picker/category-picker.scss',
      rule: /\.sel small\s*\{([^}]*)\}/,
      expected: { color: 'var(--c-red)' },
    },
  ];
  const declarations = (body: string): Record<string, string> =>
    Object.fromEntries([...body.matchAll(/([\w-]+)\s*:\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]));

  it('no component names the market red / green directly, except as the fallback of an amount tone', () => {
    const offenders = files
      .filter(({ text }) => /var\(--c-(red|green)[\w-]*/.test(text.replace(/var\(--tone-(neg|pos)[\w-]*,\s*var\(--c-(red|green)[\w-]*\)\)/g, '')))
      .map(({ path }) => path)
      .sort();
    expect(offenders).toEqual(Object.keys(DIRECT).sort());
  });

  for (const { what, file, rule, expected } of AMOUNTS) {
    it(`an amount keeps the market colour, not a state colour: ${what}`, () => {
      const body = rule.exec(stripComments(src(file)))?.[1];
      expect(body, `rule not found in ${file}`).toBeDefined();
      const found = declarations(body!);
      for (const [property, value] of Object.entries(expected)) expect(found[property]).toBe(value);
      expect(body).not.toMatch(/--app-(danger|success|warning|state-)/);
    });
  }

  it('no component puts an amount-tone pill ink on a state soft fill (the red pill ink is under 4.5:1 on the amber fill)', () => {
    const offenders = files.filter(({ text }) => /--tone-(neg|pos)-pill-ink/.test(text) && /--app-state-\w+-bg/.test(text)).map(({ path }) => path);
    expect(offenders).toEqual([]);
  });

  it('the old amber pair is not used anywhere', () => {
    expect(files.filter(({ text }) => text.includes('--app-banner-warn')).map(({ path }) => path)).toEqual([]);
    expect(stripComments(styles)).not.toContain('--app-banner-warn');
  });

  it('chart fills that are not a state use chart colours: the asset bar segments and their legend swatches', () => {
    const dash = src('src/app/components/portfolio/dashboard/dashboard.scss');
    const text = stripComments(dash);
    for (const rule of [/\.seg-cash\s*\{([^}]*)\}/, /&\.cash\s*\{([^}]*)\}/]) expect(rule.exec(text)?.[1]).toMatch(/background:\s*var\(--app-series-6\)/);
    for (const rule of [/\.seg-futures\s*\{([^}]*)\}/, /&\.futures\s*\{([^}]*)\}/]) expect(rule.exec(text)?.[1]).toMatch(/background:\s*var\(--app-slate\)/);
  });
});

describe('muted text contrast (A1)', () => {
  it('light --app-text-muted is #5f6673', () => {
    expect(light['--app-text-muted']).toBe('#5f6673');
  });

  it.each([
    ['light', light],
    ['dark', dark],
  ])('%s theme: --app-text-muted ≥ 4.5:1 on --app-surface, --app-bg and --app-surface-soft', (_name, theme) => {
    const ink = hex(theme, '--app-text-muted');
    for (const surface of ['--app-surface', '--app-bg', '--app-surface-soft']) {
      expect(ratio(ink, hex(theme, surface)), `${_name} muted on ${surface}`).toBeGreaterThanOrEqual(4.5);
    }
  });
});

describe('primary soft ink contrast (A2)', () => {
  it('--app-primary keeps its brand values; --app-primary-soft-ink overrides only in dark', () => {
    expect(light['--app-primary']).toBe('#533afd');
    expect(dark['--app-primary']).toBe('#8b7dff');
    expect(light['--app-primary-soft-ink']).toBe('var(--app-primary)');
    expect(dark['--app-primary-soft-ink']).toBe('#b3a8ff');
  });

  it.each([
    ['light', light],
    ['dark', dark],
  ])('%s theme: --app-primary-soft-ink ≥ 4.5:1 on --app-primary-soft over every surface', (_name, theme) => {
    const ink = resolve(theme, theme['--app-primary-soft-ink']);
    for (const surface of ['--app-surface', '--app-bg', '--app-surface-soft']) {
      const bg = composite(rgba(theme, '--app-primary-soft'), hex(theme, surface));
      expect(ratio(ink, bg), `${_name} primary-soft-ink on ${surface}`).toBeGreaterThanOrEqual(4.5);
    }
  });

  it('shell and shared primitives use --app-primary-soft-ink on --app-primary-soft', () => {
    expect(block(btnScss, '.btn-soft')).toMatch(/color:\s*var\(--app-primary-soft-ink\)/);
    expect(block(src('src/app/components/ui/tag/tag.scss'), '.tag-primary')).toMatch(/color:\s*var\(--app-primary-soft-ink\)/);
    expect(block(src('src/app/components/ui/reward-state-tag/reward-state-tag.scss'), ".rst[data-state='posted']")).toMatch(/color:\s*var\(--app-primary-soft-ink\)/);
    const sidebar = stripComments(src('src/app/components/sidebar/sidebar.scss'));
    expect(sidebar.match(/color:\s*var\(--app-primary-soft-ink\)/g)).toHaveLength(2);
    expect(stripComments(src('src/app/components/shell/sub-nav/sub-nav.scss'))).toMatch(/color:\s*var\(--app-primary-soft-ink\)/);
  });
});

describe('mobile nav plus button and settings preview contrast', () => {
  it('mobile-nav .m-plus uses ink background, on-primary text and elevation token (no purple glow)', () => {
    const plus = block(src('src/app/components/mobile-nav/mobile-nav.scss'), '.m-plus');
    expect(plus).toMatch(/background:\s*var\(--app-primary-ink-bg,\s*var\(--app-primary\)\)/);
    expect(plus).toMatch(/color:\s*var\(--app-on-primary\)/);
    expect(plus).toMatch(/box-shadow:\s*var\(--app-raised-shadow\)/);
    expect(plus).not.toContain('rgba(83, 58, 253');
  });

  it('settings preview pills use the trend pill ink pair', () => {
    const settings = src('src/app/components/settings/settings.scss');
    expect(block(settings, '.pos')).toMatch(/color:\s*var\(--app-trend-positive-pill-ink\)/);
    expect(block(settings, '.neg')).toMatch(/color:\s*var\(--app-trend-negative-pill-ink\)/);
  });
});

describe('accounting objective visual rules (contrast, shadows, colours, text opacity)', () => {
  const ACCOUNTING = join(process.cwd(), 'src/app/components/accounting');
  const walkScss = (dir: string): string[] =>
    readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
      const path = join(dir, entry.name);
      if (entry.isDirectory()) return walkScss(path);
      return entry.name.endsWith('.scss') ? [path] : [];
    });
  const stripScssComments = (css: string): string =>
    css
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .replace(/(^|[\s;{}])\/\/[^\n]*/gm, '$1');
  const accountingFiles = walkScss(ACCOUNTING)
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
        stack.push({ selector: header.trim(), body: '', inheritedPrimarySoft, hasDarkInkBg: false });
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

  it('no accounting rule sets --app-primary text on --app-primary-soft (use --app-primary-soft-ink)', () => {
    const offenders: string[] = [];
    for (const { path, text } of accountingFiles) {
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

  it('no accounting rule puts white / --app-on-primary text on bare --app-primary without --app-primary-ink-bg', () => {
    const offenders: string[] = [];
    for (const { path, text } of accountingFiles) {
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

  it('every accounting box-shadow uses an elevation token or a 0-blur ring (no hard-coded shadows)', () => {
    const ALLOWED_SHADOW_LAYER =
      /^(?:var\(--app-(?:card|raised)-shadow\)|inset 0 1px 0 var\(--app-inset-line\)|(?:inset )?0 0 0 \d+(?:px)? var\(--app-(?:focus-ring|primary)\))$/;
    const offenders: string[] = [];
    for (const { path, text } of accountingFiles) {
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

  it('accounting colour literals match the shrinking allowlist exactly', () => {
    const COLOR_ALLOWLIST: readonly { file: string; value: string; reason: string }[] = [
      {
        file: 'src/app/components/accounting/account-settings/look-section/look-section.scss',
        value: 'conic-gradient(#f56565, #ecc94b, #48bb78, #4299e1, #9f7aea, #f56565)',
        reason: 'rainbow custom-colour picker swatch; no design token represents a hue wheel',
      },
      {
        file: 'src/app/components/accounting/accounting-layout/accounting-layout.scss',
        value: 'rgba(18, 26, 40, 0.45)',
        reason: 'sheet backdrop scrim; styles.scss has no scrim token yet',
      },
      {
        file: 'src/app/components/accounting/entry-detail/entry-detail.scss',
        value: 'rgba(255, 255, 255, 0.55)',
        reason: 'translucent icon tile over user-chosen category colour header; no matching token',
      },
      {
        file: 'src/app/components/accounting/entry-detail/entry-detail.scss',
        value: 'rgba(255, 255, 255, 0.45)',
        reason: 'translucent close button over user-chosen category colour header; no matching token',
      },
      {
        file: 'src/app/components/accounting/sheet.scss',
        value: 'rgba(18, 26, 40, 0.45)',
        reason: 'bottom sheet backdrop scrim; styles.scss has no scrim token yet',
      },
    ];
    const COLOR_LITERAL = /#[0-9a-f]{3,8}\b|(?<![\w-])(?:rgba?|hsla?)\s*\(/i;
    const found: string[] = [];
    for (const { path, text } of accountingFiles) {
      for (const rule of ruleBlocks(text)) {
        for (const m of rule.body.matchAll(/(?<![\w-])[\w-]+\s*:\s*([^;]+)/g)) {
          const value = normalize(m[1]).replace(/\s*!important\s*$/, '');
          if (COLOR_LITERAL.test(value)) {
            found.push(`${path}: ${value}`);
          }
        }
      }
    }
    const expected = COLOR_ALLOWLIST.map((e) => `${e.file}: ${e.value}`).sort();
    expect(found.sort()).toEqual(expected);
    for (const entry of COLOR_ALLOWLIST) expect(entry.reason.length, entry.file).toBeGreaterThan(12);
  });

  it('no accounting rule dims non-disabled text with opacity (non-text and disabled-class exceptions stay on the shrinking allowlist)', () => {
    const OPACITY_ALLOWLIST: readonly { file: string; selector: string; reason: string }[] = [
      {
        file: 'src/app/components/accounting/merge-sheet/merge-sheet.scss',
        selector: '.merge-row--off',
        reason: 'disabled row when selection cap is reached (row checkbox is disabled)',
      },
      {
        file: 'src/app/components/accounting/reports/custom-report.scss',
        selector: '.cr-hatch-line',
        reason: 'SVG hatch stripe over chart bar, not text',
      },
      {
        file: 'src/app/components/accounting/timeline/timeline.scss',
        selector: '.expand-handle',
        reason: 'decorative 36x4 px grab handle, not text',
      },
    ];
    const STATE_SELECTOR = /:disabled\b|\[aria-disabled=['"]true['"]\]|\[aria-busy=['"]true['"]\]|\.disabled\b/;
    const found: string[] = [];
    for (const { path, text } of accountingFiles) {
      for (const rule of ruleBlocks(text)) {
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

  it('calendar-month .cell.outside.sel keeps full-strength ink (not --app-text-muted) with ≥ 4.5:1 on --app-primary-soft', () => {
    const calScss = stripScssComments(src('src/app/components/accounting/calendar-month/calendar-month.scss'));
    const blocks = ruleBlocks(calScss);
    const outsideSel = blocks.find((r) =>
      /(?:^|,)\s*(?:&|\.cell)(?:\.outside\.sel|\.sel\.outside)\s*(?:,|$)/.test(normalize(r.selector)),
    );
    expect(outsideSel, '.cell.outside.sel rule exists in calendar-month.scss').toBeDefined();
    const colorMatch = /(?<![\w-])color\s*:\s*var\((--[\w-]+)(?:\s*,|\))/.exec(outsideSel!.body);
    expect(colorMatch, '.cell.outside.sel sets a token colour').not.toBeNull();
    const inkToken = colorMatch![1];
    expect(inkToken).not.toBe('--app-text-muted');
    expect(inkToken).toBe('--app-primary-soft-ink');

    const outsideSelDay = blocks.find((r) =>
      /(?:^|,)\s*\.cell(?:\.outside\.sel|\.sel\.outside)(?::not\(\.today\))?\s+\.d\s*(?:,|$)/.test(normalize(r.selector)),
    );
    expect(outsideSelDay, '.cell.outside.sel .d rule exists in calendar-month.scss').toBeDefined();
    expect(outsideSelDay!.body, '.cell.outside.sel .d keeps full-strength ink').toMatch(
      /(?<![\w-])color\s*:\s*(?:inherit\b|var\(--app-primary-soft-ink(?:\s*,|\)))/,
    );

    for (const [name, theme] of [
      ['light', light],
      ['dark', dark],
    ] as const) {
      const ink = resolve(theme, theme[inkToken]);
      for (const surface of ['--app-bg', '--app-surface']) {
        const bg = composite(rgba(theme, '--app-primary-soft'), hex(theme, surface));
        expect(ratio(ink, bg), `${name} ${inkToken} on --app-primary-soft over ${surface}`).toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  it('calendar-month .cell.outside shows non-colour state cues (no fill, dashed border, regular day weight) without text opacity', () => {
    const calScss = stripScssComments(src('src/app/components/accounting/calendar-month/calendar-month.scss'));
    const blocks = ruleBlocks(calScss);
    const outside = blocks.find((r) => normalize(r.selector) === '&.outside');
    expect(outside, '&.outside rule exists in calendar-month.scss').toBeDefined();
    expect(outside!.body).toMatch(/(?<![\w-])background\s*:\s*transparent\b/);
    expect(outside!.body).toMatch(/(?<![\w-])border-color\s*:\s*var\(--app-border\)/);
    expect(outside!.body).toMatch(/(?<![\w-])border-style\s*:\s*dashed\b/);
    expect(outside!.body).toMatch(/(?<![\w-])color\s*:\s*var\(--app-text-muted\)/);
    expect(outside!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    const compactFuture = blocks.find((r) => normalize(r.selector) === '&.future:not(.sel):not(.outside)');
    expect(compactFuture, '.compact .cell preserves dashed border on future outside cells').toBeDefined();

    const outsideDay = blocks.find((r) => normalize(r.selector) === '.cell.outside:not(.sel):not(.today) .d');
    expect(outsideDay, '.cell.outside day weight rule exists').toBeDefined();
    expect(outsideDay!.body).toMatch(/(?<![\w-])font-weight\s*:\s*var\(--fw-regular\)/);
    expect(outsideDay!.body).not.toMatch(/(?<![\w-])opacity\s*:/);
  });

  it('accounting-settings .hidden-cat de-emphasises row surface, dashed border, muted name and pin without fading controls', () => {
    const settingsScss = stripScssComments(src('src/app/components/accounting/accounting-settings/accounting-settings.scss'));
    const blocks = ruleBlocks(settingsScss);
    const findRule = (sel: string) => blocks.find((r) => normalize(r.selector) === sel);

    const hiddenRow = findRule('.data-row.hidden-cat');
    expect(hiddenRow, '.data-row.hidden-cat rule exists').toBeDefined();
    expect(hiddenRow!.body).toMatch(/(?<![\w-])background\s*:\s*var\(--app-surface-soft\)/);
    expect(hiddenRow!.body).toMatch(/(?<![\w-])border-bottom-style\s*:\s*dashed\b/);
    expect(hiddenRow!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    const hiddenName = findRule('.hidden-cat .row-name');
    expect(hiddenName, '.hidden-cat .row-name rule exists').toBeDefined();
    expect(hiddenName!.body).toMatch(/(?<![\w-])color\s*:\s*var\(--app-text-muted\)/);
    expect(hiddenName!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    const fadedCatInputs = blocks
      .filter((r) => /\.(?:cat-icon|cat-color)\b/.test(r.selector) && /(?<![\w-])opacity\s*:/.test(r.body))
      .map((r) => normalize(r.selector));
    expect(fadedCatInputs, '.hidden-cat .cat-icon / .cat-color keep full opacity').toEqual([]);

    const hiddenPin = findRule('.data-row.hidden-cat button.cat-pin');
    expect(hiddenPin, '.data-row.hidden-cat button.cat-pin rule exists').toBeDefined();
    expect(hiddenPin!.body).toMatch(/(?<![\w-])border-style\s*:\s*dashed\b/);

    const hiddenPinOn = findRule('.data-row.hidden-cat button.cat-pin.on');
    expect(hiddenPinOn, '.data-row.hidden-cat button.cat-pin.on rule exists').toBeDefined();
    expect(hiddenPinOn!.body).toMatch(/(?<![\w-])background\s*:\s*var\(--app-accent-soft\)/);
    expect(hiddenPinOn!.body).toMatch(/(?<![\w-])color\s*:\s*var\(--app-text-muted\)/);
    expect(hiddenPinOn!.body).not.toContain('--app-primary');
    expect(hiddenPinOn!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    const nameWrap = findRule('.cat-name-wrap');
    expect(nameWrap, '.cat-name-wrap inline group rule exists').toBeDefined();
    expect(nameWrap!.body).toMatch(/(?<![\w-])display\s*:\s*(?:inline-)?flex\b/);
    expect(nameWrap!.body).toMatch(/(?<![\w-])gap\s*:\s*var\(--space-\d+\)/);

    const wrapName = ruleBlocks(block(settingsScss, '.cat-name-wrap')).find((r) => normalize(r.selector) === '.row-name');
    expect(wrapName, '.cat-name-wrap .row-name rule exists').toBeDefined();
    expect(wrapName!.body).toMatch(/(?<![\w-])flex\s*:\s*0\b/);
    expect(wrapName!.body).toMatch(/(?<![\w-])field-sizing\s*:\s*content\b/);
    // About 8 characters when there is room, a 44px tap target, never wider than the group (no overflow without field-sizing).
    expect(nameWrap!.body).toMatch(/(?<![\w-])container-type\s*:\s*inline-size\b/);
    expect(wrapName!.body).toMatch(/(?<![\w-])min-width\s*:\s*min\(\s*8em\s*,\s*100cqi\s*\)/);
    expect(wrapName!.body).toMatch(/(?<![\w-])min-height\s*:\s*44px\b/);
    expect(wrapName!.body).toMatch(/(?<![\w-])max-width\s*:\s*100%/);
    const hiddenWrapName = findRule('.data-row.hidden-cat .cat-name-wrap .row-name');
    expect(hiddenWrapName, 'hidden row name keeps room for the tag').toBeDefined();
    expect(nameWrap!.body).toMatch(/--cat-tag-room\s*:\s*calc\(\s*3\s*\*\s*var\(--fs-micro\)\s*\+\s*14px\s*\+\s*var\(--space-2\)\s*\)/);
    expect(hiddenWrapName!.body).toMatch(/(?<![\w-])max-width\s*:\s*calc\(\s*100cqi\s*-\s*var\(--cat-tag-room\)\s*\)/);
    // Hidden rows do not get the 8-character minimum: the tag follows the name's text directly.
    expect(hiddenWrapName!.body).toMatch(/(?<![\w-])min-width\s*:\s*min\(\s*2ch\s*,\s*calc\(\s*100cqi\s*-\s*var\(--cat-tag-room\)\s*\)\s*\)/);
    expect(hiddenWrapName!.body).not.toMatch(/8em/);

    const hiddenTag = findRule('.pill');
    expect(hiddenTag, 'accounting-settings .pill rule exists for hidden-category tag').toBeDefined();
    expect(hiddenTag!.body).toMatch(/(?<![\w-])background\s*:\s*transparent\b/);
    expect(hiddenTag!.body).toMatch(/(?<![\w-])border\s*:\s*1px solid var\(--app-border\)/);
    expect(hiddenTag!.body).toMatch(/(?<![\w-])color\s*:\s*var\(--app-text-muted\)/);
    expect(hiddenTag!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    const settingsHtml = src('src/app/components/accounting/accounting-settings/accounting-settings.html');
    expect(settingsHtml).toMatch(/class="pill cat-hidden-tag"[^>]*>已隱藏</);

    for (const [name, theme] of [
      ['light', light],
      ['dark', dark],
    ] as const) {
      const bg = composite(rgba(theme, '--app-accent-soft'), hex(theme, '--app-surface-soft'));
      expect(ratio(hex(theme, '--app-text-muted'), bg), `${name} hidden pinned icon contrast ≥ 3:1`).toBeGreaterThanOrEqual(3);
      expect(
        ratio(hex(theme, '--app-text-muted'), hex(theme, '--app-surface-soft')),
        `${name} hidden category tag ink on --app-surface-soft ≥ 4.5:1`,
      ).toBeGreaterThanOrEqual(4.5);
    }
  });

  it('reward-rules and rules-section inactive rows de-emphasise row surface, rate chip and tags without text opacity (no top border on reward-rules)', () => {
    const rrScss = stripScssComments(src('src/app/components/accounting/reward-rules/reward-rules.scss'));
    const rrBlocks = ruleBlocks(rrScss);
    const findRr = (sel: string) => rrBlocks.find((r) => normalize(r.selector) === sel);

    const rrInactive = findRr('&.inactive');
    expect(rrInactive, 'reward-rules &.inactive rule exists').toBeDefined();
    expect(rrInactive!.body).toMatch(/(?<![\w-])background\s*:\s*var\(--app-surface-soft\)/);
    expect(rrInactive!.body).toMatch(/(?<![\w-])border-radius\s*:\s*var\(--radius-sm\)/);
    expect(rrInactive!.body).toMatch(/(?<![\w-])border-top\s*:\s*(?:0|none)\b/);
    expect(rrInactive!.body).not.toMatch(/(?<![\w-])border-top-style\s*:\s*(?!none\b)/);
    expect(rrInactive!.body).not.toMatch(/(?<![\w-])border(?:-(?:bottom|left|right))?\s*:/);
    expect(rrInactive!.body).not.toMatch(/\bdashed\b/);
    expect(rrInactive!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    const rrTitle = findRr('&.inactive .rr-title');
    expect(rrTitle, 'reward-rules &.inactive .rr-title rule exists').toBeDefined();
    expect(rrTitle!.body).toMatch(/(?<![\w-])color\s*:\s*var\(--app-text-muted\)/);
    expect(rrTitle!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    const rrRate = findRr('&.inactive .rr-rate');
    expect(rrRate, 'reward-rules &.inactive .rr-rate rule exists').toBeDefined();
    expect(rrRate!.body).toMatch(/(?<![\w-])background\s*:\s*transparent\b/);
    expect(rrRate!.body).toMatch(/(?<![\w-])border\s*:\s*1px dashed var\(--app-border\)/);
    expect(rrRate!.body).toMatch(/(?<![\w-])color\s*:\s*var\(--app-text-muted\)/);
    expect(rrRate!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    const rrState = findRr('&.inactive .rr-state');
    expect(rrState, 'reward-rules &.inactive .rr-state rule exists').toBeDefined();
    expect(rrState!.body).toMatch(/(?<![\w-])background\s*:\s*transparent\b/);
    expect(rrState!.body).toMatch(/(?<![\w-])border\s*:\s*1px solid var\(--app-border\)/);
    expect(rrState!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    const rsScss = stripScssComments(src('src/app/components/accounting/account-settings/rules-section/rules-section.scss'));
    const rsBlocks = ruleBlocks(rsScss);
    const findRs = (sel: string) => rsBlocks.find((r) => normalize(r.selector) === sel);

    const rsInactive = findRs('.rule-row.inactive:not(.dragging)');
    expect(rsInactive, 'rules-section .rule-row.inactive:not(.dragging) rule exists').toBeDefined();
    expect(rsInactive!.body).toMatch(/(?<![\w-])background\s*:\s*var\(--app-surface-soft\)/);
    expect(rsInactive!.body).toMatch(/(?<![\w-])border-bottom-style\s*:\s*dashed\b/);
    expect(rsInactive!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    const rsLabel = findRs('.rule-row.inactive .rule-label');
    expect(rsLabel, 'rules-section .rule-row.inactive .rule-label rule exists').toBeDefined();
    expect(rsLabel!.body).toMatch(/(?<![\w-])color\s*:\s*var\(--app-text-muted\)/);
    expect(rsLabel!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    const rsRate = findRs('.rule-row.inactive .rule-rate');
    expect(rsRate, 'rules-section .rule-row.inactive .rule-rate rule exists').toBeDefined();
    expect(rsRate!.body).toMatch(/(?<![\w-])background\s*:\s*transparent\b/);
    expect(rsRate!.body).toMatch(/(?<![\w-])border\s*:\s*1px dashed var\(--app-border\)/);
    expect(rsRate!.body).toMatch(/(?<![\w-])color\s*:\s*var\(--app-text-muted\)/);
    expect(rsRate!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    const rsBadge = findRs('.rule-row.inactive .badge');
    expect(rsBadge, 'rules-section .rule-row.inactive .badge rule exists').toBeDefined();
    expect(rsBadge!.body).toMatch(/(?<![\w-])background\s*:\s*transparent\b/);
    expect(rsBadge!.body).toMatch(/(?<![\w-])border\s*:\s*1px solid var\(--app-border\)/);
    expect(rsBadge!.body).not.toMatch(/(?<![\w-])opacity\s*:/);

    for (const [name, theme] of [
      ['light', light],
      ['dark', dark],
    ] as const) {
      const surface = hex(theme, '--app-surface-soft');
      expect(ratio(hex(theme, '--app-danger'), surface), `${name} expired tag ink on --app-surface-soft`).toBeGreaterThanOrEqual(4.5);
      expect(ratio(resolve(theme, theme['--app-primary-soft-ink']), surface), `${name} upcoming tag ink on --app-surface-soft`).toBeGreaterThanOrEqual(4.5);
    }
  });

  it('small segmented controls (phone report tabs, custom report chart-type) use --app-inset-line + border instead of --app-card-shadow', () => {
    const reportsScss = stripScssComments(src('src/app/components/accounting/reports/reports.scss'));
    const phoneTabSelected = ruleBlocks(block(reportsScss, '.rp-tabs')).find(
      (r) => normalize(r.selector) === '&.on' && /(?<![\w-])background\s*:\s*var\(--app-surface\)/.test(r.body),
    );
    expect(phoneTabSelected, 'reports.scss phone .rp-tab.on rule exists').toBeDefined();
    expect(phoneTabSelected!.body).toMatch(/(?<![\w-])border-color\s*:\s*var\(--app-border\)/);
    expect(phoneTabSelected!.body).toMatch(/(?<![\w-])box-shadow\s*:\s*inset 0 1px 0 var\(--app-inset-line\)/);
    expect(phoneTabSelected!.body).not.toContain('--app-card-shadow');
    expect(phoneTabSelected!.body).not.toContain('--app-raised-shadow');

    const customReportScss = stripScssComments(src('src/app/components/accounting/reports/custom-report.scss'));
    const chartSegSelected = ruleBlocks(block(customReportScss, '.cr-chart-seg')).find(
      (r) => normalize(r.selector) === "&[aria-checked='true']",
    );
    expect(chartSegSelected, 'custom-report.scss .cr-chart-seg selected button rule exists').toBeDefined();
    expect(chartSegSelected!.body).toMatch(/(?<![\w-])background\s*:\s*var\(--app-surface\)/);
    expect(chartSegSelected!.body).toMatch(/(?<![\w-])border-color\s*:\s*var\(--app-border\)/);
    expect(chartSegSelected!.body).toMatch(/(?<![\w-])box-shadow\s*:\s*inset 0 1px 0 var\(--app-inset-line\)/);
    expect(chartSegSelected!.body).not.toContain('--app-card-shadow');
    expect(chartSegSelected!.body).not.toContain('--app-raised-shadow');
  });
});
