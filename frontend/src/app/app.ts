// The main screen: the list of cases on the left, the open case on the right,
// and the "New case" window. The HTML for it is in app.html.

import { DatePipe, DecimalPipe, TitleCasePipe } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import { Component, ElementRef, inject, signal, viewChild } from '@angular/core';
import { FormBuilder, ReactiveFormsModule, Validators } from '@angular/forms';
import { Subscription } from 'rxjs';
import { CaseAsk } from './ask/case-ask';
import { CaseDocuments } from './documents/case-documents';
import { CaseMemo } from './memo/case-memo';
import { CaseCreate, CasesApi, CreditCase } from './api/cases-api';

// How many cases the list shows at a time.
const PAGE_SIZE = 20;

@Component({
  imports: [
    CaseAsk,
    CaseDocuments,
    CaseMemo,
    DatePipe,
    DecimalPipe,
    ReactiveFormsModule,
    TitleCasePipe,
  ],
  selector: 'app-root',
  styleUrl: './app.css',
  templateUrl: './app.html',
})
export class App {
  // Ask Angular for the shared CasesApi object.
  private readonly api = inject(CasesApi);

  // A signal is a value that the screen watches.
  // When we change it with set(), Angular updates the screen by itself.
  protected readonly cases = signal<CreditCase[]>([]);
  protected readonly listState = signal<'loading' | 'ready' | 'failed'>('loading');
  // How many newer cases come before the shown page. 0 is the first page.
  protected readonly offset = signal(0);
  // True when there is at least one case after the shown page.
  protected readonly hasOlder = signal(false);
  // The request for the list that is still running, if any.
  private listRequest: Subscription | undefined;
  protected readonly selected = signal<CreditCase | undefined>(undefined);
  protected readonly saving = signal(false);
  protected readonly saveError = signal('');
  protected readonly savedMessage = signal('');
  // The "New case" window in the HTML.
  private readonly dialog = viewChild.required<ElementRef<HTMLDialogElement>>('dialog');

  protected readonly currencies = [
    { code: 'AED', name: 'UAE dirham' },
    { code: 'USD', name: 'US dollar' },
  ];

  // These rules give fast feedback. The API still checks everything again.
  // Each field has a start value and a list of rules ("validators").
  // Validators.pattern checks what the text looks like. \d means a digit, and
  // (\.\d{1,2})? means "maybe a dot with 1 or 2 digits after it".
  protected readonly form = inject(FormBuilder).nonNullable.group({
    company_name: ['', [Validators.required, Validators.pattern(/\S/), Validators.maxLength(200)]],
    requested_amount: [
      '',
      [Validators.required, Validators.pattern(/^\d{1,12}(\.\d{1,2})?$/), Validators.min(0.01)],
    ],
    currency: ['AED' as CaseCreate['currency']],
    // A whole number from 1 to 360.
    loan_months: [
      '',
      [Validators.required, Validators.pattern(/^\d+$/), Validators.min(1), Validators.max(360)],
    ],
    // From 0 to 100, with up to 2 decimals.
    interest_rate: [
      '',
      [Validators.required, Validators.pattern(/^\d+(\.\d{1,2})?$/), Validators.max(100)],
    ],
  });

  // Runs once, when the screen opens.
  constructor() {
    this.loadCases();
  }

  // Get one page of cases from the API and show it. "Try again" also calls this,
  // so it loads the same page again.
  // subscribe() waits for the answer: next runs if it worked, error runs if it failed.
  protected loadCases() {
    this.listState.set('loading');
    // Only the newest request counts: stop waiting for an older one that is still running.
    this.listRequest?.unsubscribe();
    // Ask for one case more than we show. If it comes back, there is an older page.
    this.listRequest = this.api.list(PAGE_SIZE + 1, this.offset()).subscribe({
      next: (cases) => {
        this.hasOlder.set(cases.length > PAGE_SIZE);
        this.cases.set(cases.slice(0, PAGE_SIZE));
        this.listState.set('ready');
        // Open the newest case, so the first screen shows results and not an empty page.
        if (this.selected() === undefined) {
          this.selected.set(cases[0]);
        }
      },
      error: () => {
        // We do not know what comes next, so "Older" must not skip ahead.
        this.hasOlder.set(false);
        this.listState.set('failed');
      },
    });
  }

  // "Older": show the next page of cases.
  protected showOlder() {
    this.offset.set(this.offset() + PAGE_SIZE);
    this.loadCases();
  }

  // "Newer": go back one page, but never before the first one.
  protected showNewer() {
    const offset = this.offset() - PAGE_SIZE;
    if (offset < 0) {
      this.offset.set(0);
    } else {
      this.offset.set(offset);
    }
    this.loadCases();
  }

  // Should we show an error under this field? Only after typing in it, or pressing "Create case".
  protected showError(name: 'company_name' | 'requested_amount' | 'loan_months' | 'interest_rate') {
    const control = this.form.controls[name];
    // Dirty too, so clicking through an empty form does not show errors straight away.
    return control.invalid && control.touched && control.dirty;
  }

  /** Runs whenever the dialog closes, so it always opens clean. */
  protected resetForm() {
    this.form.reset();
    this.saveError.set('');
  }

  // Runs when the user presses "Create case".
  protected createCase() {
    this.saveError.set('');
    this.savedMessage.set('');
    // Something is wrong in the form: show all errors and send nothing.
    if (this.form.invalid) {
      this.form.markAllAsTouched();
      this.form.markAllAsDirty();
      return;
    }
    // Turns the button off while saving, so the case is not created twice.
    this.saving.set(true);
    const details = this.form.getRawValue();
    const newCase: CaseCreate = {
      company_name: details.company_name,
      requested_amount: details.requested_amount,
      currency: details.currency,
      // The form holds text, and the API expects the number of months as a number.
      loan_months: Number(details.loan_months),
      interest_rate: details.interest_rate,
    };
    this.api.create(newCase).subscribe({
      next: (created) => {
        this.saving.set(false);
        this.savedMessage.set(`Case created for ${created.company_name}.`);
        this.dialog().nativeElement.close();
        this.selected.set(created);
        // Go back to the first page, where the new case is. Reload instead of adding the
        // row here, so the list always matches the database.
        this.offset.set(0);
        this.loadCases();
      },
      error: (error: HttpErrorResponse) => {
        this.saving.set(false);
        // 422 means the API checked the details and refused them.
        if (error.status === 422) {
          this.saveError.set(
            'The API rejected these details. Check the company name and loan details.',
          );
        } else {
          this.saveError.set(
            'The case was not saved. Check that the API is running, then try again.',
          );
        }
      },
    });
  }
}
