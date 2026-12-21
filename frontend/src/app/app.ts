import { DatePipe, DecimalPipe, TitleCasePipe } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import { Component, ElementRef, inject, signal, viewChild } from '@angular/core';
import { FormBuilder, ReactiveFormsModule, Validators } from '@angular/forms';
import { CaseDocuments } from './case-documents';
import { CaseCreate, CasesApi, CreditCase } from './cases-api';

@Component({
  imports: [CaseDocuments, DatePipe, DecimalPipe, ReactiveFormsModule, TitleCasePipe],
  selector: 'app-root',
  styleUrl: './app.css',
  templateUrl: './app.html',
})
export class App {
  private readonly api = inject(CasesApi);

  protected readonly cases = signal<CreditCase[]>([]);
  protected readonly listState = signal<'loading' | 'ready' | 'failed'>('loading');
  protected readonly selected = signal<CreditCase | undefined>(undefined);
  protected readonly saving = signal(false);
  protected readonly saveError = signal('');
  protected readonly savedMessage = signal('');
  private readonly dialog = viewChild.required<ElementRef<HTMLDialogElement>>('dialog');

  protected readonly currencies = [
    { code: 'AED', name: 'UAE dirham' },
    { code: 'USD', name: 'US dollar' },
  ];

  // These rules give fast feedback. The API still checks everything again.
  protected readonly form = inject(FormBuilder).nonNullable.group({
    company_name: ['', [Validators.required, Validators.pattern(/\S/), Validators.maxLength(200)]],
    requested_amount: [
      '',
      [Validators.required, Validators.pattern(/^(?=.*[1-9])\d{1,12}(\.\d{1,2})?$/)],
    ],
    currency: ['AED' as CaseCreate['currency']],
  });

  constructor() {
    this.loadCases();
  }

  protected loadCases() {
    this.listState.set('loading');
    this.api.list().subscribe({
      next: (cases) => {
        this.cases.set(cases);
        this.listState.set('ready');
        // Open the newest case, so the first screen shows results and not an empty page.
        if (!this.selected()) this.selected.set(cases[0]);
      },
      error: () => this.listState.set('failed'),
    });
  }

  protected showError(name: 'company_name' | 'requested_amount') {
    const control = this.form.controls[name];
    // Dirty too, so clicking through an empty form does not show errors straight away.
    return control.invalid && control.touched && control.dirty;
  }

  /** Runs whenever the dialog closes, so it always opens clean. */
  protected resetForm() {
    this.form.reset();
    this.saveError.set('');
  }

  protected createCase() {
    this.saveError.set('');
    this.savedMessage.set('');
    if (this.form.invalid) {
      this.form.markAllAsTouched();
      this.form.markAllAsDirty();
      return;
    }
    this.saving.set(true);
    this.api.create(this.form.getRawValue()).subscribe({
      next: (created) => {
        this.saving.set(false);
        this.savedMessage.set(`Case created for ${created.company_name}.`);
        this.dialog().nativeElement.close();
        this.selected.set(created);
        // Reload instead of adding the row here, so the list always matches the database.
        this.loadCases();
      },
      error: (error: HttpErrorResponse) => {
        this.saving.set(false);
        this.saveError.set(
          error.status === 422
            ? 'The API rejected these details. Check the company name and amount.'
            : 'The case was not saved. Check that the API is running, then try again.',
        );
      },
    });
  }
}
