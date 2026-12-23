// The "New case" window: a short form that saves a new case.
// Its code is loaded in the background after the first screen, so the app opens faster.

import { HttpErrorResponse } from '@angular/common/http';
import {
  afterRenderEffect,
  Component,
  ElementRef,
  inject,
  input,
  output,
  signal,
  viewChild,
} from '@angular/core';
import { FormBuilder, ReactiveFormsModule, Validators } from '@angular/forms';
import { CaseCreate, CasesApi, CreditCase } from '../api/cases-api';
import { tryAgainMessage } from '../api/try-again';

@Component({
  imports: [ReactiveFormsModule],
  selector: 'app-new-case',
  styleUrl: './new-case.css',
  templateUrl: './new-case.html',
})
export class NewCase {
  private readonly api = inject(CasesApi);

  // The main screen sets this to true to open the window.
  readonly open = input.required<boolean>();
  // Tells the main screen that the window closed, and which case was saved.
  readonly closed = output<void>();
  readonly created = output<CreditCase>();

  protected readonly saving = signal(false);
  protected readonly saveError = signal('');
  // The window in the HTML.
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

  constructor() {
    // Runs after the screen is drawn, and again when "open" changes.
    afterRenderEffect(() => {
      const dialog = this.dialog().nativeElement;
      if (this.open() && !dialog.open) {
        dialog.showModal();
      }
    });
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
    this.closed.emit();
  }

  // Runs when the user presses "Create case".
  protected createCase() {
    this.saveError.set('');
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
        this.dialog().nativeElement.close();
        this.created.emit(created);
      },
      error: (error: HttpErrorResponse) => {
        this.saving.set(false);
        // 422 means the API checked the details and refused them.
        if (error.status === 422) {
          this.saveError.set(
            'The API rejected these details. Check the company name and loan details.',
          );
        } else {
          // When the database stopped, we cannot be sure that nothing was saved, so the
          // API's own sentence is shown alone.
          this.saveError.set(
            tryAgainMessage(error) ??
              'The case was not saved. Check that the API is running, then try again.',
          );
        }
      },
    });
  }
}
