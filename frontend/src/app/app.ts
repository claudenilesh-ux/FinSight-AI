import { DatePipe, DecimalPipe } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import { Component, inject, signal } from '@angular/core';
import { FormBuilder, ReactiveFormsModule, Validators } from '@angular/forms';
import { CaseDocuments } from './case-documents';
import { CaseCreate, CasesApi, CreditCase } from './cases-api';

@Component({
  imports: [CaseDocuments, DatePipe, DecimalPipe, ReactiveFormsModule],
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
      },
      error: () => this.listState.set('failed'),
    });
  }

  protected showError(name: 'company_name' | 'requested_amount') {
    const control = this.form.controls[name];
    return control.invalid && control.touched;
  }

  protected createCase() {
    this.saveError.set('');
    this.savedMessage.set('');
    if (this.form.invalid) {
      this.form.markAllAsTouched();
      return;
    }
    this.saving.set(true);
    this.api.create(this.form.getRawValue()).subscribe({
      next: (created) => {
        this.saving.set(false);
        this.savedMessage.set(`Case created for ${created.company_name}.`);
        this.form.reset({ currency: created.currency });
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
