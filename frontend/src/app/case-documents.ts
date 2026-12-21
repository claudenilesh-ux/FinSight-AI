import { HttpErrorResponse, httpResource } from '@angular/common/http';
import { Component, inject, input, linkedSignal, signal } from '@angular/core';
import { CaseDocument, CasesApi, CreditCase, DocumentPage } from './cases-api';
import { DocumentAnalysis } from './document-analysis';

const MAX_BYTES = 10 * 1024 * 1024;
const TOO_BIG = 'The file is larger than 10 MB.';

@Component({
  imports: [DocumentAnalysis],
  selector: 'app-case-documents',
  styleUrl: './case-documents.css',
  templateUrl: './case-documents.html',
})
export class CaseDocuments {
  private readonly api = inject(CasesApi);

  readonly case = input.required<CreditCase>();

  // These three reset whenever another case is selected.
  protected readonly opened = linkedSignal<CreditCase, CaseDocument | undefined>({
    source: this.case,
    computation: () => undefined,
  });
  protected readonly error = linkedSignal({ source: this.case, computation: () => '' });
  protected readonly message = linkedSignal({ source: this.case, computation: () => '' });
  protected readonly uploading = signal(false);

  // httpResource requests again when a signal it reads changes, and drops outdated replies.
  protected readonly documents = httpResource<CaseDocument[]>(
    () => `/api/cases/${this.case().id}/documents`,
  );
  protected readonly pages = httpResource<DocumentPage[]>(() => {
    const document = this.opened();
    return document && `/api/cases/${document.case_id}/documents/${document.id}/pages`;
  });

  protected upload(picker: HTMLInputElement) {
    this.error.set('');
    this.message.set('');
    const file = picker.files?.[0];
    if (!file) {
      this.error.set('Choose a PDF file first.');
      return;
    }
    if (file.size > MAX_BYTES) {
      this.error.set(TOO_BIG);
      return;
    }
    const caseId = this.case().id;
    this.uploading.set(true);
    this.api.upload(caseId, file).subscribe({
      next: (document) => {
        this.uploading.set(false);
        if (this.case().id !== caseId) return;
        picker.value = '';
        this.message.set(`${document.filename} uploaded.`);
        this.documents.reload();
        this.opened.set(document);
      },
      error: (error: HttpErrorResponse) => {
        this.uploading.set(false);
        if (this.case().id === caseId) this.error.set(this.explain(error));
      },
    });
  }

  private explain(error: HttpErrorResponse) {
    if (error.status === 413) return TOO_BIG;
    const detail = error.error?.detail;
    return typeof detail === 'string'
      ? detail
      : 'The file was not uploaded. Check that the API is running, then try again.';
  }
}
