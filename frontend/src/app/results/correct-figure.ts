// The window to enter one figure by hand, with a reason (spec 17).
// It opens when it is created, and the parent removes it when it has closed.

import { DecimalPipe } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import {
  afterNextRender,
  Component,
  computed,
  ElementRef,
  inject,
  input,
  OnInit,
  output,
  signal,
  viewChild,
} from '@angular/core';
import { FormBuilder, ReactiveFormsModule, Validators } from '@angular/forms';
import { CasesApi, CorrectionIn, Figure } from '../api/cases-api';
import { failedMessage } from '../api/try-again';
import { titleOf } from './ratio-text';

// These are measured on one day. Every other figure is for a full year.
const BALANCE_SHEET_FIGURES = [
  'total_current_assets',
  'total_assets',
  'total_current_liabilities',
  'short_term_debt',
  'long_term_debt',
  'total_liabilities',
  'total_equity',
  'trade_receivables',
  'receivables_over_60_days_late',
];
// Only these can be below zero. The API checks the same.
const MAY_BE_NEGATIVE = ['net_profit', 'total_equity', 'operating_cash_flow'];

/** The end date most of the figures have, or '' when no figure has one. */
export function usualDate(figures: Figure[]): string {
  const counts = new Map<string, number>();
  for (const figure of figures) {
    const end = figure.period?.end;
    if (end) {
      counts.set(end, (counts.get(end) ?? 0) + 1);
    }
  }
  let best = '';
  let most = 0;
  for (const [end, count] of counts) {
    // Two dates as often as each other: take the later one.
    if (count > most || (count === most && end > best)) {
      best = end;
      most = count;
    }
  }
  return best;
}

/** The currency of the statements, or of the loan when no figure was found. */
export function usualCurrency(figures: Figure[]): CorrectionIn['currency'] {
  for (const figure of figures) {
    if (figure.currency === 'USD' || figure.currency === 'AED') {
      return figure.currency;
    }
  }
  return 'AED';
}

@Component({
  imports: [DecimalPipe, ReactiveFormsModule],
  selector: 'app-correct-figure',
  // The same window as "New case", with a few additions.
  styleUrls: ['../cases/new-case.css', './correct-figure.css'],
  templateUrl: './correct-figure.html',
})
export class CorrectFigure implements OnInit {
  private readonly api = inject(CasesApi);

  readonly caseId = input.required<string>();
  // The figure to enter, as the results show it now.
  readonly figure = input.required<Figure>();
  // All figures of the results, for a useful start date and currency.
  readonly figures = input.required<Figure[]>();
  // Tells the parent that the results changed, and that the window has closed.
  readonly changed = output<void>();
  readonly closed = output<void>();

  // 'saving' or 'removing' while a request runs.
  protected readonly busy = signal<'' | 'saving' | 'removing'>('');
  protected readonly error = signal('');
  // True when a request failed in a way that may still have changed the figure.
  private mayHaveChanged = false;
  private readonly dialog = viewChild.required<ElementRef<HTMLDialogElement>>('dialog');

  protected readonly name = computed(() => titleOf(this.figure().name));
  protected readonly isBalanceSheet = computed(() =>
    BALANCE_SHEET_FIGURES.includes(this.figure().name),
  );
  // What the documents gave, also when the figure was already entered by hand.
  protected readonly read = computed(() => this.figure().correction?.read ?? this.figure());

  protected readonly form = inject(FormBuilder).nonNullable.group({
    currency: ['AED' as CorrectionIn['currency']],
    amount: [''],
    period_end: ['', [Validators.required, Validators.pattern(/^20\d\d-\d\d-\d\d$/)]],
    // At least 3 characters that are not only spaces.
    reason: ['', [Validators.required, Validators.pattern(/\S[\s\S]+\S/)]],
  });

  constructor() {
    afterNextRender(() => this.dialog().nativeElement.showModal());
  }

  // The inputs are known now: fill in the form.
  ngOnInit() {
    const figure = this.figure();
    let amountRule = /^\d{1,16}(\.\d{1,2})?$/;
    if (MAY_BE_NEGATIVE.includes(figure.name)) {
      amountRule = /^-?\d{1,16}(\.\d{1,2})?$/;
    }
    this.form.controls.amount.setValidators([Validators.required, Validators.pattern(amountRule)]);
    // An earlier entry keeps its date. A figure that was read may be for a quarter, and an
    // entry is for a full year, so it starts with the date most figures have.
    let periodEnd = usualDate(this.figures());
    if (figure.correction !== null) {
      periodEnd = figure.period?.end ?? periodEnd;
    }
    this.form.setValue({
      currency: usualCurrency([figure, ...this.figures()]),
      amount: '',
      period_end: periodEnd,
      reason: '',
    });
    // An earlier entry can be changed.
    if (figure.correction !== null) {
      this.form.patchValue({ amount: figure.amount ?? '', reason: figure.correction.reason });
    }
  }

  protected mayBeNegative() {
    return MAY_BE_NEGATIVE.includes(this.figure().name);
  }

  // Show an error only after typing in the field, or after pressing "Save".
  protected showError(name: 'amount' | 'period_end' | 'reason') {
    const control = this.form.controls[name];
    return control.invalid && control.touched && control.dirty;
  }

  // Escape closes the window, but not while a request runs: its answer must arrive.
  protected keepOpenWhileBusy(event: Event) {
    if (this.busy() !== '') {
      event.preventDefault();
    }
  }

  // A browser lets a page stop Escape only once: a second Escape closes the window while the
  // request still runs. It is opened again then, so its answer or error is not lost.
  protected windowClosed() {
    if (this.busy() !== '') {
      this.dialog().nativeElement.showModal();
      return;
    }
    if (this.mayHaveChanged) {
      this.changed.emit();
    }
    this.closed.emit();
  }

  protected save() {
    if (this.busy() !== '') {
      return;
    }
    this.error.set('');
    if (this.form.invalid) {
      this.form.markAllAsTouched();
      this.form.markAllAsDirty();
      return;
    }
    this.busy.set('saving');
    this.api.saveCorrection(this.caseId(), this.figure().name, this.form.getRawValue()).subscribe({
      next: () => this.finish(),
      error: (error: HttpErrorResponse) => this.fail('saved', error),
    });
  }

  // "Use the documents again".
  protected remove() {
    if (this.busy() !== '') {
      return;
    }
    this.error.set('');
    this.busy.set('removing');
    this.api.removeCorrection(this.caseId(), this.figure().name).subscribe({
      next: () => this.finish(),
      error: (error: HttpErrorResponse) => this.fail('removed', error),
    });
  }

  private finish() {
    this.busy.set('');
    this.mayHaveChanged = true;
    this.dialog().nativeElement.close();
  }

  // The window stays open with everything that was typed. When no clear answer came, the
  // change may still have been made: the results are then loaded again once it is closed.
  private fail(done: 'saved' | 'removed', error: HttpErrorResponse) {
    this.busy.set('');
    let what = `The entry was not ${done}.`;
    let advice = 'Check that the API is running, then try again.';
    if (error.status === 0 || error.status >= 500) {
      this.mayHaveChanged = true;
      what = `The entry may not have been ${done}.`;
    } else if (error.status === 422) {
      advice = 'The API refused these details. Check the amount, the date and the reason.';
    } else if (error.status === 404) {
      this.mayHaveChanged = true;
      advice = 'It may have been removed already. Close this window to see the current results.';
    }
    this.error.set(failedMessage(what, error, advice));
  }
}
