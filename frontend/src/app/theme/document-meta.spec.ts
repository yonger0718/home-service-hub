/// <reference types="node" />
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

import { THEME_COLOR_DARK, THEME_COLOR_LIGHT } from '../services/appearance.service';

const read = (path: string): string => readFileSync(join(process.cwd(), path), 'utf8');

const html = read('src/index.html');
const styles = read('src/styles.scss');
const manifest = JSON.parse(read('public/manifest.json')) as {
  theme_color: string;
  background_color: string;
  start_url: string;
  scope: string;
  shortcuts: Array<{ url: string }>;
};

/** Body of the top-level rule whose selector is exactly `selector` (up to its closing brace in column 0). */
function topLevelBlock(scss: string, selector: string): string {
  const open = `\n${selector} {\n`;
  const start = scss.indexOf(open);
  if (start === -1) throw new Error(`no top-level "${selector}" rule in styles.scss`);
  const end = scss.indexOf('\n}', start);
  return scss.slice(start + open.length, end);
}

/** `--app-bg` as declared in the light (`:root`) or dark (`.app-dark-mode`) token block. */
function appBg(theme: 'light' | 'dark'): string {
  const block = topLevelBlock(styles, theme === 'light' ? ':root' : '.app-dark-mode');
  const match = /^\s*--app-bg:\s*(#[0-9a-fA-F]{6})\s*;/m.exec(block);
  if (!match) throw new Error(`no --app-bg hex colour in the ${theme} token block`);
  return match[1];
}

/** The families of `--font-sans`, in order, without quotes. */
function fontSans(): string[] {
  const match = /--font-sans:\s*([^;]+);/.exec(styles);
  if (!match) throw new Error('no --font-sans in styles.scss');
  return match[1].split(',').map((family) => family.trim().replace(/^"(.*)"$/, '$1'));
}

describe('document metadata (polish-frontend-foundations)', () => {
  it('index.html declares Traditional Chinese and the app title', () => {
    expect(html).toMatch(/<html lang="zh-Hant">/);
    expect(/<title>([^<]*)<\/title>/.exec(html)?.[1]).toBe('HomeHub');
  });

  it('reads two different --app-bg values from styles.scss', () => {
    expect(appBg('light')).not.toBe(appBg('dark'));
  });

  it('the theme-color meta starts as the light --app-bg', () => {
    expect(/<meta name="theme-color" content="([^"]*)">/.exec(html)?.[1]).toBe(appBg('light'));
  });

  it('the pre-paint script picks the --app-bg of the resolved theme', () => {
    const pick = /dark \? '(#[0-9a-fA-F]{6})' : '(#[0-9a-fA-F]{6})'/.exec(html);
    expect(pick?.[1]).toBe(appBg('dark'));
    expect(pick?.[2]).toBe(appBg('light'));
  });

  it('AppearanceService holds the same two values', () => {
    expect(THEME_COLOR_LIGHT).toBe(appBg('light'));
    expect(THEME_COLOR_DARK).toBe(appBg('dark'));
  });

  it('the manifest colours are the light --app-bg', () => {
    expect(manifest.theme_color).toBe(appBg('light'));
    expect(manifest.background_color).toBe(appBg('light'));
  });

  it('the manifest starts and scopes the app under the base href', () => {
    expect(html).toMatch(/<base href="\/hub\/">/);
    expect(html).toMatch(/<link rel="manifest" href="manifest\.json">/);
    expect(manifest.start_url).toBe('./');
    expect(manifest.scope).toBe('./');
    for (const shortcut of manifest.shortcuts) expect(shortcut.url, shortcut.url).not.toMatch(/^([a-z]+:)?\/|(^|\/)\.\.(\/|$)/i);
  });

  it('--font-sans names the Traditional Chinese faces after Roboto and before sans-serif', () => {
    const families = fontSans();
    const at = (family: string): number => {
      const index = families.indexOf(family);
      expect(index, family).toBeGreaterThan(-1);
      return index;
    };
    const chinese = ['PingFang TC', 'Noto Sans TC', 'Microsoft JhengHei'].map(at);
    expect(Math.min(...chinese)).toBeGreaterThan(at('Roboto'));
    expect(Math.max(...chinese)).toBeLessThan(at('sans-serif'));
    expect(families.slice(0, 4)).toEqual(['-apple-system', 'BlinkMacSystemFont', 'Segoe UI', 'Roboto']);
  });
});
