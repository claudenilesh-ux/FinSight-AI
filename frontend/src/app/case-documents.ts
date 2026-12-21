// The documents area of one case: upload PDFs, list them, and show their text.
// It also shows the results, using the CaseAnalysis component.

import { HttpErrorResponse, httpResource } from '@angular/common/http';
import {
  afterRenderEffect,
  Component,
  ElementRef,
  inject,
  input,
  linkedSignal,
  signal,
  viewChildren,
} from '@angular/core';
import { firstValueFrom } from 'rxjs';
import { CaseAnalysis } from './case-analysis';
import { CaseDocument, CasesApi, CreditCase, DocumentPage, Figure } from './cases-api';

// 10 MB. The API has the same limit and checks it again.
const MAX_BYTES = 10 * 1024 * 1024;
const TOO_BIG = 'The file is larger than 10 MB.';

@Component({
  imports: [CaseAnalysis],
  selector: 'app-case-documents',
  styleUrl: './case-documents.css',
  templateUrl: './case-documents.html',
})
export class CaseDocuments {
  private readonly api = inject(CasesApi);

  // An input comes from the parent component. Here, it is the open case.
  readonly case = input.required<CreditCase>();

  // These four reset whenever another case is selected.
  // The document whose text is shown at the bottom.
  protected readonly opened = linkedSignal<CreditCase, CaseDocument | undefined>({
    source: this.case,
    computation: () => undefined,
  });
  /** The page to jump to once the opened document's text is on screen. */
  private readonly target = linkedSignal<CreditCase, Figure | undefined>({
    source: this.case,
    computation: () => undefined,
  });
  protected readonly error = linkedSignal({ source: this.case, computation: () => '' });
  protected readonly message = linkedSignal({ source: this.case, computation: () => '' });
  /** What is ready to upload: a file name, or how many files. */
  protected readonly chosen = signal('');
  /** Progress while files are being sent, otherwise empty. */
  protected readonly uploading = signal('');

  // httpResource requests again when a signal it reads changes, and drops outdated replies.
  // The list of PDFs in this case.
  protected readonly documents = httpResource<CaseDocument[]>(
    () => `/api/cases/${this.case().id}/documents`,
  );
  // The text of the opened PDF. Nothing is requested while no PDF is open.
  protected readonly pages = httpResource<DocumentPage[]>(() => {
    const document = this.opened();
    return document && `/api/cases/${document.case_id}/documents/${document.id}/pages`;
  });

  // The page blocks that are on the screen now.
  private readonly articles = viewChildren<ElementRef<HTMLElement>>('article');

  constructor() {
    // Runs after the screen is drawn: jump to the page the user asked for.
    afterRenderEffect(() => {
      const page = this.target()?.page_number;
      const article = this.articles().find((a) => a.nativeElement.id === `page-${page}`);
      if (!article) return;
      // Focus also scrolls the page into view, and works for keyboard and screen reader users.
      article.nativeElement.focus();
      this.target.set(undefined);
    });
  }

  // The user clicked a figure's source: open that PDF at the right page.
  protected showSource(figure: Figure, documents: CaseDocument[]) {
    this.opened.set(documents.find((document) => document.id === figure.document_id));
    this.target.set(figure);
  }

  // The user picked files: show the file name, or how many files.
  protected choose(files: FileList | null) {
    const count = files?.length ?? 0;
    this.chosen.set(count > 1 ? `${count} files chosen` : (files?.[0]?.name ?? ''));
  }

  /** Sends the files one after another. A refused file does not stop the others. */
  protected async upload(picker: HTMLInputElement) {
    this.error.set('');
    this.message.set('');
    const files = [...(picker.files ?? [])];
    if (!files.length) {
      this.error.set('Choose a PDF file first.');
      return;
    }
    // Remember the case now, because the user may open another one while we upload.
    const caseId = this.case().id;
    const uploaded: CaseDocument[] = [];
    const problems: string[] = [];
    // Send the files one by one.
    for (const [index, file] of files.entries()) {
      this.uploading.set(
        files.length > 1 ? `Uploading ${index + 1} of ${files.length}…` : 'Uploading…',
      );
      if (file.size > MAX_BYTES) {
        problems.push(`${file.name}: ${TOO_BIG}`);
        continue;
      }
      try {
        // "await" waits for the API's answer before going on to the next file.
        uploaded.push(await firstValueFrom(this.api.upload(caseId, file)));
      } catch (error) {
        problems.push(`${file.name}: ${this.explain(error as HttpErrorResponse)}`);
      }
    }
    this.uploading.set('');
    // Another case may have been opened while the files were on their way.
    if (this.case().id !== caseId) return;
    this.error.set(problems.join('\n'));
    if (!uploaded.length) return;
    // It worked: clear the file picker, show a message and refresh the list.
    picker.value = '';
    this.chosen.set('');
    this.message.set(
      uploaded.length > 1
        ? `${uploaded.length} files uploaded.`
        : `${uploaded[0].filename} uploaded.`,
    );
    this.documents.reload();
    this.opened.set(uploaded.at(-1));
  }

  // Turn an error from the API into a sentence the user can understand.
  private explain(error: HttpErrorResponse) {
    if (error.status === 413) return TOO_BIG;
    const detail = error.error?.detail;
    return typeof detail === 'string'
      ? detail
      : 'The file was not uploaded. Check that the API is running, then try again.';
  }
}
