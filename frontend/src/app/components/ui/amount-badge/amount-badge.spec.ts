import { Component } from '@angular/core';
import { TestBed } from '@angular/core/testing';

import { AmountBadgeComponent } from './amount-badge';

@Component({
  imports: [AmountBadgeComponent],
  template: `<app-amount-badge [value]="value"></app-amount-badge>`,
})
class HostComponent {
  value: number | null = 120000;
}

function render(value: number | null): HTMLElement {
  const fixture = TestBed.createComponent(HostComponent);
  fixture.componentInstance.value = value;
  fixture.detectChanges();
  return fixture.nativeElement.querySelector('.pct-badge') as HTMLElement;
}

describe('AmountBadgeComponent', () => {
  it('renders a signed gain', () => {
    const badge = render(120000);
    expect(badge.textContent?.trim()).toBe('+$120,000');
    expect(badge.classList.contains('down')).toBe(false);
    expect(badge.classList.contains('neutral')).toBe(false);
  });

  it('marks a loss as down', () => {
    const badge = render(-5000);
    expect(badge.textContent?.trim()).toBe('−$5,000');
    expect(badge.classList.contains('down')).toBe(true);
  });

  it('shows zero as neutral', () => {
    const badge = render(0);
    expect(badge.textContent?.trim()).toBe('$0');
    expect(badge.classList.contains('neutral')).toBe(true);
  });

  it.each([0.4, -0.4])('shows %s, which rounds to $0, as an unsigned neutral $0', value => {
    const badge = render(value);
    expect(badge.textContent?.trim()).toBe('$0');
    expect(badge.classList.contains('neutral')).toBe(true);
    expect(badge.classList.contains('down')).toBe(false);
  });

  it('shows null as 「—」 neutral', () => {
    const badge = render(null);
    expect(badge.textContent?.trim()).toBe('—');
    expect(badge.classList.contains('neutral')).toBe(true);
  });
});
