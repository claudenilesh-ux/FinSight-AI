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
import { CaseAnalysis } from '../results/case-analysis';
import { CaseDocument, CasesApi, CreditCase, DocumentPage, Figure } from '../api/cases-api';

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

  // A linkedSignal is a signal that goes back to its start value when another one changes.
  // These four start again whenever the user opens another case ("source"), so nothing
  // from the old case stays on the screen. "computation" gives the start value.

  // The PDF whose text is shown at the bottom. undefined means none.
  protected readonly openedDocument = linkedSignal<CreditCase, CaseDocument | undefined>({
    source: this.case,
    computation: () => undefined,
  });
  // The page to jump to when the text of that PDF is on the screen.
  private readonly pageToShow = linkedSignal<CreditCase, number | null>({
    source: this.case,
    computation: () => null,
  });
  protected readonly error = linkedSignal({ source: this.case, computation: () => '' });
  protected readonly message = linkedSignal({ source: this.case, computation: () => '' });

  // What is ready to upload: a file name, or how many files.
  protected readonly chosen = signal('');
  // Progress while files are being sent, otherwise empty.
  protected readonly uploading = signal('');

  // httpResource gets data from the API. When a signal inside it changes, such as the open
  // case, it asks again by itself.
  // The list of PDFs in this case.
  protected readonly documents = httpResource<CaseDocument[]>(
    () => `/api/cases/${this.case().id}/documents`,
  );
  // The text of the opened PDF. While no PDF is open, we return undefined and nothing is sent.
  protected readonly pages = httpResource<DocumentPage[]>(() => {
    const document = this.openedDocument();
    if (document === undefined) {
      return undefined;
    }
    return `/api/cases/${document.case_id}/documents/${document.id}/pages`;
  });

  // The page blocks that are on the screen now.
  private readonly articles = viewChildren<ElementRef<HTMLElement>>('article');

  constructor() {
    // Runs after the screen is drawn: jump to the page the user asked for.
    afterRenderEffect(() => {
      const pageId = `page-${this.pageToShow()}`;
      const article = this.articles().find((item) => item.nativeElement.id === pageId);
      if (article === undefined) {
        return;
      }
      // Focus also scrolls the page into view, and works for keyboard and screen reader users.
      article.nativeElement.focus();
      this.pageToShow.set(null);
    });
  }

  // The user clicked a figure's source: open that PDF at the right page.
  protected showSource(figure: Figure, documents: CaseDocument[]) {
    const document = documents.find((item) => item.id === figure.document_id);
    this.openedDocument.set(document);
    this.pageToShow.set(figure.page_number);
  }

  // The user picked files: show the file name, or how many files.
  protected choose(fileList: FileList | null) {
    const files = Array.from(fileList ?? []);
    if (files.length === 0) {
      this.chosen.set('');
    } else if (files.length === 1) {
      this.chosen.set(files[0].name);
    } else {
      this.chosen.set(`${files.length} files chosen`);
    }
  }

  // Runs when the user presses "Upload". It sends the files one after another.
  // If one file is refused, the others are still sent.
  protected async upload(picker: HTMLInputElement) {
    this.error.set('');
    this.message.set('');
    const files = Array.from(picker.files ?? []);
    if (files.length === 0) {
      this.error.set('Choose a PDF file first.');
      return;
    }

    // Remember the case now, because the user may open another one while we upload.
    const caseId = this.case().id;
    const uploaded: CaseDocument[] = [];
    const problems: string[] = [];

    for (let i = 0; i < files.length; i++) {
      const file = files[i];
      if (files.length === 1) {
        this.uploading.set('Uploading…');
      } else {
        this.uploading.set(`Uploading ${i + 1} of ${files.length}…`);
      }

      if (file.size > MAX_BYTES) {
        problems.push(`${file.name}: ${TOO_BIG}`);
        continue; // Go on with the next file.
      }
      try {
        // "await" waits here until the API has answered.
        // firstValueFrom turns Angular's answer into a promise, so that await works.
        const document = await firstValueFrom(this.api.upload(caseId, file));
        uploaded.push(document);
      } catch (error) {
        problems.push(`${file.name}: ${this.explain(error as HttpErrorResponse)}`);
      }
    }
    this.uploading.set('');

    // If the user opened another case in the meantime, show nothing about the old one.
    if (this.case().id !== caseId) {
      return;
    }
    this.error.set(problems.join('\n'));
    if (uploaded.length > 0) {
      this.showUploaded(picker, uploaded);
    }
  }

  // After an upload: clear the file picker, show a message and refresh the list.
  private showUploaded(picker: HTMLInputElement, uploaded: CaseDocument[]) {
    picker.value = '';
    this.chosen.set('');
    if (uploaded.length === 1) {
      this.message.set(`${uploaded[0].filename} uploaded.`);
    } else {
      this.message.set(`${uploaded.length} files uploaded.`);
    }
    this.documents.reload();
    // Open the last one.
    this.openedDocument.set(uploaded[uploaded.length - 1]);
  }

  // Turn an error from the API into a sentence the user can understand.
  private explain(error: HttpErrorResponse) {
    // 413 means the file is too big.
    if (error.status === 413) {
      return TOO_BIG;
    }
    // Our API puts the reason in "detail". ?. is safe when there is no error body.
    const reason = error.error?.detail;
    if (typeof reason === 'string') {
      return reason;
    }
    return 'The file was not uploaded. Check that the API is running, then try again.';
  }
}
