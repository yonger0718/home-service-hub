import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting } from '@angular/common/http/testing';
import { By } from '@angular/platform-browser';
import { DatePicker } from 'primeng/datepicker';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { CalendarPaneService } from '../components/accounting/calendar-month/calendar-pane.service';
import { CalendarMonthComponent } from '../components/accounting/calendar-month/calendar-month';
import { AccountingOverviewService } from '../components/accounting/month-overview/overview.service';
import { EntryFormComponent } from '../components/accounting/entry-form/entry-form';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PortfolioAccountDetailComponent } from '../components/portfolio/accounts/account-detail';
import { PortfolioAccountsListComponent } from '../components/portfolio/accounts/accounts-list';
import { CashFlowFormComponent } from '../components/portfolio/cash-flow-form/cash-flow-form';
import { PortfolioDashboardComponent } from '../components/portfolio/dashboard/dashboard';
import { PortfolioDividendListComponent } from '../components/portfolio/dividend-list/dividend-list';
import { NetworthChartComponent } from '../components/portfolio/networth-chart/networth-chart';
import { PortfolioRealizedPnlComponent } from '../components/portfolio/realized-pnl/realized-pnl';
import { PortfolioTransactionListComponent } from '../components/portfolio/transaction-list/transaction-list';
import { barsYear, monthlyBars, realizedCards, realizedTotals } from '../components/portfolio/realized-pnl/realized-math';
import { REALIZED_FIXTURE } from '../components/portfolio/realized-pnl/realized-fixture.spec-data';

describe('SPA defaults at 00:30 Taipei', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2027-03-31T16:30:00Z'));
    TestBed.configureTestingModule({ providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter([])] });
  });
  afterEach(() => vi.useRealTimers());

  it('uses April and its first day for the accounting calendar, overview and entry defaults', () => {
    const pane = TestBed.inject(CalendarPaneService);
    const overview = TestBed.inject(AccountingOverviewService);
    expect(pane.month()).toBe('2027-04');
    expect(pane.today()).toBe('2027-04-01');
    expect(overview.month()).toBe('2027-04');
    const calendar = TestBed.createComponent(CalendarMonthComponent).componentInstance;
    expect(calendar.today()).toBe('2027-04-01');
    const entry = TestBed.createComponent(EntryFormComponent).componentInstance;
    expect(entry.entryDate()).toBe('2027-04-01');
    pane.month.set('2027-03');
    pane.clear();
    overview.clear();
    expect(pane.month()).toBe('2027-04');
    expect(overview.month()).toBe('2027-04');
  });

  it('uses the Taipei day for account and cash-flow form defaults', () => {
    const accounts = TestBed.createComponent(PortfolioAccountsListComponent).componentInstance;
    const account = TestBed.createComponent(PortfolioAccountDetailComponent).componentInstance;
    const cashFixture = TestBed.createComponent(CashFlowFormComponent);
    cashFixture.componentRef.setInput('visible', true);
    cashFixture.detectChanges();
    const cash = cashFixture.componentInstance;
    expect(cashFixture.debugElement.query(By.directive(DatePicker)).componentInstance.defaultDate).toEqual(new Date(2027, 3, 1));
    expect(accounts.createForm.getRawValue().opening_date).toBe('2027-04-01');
    expect(account.editForm.getRawValue().opening_date).toBe('2027-04-01');
    expect(account.transactionForm.getRawValue().txn_date).toBe('2027-04-01');
    const selected = cash.form.getRawValue().date;
    expect([selected.getFullYear(), selected.getMonth() + 1, selected.getDate()]).toEqual([2027, 4, 1]);
    expect(account['balanceRange']('All').date_to).toBe('2027-04-01');
    expect(account['balanceRange']('1M')).toEqual({ date_from: '2027-03-02', date_to: '2027-04-01' });
  });

  it('anchors every portfolio range to the Taipei day', () => {
    const dashboard = TestBed.createComponent(PortfolioDashboardComponent).componentInstance;
    expect(dashboard['rangeQuery']('1M').from).toBe('2027-03-01');
    expect(dashboard['rangeQuery']('3M').from).toBe('2027-01-01');
    expect(dashboard['rangeQuery']('YTD').from).toBe('2027-01-01');
    expect(dashboard['rangeQuery']('1Y').from).toBe('2026-04-01');
    expect(dashboard['rangeQuery']('5Y').from).toBe('2022-04-01');
    const networth = TestBed.createComponent(NetworthChartComponent).componentInstance;
    expect(networth['getDateRange']('1M')).toEqual({ from: '2027-03-02', to: '2027-04-01' });
    expect(networth['getDateRange']('All')).toEqual({});
  });

  it('opens every empty calendar on the Taipei day', () => {
    const components = [
      TestBed.createComponent(PortfolioAccountsListComponent).componentInstance,
      TestBed.createComponent(PortfolioAccountDetailComponent).componentInstance,
      TestBed.createComponent(CashFlowFormComponent).componentInstance,
      TestBed.createComponent(PortfolioTransactionListComponent).componentInstance,
      TestBed.createComponent(PortfolioDividendListComponent).componentInstance,
      TestBed.createComponent(PortfolioRealizedPnlComponent).componentInstance,
    ];
    for (const component of components) {
      const date = component.defaultCalendarDate;
      expect([date.getFullYear(), date.getMonth() + 1, date.getDate()]).toEqual([2027, 4, 1]);
    }
  });

  it('uses April for realized totals, future months and card labels', () => {
    const now = new Date();
    const rows = [
      { ...REALIZED_FIXTURE[0], trade_date: '2027-03-31', realized_pnl: '19' },
      { ...REALIZED_FIXTURE[0], trade_date: '2027-04-01', realized_pnl: '37' },
    ];
    const totals = realizedTotals(rows, now);
    expect(totals.month).toBe(37);
    expect(totals.monthCount).toBe(1);
    expect(monthlyBars(rows, 2027, now).filter(bar => bar.future).map(bar => bar.month)).toEqual([5, 6, 7, 8, 9, 10, 11, 12]);
    expect(realizedCards(totals, 56, '', now)[1].label).toBe('本月（4 月）');
    vi.setSystemTime(new Date('2027-12-31T16:30:00Z'));
    expect(barsYear({}, new Date())).toBe(2028);
    expect(TestBed.createComponent(PortfolioRealizedPnlComponent).componentInstance.yearPresetOptions[1].value).toBe(2027);
  });
});
