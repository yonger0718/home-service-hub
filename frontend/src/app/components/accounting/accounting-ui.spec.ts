import { describe, expect, it } from 'vitest';

import {
  KIND_PILLS,
  NO_ENTER_SAVE_TAGS,
  FOCUSABLE_SELECTOR, focusables, trapFocus,
  accountLabel,
  colorOf,
  contrastRatio,
  textOn,
  fxConversionLine,
  fxLine,
  iconOf,
  isHandledKey,
  pad,
  shiftMonth,
} from './accounting-ui';
import { makeEntry } from './testing/fixtures';

describe('accounting-ui', () => {
  it('falls back to the default icon table and the neutral colour', () => {
    expect(iconOf(makeEntry({ category_icon: '🍜' }))).toBe('🍜');
    const plain = makeEntry({ category_icon: null, category_color: null, category: null, kind: 'expense' });
    expect(iconOf(plain)).not.toBe('🧾');
    expect(colorOf(plain)).toBe('var(--app-surface-soft)');
    expect(iconOf({ icon: null, color: null, mainName: null, kind: 'receivable' })).toBe(
      iconOf(makeEntry({ category_icon: null, category: null, kind: 'receivable' })),
    );
  });

  it('writes FX lines only for a foreign entry and leaves an unknown rate out', () => {
    const yen = { amount: '-1166.0000', currency: 'TWD', original_amount: '-5390.0000', original_currency: 'JPY', fx_rate: '0.2163000000' };
    expect(fxLine(yen)).toBe('¥5,390 @ 0.2163');
    expect(fxConversionLine(yen)).toBe('¥5,390 × 0.2163 = $1,166');
    expect(fxLine({ ...yen, fx_rate: null })).toBe('¥5,390');
    expect(fxConversionLine({ ...yen, fx_rate: null })).toBe('¥5,390 = $1,166');
    expect(fxLine({ ...yen, original_currency: 'TWD' })).toBeNull();
    expect(fxLine({ ...yen, original_amount: null, original_currency: null })).toBeNull();
  });

  it('keeps 退款 neutral and 回饋 in the reward tone', () => {
    expect(KIND_PILLS.refund).toEqual({ label: '退款', tone: '' });
    expect(KIND_PILLS.reward?.tone).toBe('rw');
  });

  it('pads, shifts months across years and labels archived accounts', () => {
    expect(pad(3)).toBe('03');
    expect(shiftMonth(2026, 1, -1)).toEqual([2025, 12]);
    expect(shiftMonth(2026, 12, 1)).toEqual([2027, 1]);
    expect(accountLabel({ name: '舊卡', is_archived: true })).toBe('舊卡（已封存）');
    expect(accountLabel({ name: '錢包', is_archived: false })).toBe('錢包');
  });

  it('treats handled keys and IME commits as not ours, and never saves on ⏎ from a select or link', () => {
    const handled = new KeyboardEvent('keydown', { key: 'Enter', cancelable: true });
    handled.preventDefault();
    expect(isHandledKey(handled)).toBe(true);
    expect(isHandledKey(new KeyboardEvent('keydown', { key: 'Enter', isComposing: true }))).toBe(true);
    expect(isHandledKey(new KeyboardEvent('keydown', { key: 'Enter', keyCode: 229 } as KeyboardEventInit))).toBe(true);
    expect(isHandledKey(new KeyboardEvent('keydown', { key: 'Enter' }))).toBe(false);
    expect([...NO_ENTER_SAVE_TAGS].sort()).toEqual(['A', 'BUTTON', 'SELECT', 'SUMMARY', 'TEXTAREA']);
  });
  it('picks the readable header text for a category colour (WCAG contrast)', () => {
    expect(contrastRatio('#d4823b', '#1d1c1a')).toBeCloseTo(5.72, 2);
    expect(contrastRatio('#d4823b', '#ffffff')).toBeCloseTo(2.98, 2);
    expect(textOn('#d4823b')).toBe('#1d1c1a');
    expect(textOn('#2b2d42')).toBe('#ffffff');
    expect(textOn('#fff')).toBe('#1d1c1a');
    expect(textOn(null)).toBeNull();
    expect(textOn('var(--app-surface-soft)')).toBeNull();
  });

  describe('trapFocus', () => {
    function build(): { box: HTMLElement; first: HTMLButtonElement; middle: HTMLInputElement; last: HTMLButtonElement } {
      const box = document.createElement('div');
      box.innerHTML = `
        <button class="first">a</button>
        <button disabled>skip</button>
        <input class="middle" />
        <div tabindex="-1">skip</div>
        <span inert><button>skip</button></span>
        <button class="last">b</button>`;
      document.body.appendChild(box);
      return {
        box,
        first: box.querySelector('.first')!,
        middle: box.querySelector('.middle')!,
        last: box.querySelector('.last')!,
      };
    }

    const tab = (shiftKey = false) => new KeyboardEvent('keydown', { key: 'Tab', shiftKey, cancelable: true });

    it('lists only reachable focusables', () => {
      const { box, first, middle, last } = build();
      expect(FOCUSABLE_SELECTOR).toContain('button:not([disabled])');
      expect(focusables(box)).toEqual([first, middle, last]);
      box.remove();
    });

    it('excludes CSS-hidden ancestors and inherited invisible controls, while honoring visible overrides', () => {
      const { box, first, middle, last } = build();
      const styles = document.createElement('style');
      styles.textContent = `.focus-test-none { display: none; }
        .focus-test-invisible { visibility: hidden; }
        .focus-test-collapse { visibility: collapse; }
        .focus-test-visible { visibility: visible; }`;
      document.head.appendChild(styles);
      const extra = document.createElement('div');
      extra.innerHTML = `<div class="focus-test-none"><button>CSS hidden descendant</button></div>
        <button hidden>HTML hidden</button><div hidden><input /></div>
        <div class="focus-test-collapse"><button>collapsed descendant</button></div>
        <div class="focus-test-invisible"><button>invisible descendant</button>
          <button class="focus-test-visible">visible override</button></div>`;
      box.appendChild(extra);
      try {
        expect(focusables(box)).toEqual([first, middle, last, extra.querySelector('.focus-test-visible')]);
      } finally { box.remove(); styles.remove(); }
    });

    it('wraps at the last visible control when the final DOM control has a display:none ancestor', () => {
      const { box, first, last } = build();
      const hidden = document.createElement('div');
      hidden.style.display = 'none'; hidden.innerHTML = '<button>hidden final control</button>';
      box.appendChild(hidden);
      try {
        last.focus();
        const forward = tab();
        expect(trapFocus(box, forward)).toBe(true);
        expect(forward.defaultPrevented).toBe(true);
        expect(document.activeElement).toBe(first);
        const back = tab(true);
        expect(trapFocus(box, back)).toBe(true);
        expect(document.activeElement).toBe(last);
      } finally { box.remove(); }
    });

    it('wraps Tab from the last to the first and Shift+Tab from the first to the last', () => {
      const { box, first, middle, last } = build();
      last.focus();
      const forward = tab();
      expect(trapFocus(box, forward)).toBe(true);
      expect(forward.defaultPrevented).toBe(true);
      expect(document.activeElement).toBe(first);

      const back = tab(true);
      expect(trapFocus(box, back)).toBe(true);
      expect(document.activeElement).toBe(last);

      middle.focus();
      const inner = tab();
      expect(trapFocus(box, inner)).toBe(false);
      expect(inner.defaultPrevented).toBe(false);
      box.remove();
    });

    it('pulls focus back in from outside, ignores other keys and handled events, and holds an empty container', () => {
      const { box, first } = build();
      const outside = document.createElement('button');
      document.body.appendChild(outside);
      outside.focus();
      expect(trapFocus(box, tab())).toBe(true);
      expect(document.activeElement).toBe(first);

      expect(trapFocus(box, new KeyboardEvent('keydown', { key: 'Enter', cancelable: true }))).toBe(false);
      const handled = tab();
      handled.preventDefault();
      expect(trapFocus(box, handled)).toBe(false);

      const empty = document.createElement('div');
      empty.tabIndex = -1;
      document.body.appendChild(empty);
      const held = tab();
      expect(trapFocus(empty, held)).toBe(true);
      expect(document.activeElement).toBe(empty);
      [box, outside, empty].forEach(node => node.remove());
    });

    it('wraps Shift+Tab from the checked radio when a named radio group is the first tab stop', () => {
      const box = document.createElement('div');
      box.innerHTML = `
        <input type="radio" name="pick" value="1" />
        <input type="radio" name="pick" value="2" checked />
        <input type="radio" name="pick" value="3" />
        <button class="last">ok</button>`;
      document.body.appendChild(box);
      try {
        const radios = Array.from(box.querySelectorAll<HTMLInputElement>('input[type="radio"]'));
        const last = box.querySelector<HTMLButtonElement>('.last')!;
        radios[1].focus();
        const back = tab(true);
        expect(trapFocus(box, back)).toBe(true);
        expect(back.defaultPrevented).toBe(true);
        expect(document.activeElement).toBe(last);
      } finally { box.remove(); }
    });

    it('wraps Tab from the checked radio when a named radio group is the last tab stop', () => {
      const box = document.createElement('div');
      box.innerHTML = `
        <button class="first">cancel</button>
        <input type="radio" name="pick" value="1" />
        <input type="radio" name="pick" value="2" checked />
        <input type="radio" name="pick" value="3" />`;
      document.body.appendChild(box);
      try {
        const first = box.querySelector<HTMLButtonElement>('.first')!;
        const radios = Array.from(box.querySelectorAll<HTMLInputElement>('input[type="radio"]'));
        radios[1].focus();
        const forward = tab();
        expect(trapFocus(box, forward)).toBe(true);
        expect(forward.defaultPrevented).toBe(true);
        expect(document.activeElement).toBe(first);
      } finally { box.remove(); }
    });

    it('uses the first radio as the forward boundary and the last radio as the backward boundary when none is checked', () => {
      const boxFirst = document.createElement('div');
      boxFirst.innerHTML = `
        <input type="radio" name="g1" value="1" />
        <input type="radio" name="g1" value="2" />
        <input type="radio" name="g1" value="3" />
        <button class="last">ok</button>`;
      const boxLast = document.createElement('div');
      boxLast.innerHTML = `
        <button class="first">cancel</button>
        <input type="radio" name="g2" value="1" />
        <input type="radio" name="g2" value="2" />
        <input type="radio" name="g2" value="3" />`;
      document.body.append(boxFirst, boxLast);
      try {
        const rFirst = Array.from(boxFirst.querySelectorAll<HTMLInputElement>('input[type="radio"]'));
        const lastBtn = boxFirst.querySelector<HTMLButtonElement>('.last')!;
        // Forward Tab from last wraps to the first radio; Shift+Tab from the first radio wraps to last.
        lastBtn.focus();
        expect(trapFocus(boxFirst, tab())).toBe(true);
        expect(document.activeElement).toBe(rFirst[0]);
        expect(trapFocus(boxFirst, tab(true))).toBe(true);
        expect(document.activeElement).toBe(lastBtn);

        const firstBtn = boxLast.querySelector<HTMLButtonElement>('.first')!;
        const rLast = Array.from(boxLast.querySelectorAll<HTMLInputElement>('input[type="radio"]'));
        // Shift+Tab from first wraps to the last radio; Tab from the last radio wraps to first.
        firstBtn.focus();
        expect(trapFocus(boxLast, tab(true))).toBe(true);
        expect(document.activeElement).toBe(rLast[2]);
        expect(trapFocus(boxLast, tab())).toBe(true);
        expect(document.activeElement).toBe(firstBtn);
      } finally {
        boxFirst.remove();
        boxLast.remove();
      }
    });

    it('counts two radio groups with different names as two stops', () => {
      const box = document.createElement('div');
      box.innerHTML = `
        <input type="radio" name="alpha" value="1" />
        <input type="radio" name="alpha" value="2" checked />
        <input type="radio" name="beta" value="1" />
        <input type="radio" name="beta" value="2" checked />`;
      document.body.appendChild(box);
      try {
        const alpha = Array.from(box.querySelectorAll<HTMLInputElement>('input[name="alpha"]'));
        const beta = Array.from(box.querySelectorAll<HTMLInputElement>('input[name="beta"]'));

        // Tab from group alpha is not at the end (group beta follows).
        alpha[1].focus();
        const innerForward = tab();
        expect(trapFocus(box, innerForward)).toBe(false);
        expect(innerForward.defaultPrevented).toBe(false);

        // Shift+Tab from group alpha wraps to group beta's checked radio.
        const back = tab(true);
        expect(trapFocus(box, back)).toBe(true);
        expect(back.defaultPrevented).toBe(true);
        expect(document.activeElement).toBe(beta[1]);

        // Shift+Tab from group beta is not at the start (group alpha precedes it).
        const innerBack = tab(true);
        expect(trapFocus(box, innerBack)).toBe(false);
        expect(innerBack.defaultPrevented).toBe(false);

        // Tab from group beta wraps to group alpha's checked radio.
        const forward = tab();
        expect(trapFocus(box, forward)).toBe(true);
        expect(forward.defaultPrevented).toBe(true);
        expect(document.activeElement).toBe(alpha[1]);
      } finally { box.remove(); }
    });

    it('an unchecked group after a checked one is its own stop: its last radio is the forward boundary', () => {
      const box = document.createElement('div');
      box.innerHTML = `
        <button class="first">cancel</button>
        <input type="radio" name="alpha" value="1" checked />
        <input type="radio" name="alpha" value="2" />
        <input type="radio" name="beta" value="1" />
        <input type="radio" name="beta" value="2" />`;
      document.body.appendChild(box);
      try {
        const first = box.querySelector<HTMLButtonElement>('.first')!;
        const beta = Array.from(box.querySelectorAll<HTMLInputElement>('input[name="beta"]'));
        beta[1].focus();
        const forward = tab();
        expect(trapFocus(box, forward)).toBe(true);
        expect(forward.defaultPrevented).toBe(true);
        expect(document.activeElement).toBe(first);

        // and backward from the first stop the wrap lands on that same radio, not on the checked one of the other group
        first.focus();
        const back = tab(true);
        expect(trapFocus(box, back)).toBe(true);
        expect(document.activeElement).toBe(beta[1]);
      } finally { box.remove(); }
    });

    it('every radio of an unchecked boundary group is at the boundary (browsers differ on which one takes focus)', () => {
      const box = document.createElement('div');
      box.innerHTML = `
        <input type="radio" name="head" value="1" />
        <input type="radio" name="head" value="2" />
        <button class="middle">middle</button>
        <input type="radio" name="tail" value="1" />
        <input type="radio" name="tail" value="2" />`;
      document.body.appendChild(box);
      try {
        const head = Array.from(box.querySelectorAll<HTMLInputElement>('input[name="head"]'));
        const tailGroup = Array.from(box.querySelectorAll<HTMLInputElement>('input[name="tail"]'));

        // forward from the FIRST radio of the last group: the browser leaves the group, so the trap wraps
        tailGroup[0].focus();
        const forward = tab();
        expect(trapFocus(box, forward)).toBe(true);
        expect(forward.defaultPrevented).toBe(true);
        expect(document.activeElement).toBe(head[0]);

        // backward from the LAST radio of the first group: the same, the other way
        head[1].focus();
        const back = tab(true);
        expect(trapFocus(box, back)).toBe(true);
        expect(back.defaultPrevented).toBe(true);
        expect(document.activeElement).toBe(tailGroup[1]);

        // a Tab between the groups is still the browser's
        box.querySelector<HTMLButtonElement>('.middle')!.focus();
        const inner = tab();
        expect(trapFocus(box, inner)).toBe(false);
        expect(inner.defaultPrevented).toBe(false);
      } finally { box.remove(); }
    });
  });

});
