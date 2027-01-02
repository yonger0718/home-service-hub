import { todayTaipeiForPicker } from '../../../utils/taipei-date';
import { ChangeDetectionStrategy, Component, EventEmitter, Input, Output, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormBuilder, ReactiveFormsModule, Validators } from '@angular/forms';
import { ButtonModule } from 'primeng/button';
import { BusyButtonDirective } from '../../ui/busy/busy-button.directive';
import { DatePickerModule } from 'primeng/datepicker';
import { DialogModule } from 'primeng/dialog';
import { InputNumberModule } from 'primeng/inputnumber';
import { InputTextModule } from 'primeng/inputtext';
import { SelectModule } from 'primeng/select';

import {
  BROKER_LABELS,
  Broker,
  BrokerCashBalance,
  BrokerCashFlow,
  BrokerCashFlowType,
  CASH_FLOW_TYPE_LABELS,
} from '../../../models/portfolio.model';
import { PortfolioService } from '../../../services/portfolio.service';
import { injectToasts, toastText } from '../../../services/toast.service';
import { guardedRetry } from '../../../services/toast-retry';

const TYPE_ENGLISH: Record<BrokerCashFlowType, string> = {
  deposit: 'Deposit',
  withdrawal: 'Withdrawal',
  interest: 'Interest',
  dividend_cash: 'Dividend',
  fee: 'Fee',
};

const TYPE_OPTIONS: { label: string; value: BrokerCashFlowType }[] = (
  Object.keys(TYPE_ENGLISH) as BrokerCashFlowType[]
).map(value => ({ label: `${CASH_FLOW_TYPE_LABELS[value]} ${TYPE_ENGLISH[value]}`, value }));

const CURRENCY_OPTIONS = ['TWD', 'USD', 'GBP', 'JPY'].map(value => ({ label: value, value }));

const BROKER_CURRENCY_DEFAULT: Record<Broker, string> = {
  TW_CATHAY: 'TWD',
  TW_SINOPAC: 'TWD',
  TW_MANUAL: 'TWD',
  IB: 'USD',
  FIRSTRADE: 'USD',
  SCHWAB: 'USD',
  FOREIGN_MANUAL: 'USD',
};

