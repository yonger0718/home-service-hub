/// <reference types="node" />
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { describe, expect, it } from 'vitest';

const SRC = join(process.cwd(), 'src');
const REDUCED = '@media (prefers-reduced-motion: reduce)';
/** What the global rule sets, each `!important` (design D1). */
const FLOOR = [
  'animation-duration: 0.01ms',
  'animation-iteration-count: 1',
  'transition-duration: 0.01ms',
  'scroll-behavior: auto',
];
/** The elements of PrimeNG's progress spinner that carry its animations; the floor leaves them running. */
const SPINNER_PARTS = ['.p-progressspinner-spin', '.p-progressspinner-circle'];

function walk(dir: string, keep: (name: string) => boolean): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = join(dir, e.name);
    if (e.isDirectory()) return walk(p, keep);
    return keep(e.name) ? [p] : [];
  });
}

/** Stylesheets, plus templates and components (inline `styles` and `style` attributes). */
const styleSources = (): string[] =>
  walk(SRC, (n) => /\.(scss|css|html)$/.test(n) || (n.endsWith('.ts') && !n.endsWith('.spec.ts')));

/** The text with every block comment blanked out, line breaks kept so offsets still give line numbers. */
const withoutComments = (text: string): string => text.replace(/\/\*[\s\S]*?\*\//g, (c) => c.replace(/[^\n]/g, ' '));

/**
 * A word of a transition shorthand that is a time, an easing or a behaviour, not a property name. `var()` counts as
 * one: the duration and easing tokens (`var(--dur-fast)`, `var(--ease-ios)`) are written that way, and no stylesheet
 * keeps a property name in a custom property.
 */
const TIMING_WORD = /^(-?[\d.]+m?s|ease(-in|-out|-in-out)?|linear(\(\))?|step-(start|end)|cubic-bezier\(\)|steps\(\)|var\(\)|normal|allow-discrete)$/;

const lineAt = (text: string, index: number): number => text.slice(0, index).split('\n').length;

/**
 * 1-based lines of every `transition` / `transition-property` declaration that covers all properties: it says `all`,
 * or one of its parts names no property (`transition: 0.2s ease` means `all`).
 */
function transitionAllLines(source: string): number[] {
  const text = withoutComments(source);
  const out: number[] = [];
  for (const m of text.matchAll(/(?<![\w-])(?:-webkit-)?(transition(?:-property)?)\s*:\s*([^;{}]+)/gi)) {
    // Commas inside cubic-bezier() / steps() / var() do not separate parts; innermost brackets first, so a nested
    // fallback (`var(--ease, cubic-bezier(…))`) empties too.
    let value = m[2];
    for (let prev = ''; prev !== value; ) {
      prev = value;
      value = value.replace(/\([^()]*\)/g, '\u0001');
    }
    const parts = value.replace(/\u0001/g, '()').split(',');
    const all = parts.some((part) => {
      const words = part.trim().toLowerCase().split(/\s+/);
      if (words.includes('all')) return true;
      // A shorthand part made only of times, easings, behaviours and `var()` words names no property
      // (`0.2s var(--ease-ios)` means `all`; `0.2s color` names one).
      return m[1].toLowerCase() === 'transition' && words.every((word) => TIMING_WORD.test(word));
    });
    if (all) out.push(lineAt(text, m.index));
  }
  return out;
}

/** The body of every `prefers-reduced-motion: reduce` block in `source` (comments removed). */
function reducedBlocks(source: string): string[] {
  const text = withoutComments(source);
  const out: string[] = [];
  for (let at = text.indexOf(REDUCED); at !== -1; at = text.indexOf(REDUCED, at + 1)) {
    const open = text.indexOf('{', at);
    let depth = 1;
    let i = open + 1;
    for (; i < text.length && depth > 0; i++) {
      if (text[i] === '{') depth++;
      else if (text[i] === '}') depth--;
    }
    out.push(text.slice(open + 1, i - 1));
  }
  return out;
}

/** The selector of the rule in `block` that holds every declaration of the floor, or null. */
function floorSelector(block: string): string | null {
  for (const m of block.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const body = m[2].replace(/\s+/g, ' ');
    if (FLOOR.every((d) => body.includes(`${d} !important`))) return m[1].replace(/\s+/g, ' ').trim();
  }
  return null;
}

const HIDES = /(display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(\.0+)?\s*(;|!|$))/;

describe('reduced motion (polish-frontend-foundations)', () => {
  const styles = readFileSync(join(SRC, 'styles.scss'), 'utf8');

  it('recognises a declaration that transitions every property', () => {
    const flagged = [
      'a { transition: all 0.2s; }',
      'a { transition: opacity 0.2s, all 0.3s ease; }',
      'a { transition: 0.2s ease; }',
      'a { transition: .2s; }',
      'a { transition: color 0.2s, cubic-bezier(0.4, 0, 0.2, 1) 0.2s; }',
      'a { transition: 0.2s var(--ease-ios); }',
      'a { transition: var(--dur-fast) var(--ease-ios); }',
      'a { transition: var(--dur-fast); }',
      'a { transition: color var(--dur-fast) var(--ease-ios), var(--dur-base) var(--ease-standard); }',
      'a { transition: var(--dur-fast, 0.2s) ease; }',
      'a { transition: var(--dur-fast) var(--ease-ios, cubic-bezier(0.2, 0.8, 0.2, 1)); }',
      'a { transition-property: all; }',
      'a { transition: ALL 0.2s; }',
      'a { -webkit-transition: all 0.2s; }',
      'a {\n  transition:\n    color 0.2s,\n    all 0.2s;\n}',
    ];
    for (const css of flagged) expect(transitionAllLines(css).length, css).toBe(1);
    const fine = [
      'a { transition: none; }',
      'a { transition: color 0.2s; }',
      'a { transition: 0.2s color; }',
      'a { transition: color var(--dur-fast) var(--ease-ios); }',
      'a { transition: var(--dur-fast) var(--ease-ios) opacity; }',
      'a { transition: width var(--dur-base) var(--ease-standard), opacity 0.2s; }',
      'a { transition-duration: var(--dur-fast); transition-timing-function: var(--ease-ios); }',
      'a { transition: color 0.2s cubic-bezier(0.4, 0, 0.2, 1), transform var(--dur-fast) var(--ease-ios); }',
      'a {\n  transition:\n    border-color 0.25s var(--ease-standard),\n    transform 0.25s var(--ease-standard);\n}',
      'a { transition-property: opacity, transform; transition-duration: 0.2s; }',
      'a { view-transition-name: hub-sidebar; }',
      '/* transition: all 0.2s; */ a { color: red; }',
    ];
    for (const css of fine) expect(transitionAllLines(css), css).toEqual([]);
  });

  // Walks every stylesheet, template and component; under a full parallel run that can pass vitest's 5 s default.
  it('nothing under src/ declares transition: all', { timeout: 30_000 }, () => {
    const offenders = styleSources().flatMap((file) =>
      transitionAllLines(readFileSync(file, 'utf8')).map((n) => `${relative(process.cwd(), file)}:${n}`),
    );
    expect(offenders).toEqual([]);
  });

  it('styles.scss carries the global rule for every element and its pseudo-elements', () => {
    const selectors = reducedBlocks(styles).map(floorSelector).filter((s): s is string => s !== null);
    expect(selectors.length).toBe(1);
    const parts = selectors[0].split(',').map((s) => s.trim());
    expect(parts.filter((s) => s.startsWith('*')).length).toBe(parts.length);
    expect(parts).toContain('*::before');
    expect(parts).toContain('*::after');
    // The first part is every element, less the exceptions checked below.
    expect(parts[0].replace(/:not\([^)]*\)/g, '')).toBe('*');
  });

  it('the global rule also ends route view transitions, in a rule of its own', () => {
    const block = reducedBlocks(styles).find((b) => floorSelector(b) !== null) ?? '';
    const rule = /([^{}]*::view-transition-[^{}]*)\{([^{}]*)\}/.exec(block);
    expect(rule).not.toBeNull();
    const selectors = rule![1].split(',').map((s) => s.trim());
    expect(selectors.sort()).toEqual(['::view-transition-group(*)', '::view-transition-new(*)', '::view-transition-old(*)']);
    expect(rule![2].replace(/\s+/g, ' ')).toContain('animation-duration: 0.01ms !important');
  });

  describe('loading indicators stay perceivable', () => {
    it('the progress spinner is left out of the global rule, and nothing else is', () => {
      const selector = reducedBlocks(styles).map(floorSelector).find((s) => s !== null) ?? '';
      const excluded = [...selector.matchAll(/:not\(([^)]*)\)/g)].flatMap((m) => m[1].split(',').map((s) => s.trim()));
      expect(excluded.sort()).toEqual([...SPINNER_PARTS].sort());
    });

    it('the skeleton stops its shimmer and keeps its blocks', () => {
      const skeleton = readFileSync(join(SRC, 'app/components/accounting/skeleton/skeleton.scss'), 'utf8');
      const blocks = reducedBlocks(skeleton);
      expect(blocks.length).toBe(1);
      expect(blocks[0]).toMatch(/\.skel-ico,\s*\.skel-line\s*\{\s*animation:\s*none;\s*\}/);
    });

    it('the busy spinners are icon glyphs, whole when they stand still', () => {
      const btn = readFileSync(join(SRC, 'app/components/ui/btn/btn.ts'), 'utf8');
      const busy = readFileSync(join(SRC, 'app/components/ui/busy/busy-button.directive.ts'), 'utf8');
      expect(btn).toMatch(/class="pi pi-spinner pi-spin btn-spinner"/);
      expect(busy).toMatch(/'pi pi-spinner pi-spin hh-busy-spinner'/);
    });

    it('no reduced-motion rule of the indicators or of styles.scss hides anything', () => {
      const files = ['styles.scss', 'app/components/accounting/skeleton/skeleton.scss', 'app/components/ui/btn/btn.scss'];
      for (const file of files) {
        for (const block of reducedBlocks(readFileSync(join(SRC, file), 'utf8'))) expect(block, file).not.toMatch(HIDES);
      }
    });
  });
});