@Component({
  selector: 'app-cash-flow-form',
  standalone: true,
  imports: [
    BusyButtonDirective,
    CommonModule,
    ReactiveFormsModule,
    ButtonModule,
    DatePickerModule,
    DialogModule,
    InputNumberModule,
    InputTextModule,
    SelectModule,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <p-dialog
      [visible]="visible"
      (visibleChange)="onVisibleChange($event)"
      [modal]="true"
      [closable]="!submitting()"
      [style]="{ width: '32rem', maxWidth: '95vw' }"
      header="新增現金流"
    >
      <form [formGroup]="form" (ngSubmit)="submit()" class="cash-flow-form" novalidate>
        <div class="field">
          <label>券商</label>
          <p-select
            formControlName="broker"
            [options]="brokerOptions"
            optionLabel="label"
            optionValue="value"
            (onChange)="onBrokerChange($event.value)"
            styleClass="w-full">
          </p-select>
        </div>
        <div class="field-row">
          <div class="field">
            <label>類型</label>
            <p-select formControlName="type" [options]="typeOptions" optionLabel="label" optionValue="value" styleClass="w-full"></p-select>
          </div>
          <div class="field">
            <label>幣別</label>
            <p-select formControlName="currency" [options]="currencyOptions" optionLabel="label" optionValue="value" styleClass="w-full"></p-select>
          </div>
        </div>
        <div class="field-row">
          <div class="field">
            <label>金額</label>
            <input pInputText formControlName="amount" inputmode="decimal" placeholder="0.00" />
          </div>
          <div class="field">
            <label>日期</label>
            <p-datepicker [defaultDate]="defaultCalendarDate" formControlName="date" dateFormat="yy-mm-dd" appendTo="body" styleClass="w-full"></p-datepicker>
          </div>
        </div>
        <div class="field">
          <label>備註</label>
          <input pInputText formControlName="note" placeholder="optional" />
        </div>
        <div class="actions">
          <p-button label="取消" severity="secondary" [text]="true" (onClick)="close()" [disabled]="submitting()"></p-button>
          <p-button type="submit" label="儲存" [appBusy]="submitting()" [disabled]="submitting() || form.invalid"></p-button>
        </div>
      </form>
    </p-dialog>
  `,
  styles: [`
    .cash-flow-form { display: flex; flex-direction: column; gap: 0.75rem; padding-top: 0.5rem; }
    .field-row { display: grid; grid-template-columns: 1fr 1fr; gap: 0.75rem; }
    .field { display: flex; flex-direction: column; gap: 0.25rem; }
    .field label { font-size: var(--fs-sm); color: var(--p-text-muted-color); }
    .actions { display: flex; justify-content: flex-end; gap: 0.5rem; margin-top: 0.5rem; }
  `],
})
export class CashFlowFormComponent {
  readonly defaultCalendarDate = todayTaipeiForPicker();
  private shown = false;
  /** Bumped each time the dialog opens or closes; a late answer resets and closes it only if it is still the one it was sent from. */
  private session = 0;
  @Input() set visible(value: boolean) {
    if (value !== this.shown) this.session++;
    this.shown = value;
  }
  get visible(): boolean {
    return this.shown;
  }
  @Input() initialBroker: Broker | null = null;
  @Output() visibleChange = new EventEmitter<boolean>();
  @Output() created = new EventEmitter<BrokerCashBalance>();

  private fb = inject(FormBuilder);
  private portfolioService = inject(PortfolioService);
  private readonly toasts = injectToasts();

  readonly brokerOptions = (Object.keys(BROKER_LABELS) as Broker[]).map(broker => ({
    label: BROKER_LABELS[broker],
    value: broker,
  }));
  readonly typeOptions = TYPE_OPTIONS;
  readonly currencyOptions = CURRENCY_OPTIONS;
  readonly submitting = signal<boolean>(false);

  form = this.fb.group({
    broker: this.fb.nonNullable.control<Broker>('TW_CATHAY', Validators.required),
    type: this.fb.nonNullable.control<BrokerCashFlow['type']>('deposit', Validators.required),
    currency: this.fb.nonNullable.control<string>('TWD', Validators.required),
    amount: this.fb.nonNullable.control<string>('', Validators.required),
    date: this.fb.nonNullable.control<Date>(todayTaipeiForPicker(), Validators.required),
    note: this.fb.control<string | null>(null),
  });

  ngOnChanges(): void {
    if (this.initialBroker) {
      this.form.patchValue({
        broker: this.initialBroker,
        currency: BROKER_CURRENCY_DEFAULT[this.initialBroker] ?? 'TWD',
      });
    }
  }

  onVisibleChange(value: boolean): void {
    this.visible = value;
    this.visibleChange.emit(value);
  }

  onBrokerChange(broker: Broker): void {
    this.form.patchValue({ currency: BROKER_CURRENCY_DEFAULT[broker] ?? 'TWD' });
  }

  close(): void {
    this.onVisibleChange(false);
  }

  submit(): void {
    if (this.form.invalid || this.submitting()) {
      this.form.markAllAsTouched();
      return;
    }
    const raw = this.form.getRawValue();
    const payload: BrokerCashFlow = {
      broker: raw.broker,
      date: this.toIsoDate(raw.date),
      type: raw.type,
      amount: raw.amount,
      currency: raw.currency,
      note: raw.note ?? null,
    };
    this.send(payload, this.session);
  }

  private send(payload: BrokerCashFlow, session: number): void {
    this.submitting.set(true);
    this.portfolioService.createBrokerCashFlow(payload).subscribe({
      next: result => {
        this.submitting.set(false);
        this.toasts.done(toastText('已新增', `${BROKER_LABELS[payload.broker]} ${result.currency}`));
        this.created.emit(result);
        if (session === this.session) {
          this.form.reset({
            broker: payload.broker,
            type: 'deposit',
            currency: payload.currency,
            amount: '',
            date: todayTaipeiForPicker(),
            note: null,
          });
          this.onVisibleChange(false);
        }
      },
      error: err => {
        this.submitting.set(false);
        const text = err?.error?.detail ?? '新增失敗';
        this.toasts.error(text, {
          retry: guardedRetry(err, this.toasts, text, () => this.submitting(), () => this.send(payload, session)),
        });
      },
    });
  }

  private toIsoDate(value: Date | string): string {
    if (typeof value === 'string') return value;
    const year = value.getFullYear();
    const month = String(value.getMonth() + 1).padStart(2, '0');
    const day = String(value.getDate()).padStart(2, '0');
    return `${year}-${month}-${day}`;
  }
}
