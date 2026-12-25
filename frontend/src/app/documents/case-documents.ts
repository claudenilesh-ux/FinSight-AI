// The documents area of one case: upload PDFs, list them, and show their text.
// It also shows the results, using the CaseAnalysis component.

import { HttpErrorResponse, httpResource } from '@angular/common/http';
import {
  afterRenderEffect,
  Component,
  computed,
  DestroyRef,
  effect,
  ElementRef,
  inject,
  input,
  linkedSignal,
  signal,
  untracked,
  viewChild,
  viewChildren,
} from '@angular/core';
import { firstValueFrom } from 'rxjs';
import { CaseAnalysis } from '../results/case-analysis';
import { CaseDocument, CasesApi, CreditCase, DocumentPage, Figure } from '../api/cases-api';
import { failedMessage } from '../api/try-again';

// 10 MB. The API has the same limit and checks it again.
const MAX_BYTES = 10 * 1024 * 1024;
const TOO_BIG = 'The file is larger than 10 MB.';

// While a document is still being read, the list is asked for again every 2 seconds.
const POLL_EVERY_MS = 2000;
// Polling stops 5 minutes after the last upload or case change.
const POLL_FOR_MS = 5 * 60 * 1000;

// True while the background job has not finished with this document.
export function isUnfinished(document: CaseDocument) {
  return document.status === 'queued' || document.status === 'processing';
}

// True when at least one document in the list is still being read.
function hasUnfinished(documents: CaseDocument[]) {
  for (const document of documents) {
    if (isUnfinished(document)) {
      return true;
    }
  }
  return false;
}

// What the shown list depends on: the open case and the newest list from the API.
interface ListSource {
  caseId: string;
  list: CaseDocument[] | undefined;
}

// When another tab asks for a page of a file that is not in the list.
export const PAGE_NOT_OPENED = 'That page could not be opened. Look for the file in the list.';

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
  // These start again whenever the user opens another case ("source"), so nothing
  // from the old case stays on the screen. "computation" gives the start value.

  // The PDF whose text is shown in the side panel. undefined means none.
  // It is a copy from the moment it was opened. shownDocument below has its newest status.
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

  // The files the user picked, ready to upload. They belong to the open case only: when the
  // user opens another case, this list is emptied, and so is the file picker itself (see
  // the constructor). So a file chosen for one company can never be sent to another.
  private readonly selected = linkedSignal<CreditCase, File[]>({
    source: this.case,
    computation: () => [],
  });

  // What is ready to upload, in words: a file name, or how many files.
  protected readonly chosen = computed(() => {
    const files = this.selected();
    if (files.length === 0) {
      return '';
    }
    if (files.length === 1) {
      return files[0].name;
    }
    return `${files.length} files chosen`;
  });
  // Progress while files are being sent, otherwise empty.
  protected readonly uploading = signal('');

  // The document whose row asks "Delete this file? Yes / No". Only one row asks at a time.
  protected readonly confirming = linkedSignal<CreditCase, string | undefined>({
    source: this.case,
    computation: () => undefined,
  });
  // True while a delete is running for the open case.
  protected readonly deleting = linkedSignal({ source: this.case, computation: () => false });
  // When polling started: the last upload or case change. Polling stops 5 minutes later.
  private readonly pollingSince = linkedSignal({
    source: this.case,
    computation: () => Date.now(),
  });
  // True when polling stopped after 5 minutes although documents were still unfinished.
  protected readonly pollingGaveUp = linkedSignal({ source: this.case, computation: () => false });
  // The waiting timer of the next poll, or undefined when none is waiting.
  private pollTimer: ReturnType<typeof setTimeout> | undefined;

  // The element to focus once the screen is drawn: an element id, or null for none.
  private readonly focusAfterRender = linkedSignal<CreditCase, string | null>({
    source: this.case,
    computation: () => null,
  });

  // httpResource gets data from the API. When a signal inside it changes, such as the open
  // case, it asks again by itself.
  // The list of PDFs in this case.
  protected readonly documents = httpResource<CaseDocument[]>(
    () => `/api/cases/${this.case().id}/documents`,
  );
  // The newest list the API sent, or undefined while there is none (loading, or a failed load).
  private readonly newestList = computed(() => {
    if (this.documents.hasValue()) {
      return this.documents.value();
    }
    return undefined;
  });

  // The list shown on the screen. It is the newest list, with one exception: when a refresh
  // fails while documents are still being read, the last good list of the same case stays,
  // because polling tries again soon. undefined means there is no list to show.
  protected readonly documentList = linkedSignal<ListSource, CaseDocument[] | undefined>({
    source: () => ({ caseId: this.case().id, list: this.newestList() }),
    computation: (source, previous) => {
      if (source.list !== undefined) {
        return source.list;
      }
      // No new list. Is there an old one to keep?
      if (previous === undefined || previous.value === undefined) {
        return undefined;
      }
      if (previous.source.caseId !== source.caseId) {
        return undefined;
      }
      // Same case, so the refresh failed or is trying again after a failure.
      if (!hasUnfinished(previous.value)) {
        return undefined; // Nothing to wait for: show the full error, as before.
      }
      return previous.value;
    },
  });

  // True when the last refresh failed but the old list is still shown and polling goes on.
  protected readonly refreshFailed = computed(() => {
    if (this.documentList() === undefined) {
      return false;
    }
    if (this.pollingGaveUp()) {
      return false;
    }
    return this.documents.error() !== undefined;
  });

  // What to show when the list could not be loaded at all.
  protected readonly listError = computed(() =>
    failedMessage(
      'Documents could not be loaded.',
      this.documents.error(),
      'Select the case again.',
    ),
  );

  // The opened PDF as it is in the newest list, so its status is up to date.
  protected readonly shownDocument = computed(() => {
    const opened = this.openedDocument();
    if (opened === undefined) {
      return undefined;
    }
    const list = this.documentList();
    if (list === undefined) {
      return opened;
    }
    for (const document of list) {
      if (document.id === opened.id) {
        return document;
      }
    }
    return opened;
  });

  // What the pages request depends on, in one string: the case, the opened PDF and its status.
  // Every poll gives shownDocument a new object, even when nothing changed. A string is
  // only "changed" when its text changes, so the pages are not loaded again on each poll.
  private readonly pagesKey = computed(() => {
    const document = this.shownDocument();
    if (document === undefined) {
      return '';
    }
    return `${document.case_id} ${document.id} ${document.status}`;
  });

  // The text of the opened PDF. While no PDF is open, or its pages are not read yet,
  // we return undefined and nothing is sent. When it becomes ready, the pages load by themselves.
  protected readonly pages = httpResource<DocumentPage[]>(() => {
    this.pagesKey(); // Reading the key here makes the pages load again when it changes.
    // untracked() reads the document without watching it, so a new poll alone loads nothing.
    const document = untracked(() => this.shownDocument());
    if (document === undefined || document.status !== 'ready') {
      return undefined;
    }
    return `/api/cases/${document.case_id}/documents/${document.id}/pages`;
  });

  // What to show when the pages could not be loaded.
  protected readonly pagesError = computed(() =>
    failedMessage('The text could not be loaded.', this.pages.error(), ''),
  );

  // The button that opened the side panel, to give the focus back when it closes.
  private opener: HTMLElement | undefined;

  // How many documents in the list are still being read.
  protected readonly unfinishedCount = computed(() => {
    const list = this.documentList();
    if (list === undefined) {
      return 0;
    }
    let count = 0;
    for (const document of list) {
      if (isUnfinished(document)) {
        count++;
      }
    }
    return count;
  });

  // The hidden file input. It holds the files the user picked.
  private readonly picker = viewChild.required<ElementRef<HTMLInputElement>>('picker');

  // The page blocks that are on the screen now.
  private readonly articles = viewChildren<ElementRef<HTMLElement>>('article');

  // This component's own element, to find the buttons and heading inside it.
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);

  constructor() {
    // Runs after the screen is drawn, and again whenever the open case changes:
    // forget the files that were picked for the previous case.
    afterRenderEffect(() => {
      this.case(); // Reading the case here makes this run again when it changes.
      this.picker().nativeElement.value = '';
    });

    // Runs after the screen is drawn: move the focus, for example after a delete question.
    afterRenderEffect(() => {
      const id = this.focusAfterRender();
      if (id === null) {
        return;
      }
      const element = this.host.nativeElement.querySelector<HTMLElement>(`[id="${id}"]`);
      if (element === null) {
        return;
      }
      element.focus();
      this.focusAfterRender.set(null);
    });

    // Runs after the screen is drawn: jump to the page the user asked for.
    // This comes after the effect above, so the page wins over the heading of the panel.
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

    // Runs whenever the list answers (also with an error) or the case changes: if a document
    // is still being read, ask for the list again in 2 seconds. Each answer starts this again.
    effect(() => {
      this.case(); // Reading the case here makes this run again when it changes.
      // Read the start time now, so the 5 minutes count from the case change, not the first poll.
      this.pollingSince();
      // The status changes on every answer, also on a failed one with the same old list.
      const status = this.documents.status();
      const list = this.documentList();
      this.stopPolling();
      // While a request is on its way, wait: its answer runs this again.
      if (status === 'loading' || status === 'reloading') {
        return;
      }
      if (list !== undefined && hasUnfinished(list)) {
        this.schedulePoll();
      }
    });

    // No timer may run after the component is gone.
    inject(DestroyRef).onDestroy(() => this.stopPolling());
  }

  // Ask for the list again in 2 seconds.
  private schedulePoll() {
    this.pollTimer = setTimeout(() => this.poll(), POLL_EVERY_MS);
  }

  // Forget the waiting poll, if there is one.
  private stopPolling() {
    if (this.pollTimer !== undefined) {
      clearTimeout(this.pollTimer);
      this.pollTimer = undefined;
    }
  }

  // Runs every 2 seconds while a document is still being read.
  private poll() {
    this.pollTimer = undefined;
    // 5 minutes after the last upload or case change, stop and tell the user.
    if (Date.now() - this.pollingSince() >= POLL_FOR_MS) {
      this.pollingGaveUp.set(true);
      return;
    }
    // Not during a delete: wait and try again. The delete loads the list itself when it works.
    if (this.deleting()) {
      this.schedulePoll();
      return;
    }
    this.documents.reload();
  }

  // Pages with no readable text, without the scanned pages that were not read:
  // those already have their own line, so each page is named only once.
  protected pagesWithoutText(document: CaseDocument) {
    const pages: number[] = [];
    for (const page of document.pages_without_text) {
      if (!document.pages_without_ocr.includes(page)) {
        pages.push(page);
      }
    }
    return pages;
  }

  // "Pages 1, 2, 3 read from a scan (OCR). Check their figures." or '' when no page was.
  protected readByOcrNote(document: CaseDocument) {
    const pages = document.pages_read_by_ocr;
    if (pages.length === 0) {
      return '';
    }
    if (pages.length === 1) {
      return `Page ${pages[0]} read from a scan (OCR). Check its figures.`;
    }
    return `Pages ${pages.join(', ')} read from a scan (OCR). Check their figures.`;
  }

  // "Pages 21, 22 look scanned but were not read." or '' when every scan was read.
  protected withoutOcrNote(document: CaseDocument) {
    const pages = document.pages_without_ocr;
    if (pages.length === 0) {
      return '';
    }
    if (pages.length === 1) {
      return `Page ${pages[0]} looks scanned but was not read.`;
    }
    return `Pages ${pages.join(', ')} look scanned but were not read.`;
  }

  // The id of a document's Delete button, so the focus can go back to it.
  protected deleteButtonId(document: CaseDocument) {
    return `delete-${document.id}`;
  }

  // The user pressed "Delete": ask "Yes / No" in this row, and in no other row.
  protected askDelete(document: CaseDocument) {
    this.error.set('');
    this.message.set('');
    this.confirming.set(document.id);
    // Start on "No", the safe answer.
    this.focusAfterRender.set('delete-no');
  }

  // The user pressed "No": nothing is deleted, and the focus goes back to the Delete button.
  protected cancelDelete(document: CaseDocument) {
    this.confirming.set(undefined);
    this.focusAfterRender.set(this.deleteButtonId(document));
  }

  // The user pressed "Yes": delete the file, then load the list and the results again.
  protected async confirmDelete(document: CaseDocument) {
    // The buttons are disabled while a delete or an upload runs. This is a second guard.
    if (this.deleting() || this.uploading()) {
      return;
    }
    // Clear the old error and message, for example after a failed try, before trying again.
    this.error.set('');
    this.message.set('');
    // Remember the case now, because the user may open another one while we wait.
    const caseId = this.case().id;
    this.deleting.set(true);
    // What to show when the delete fails. Empty means it worked.
    let failed = '';
    try {
      await firstValueFrom(this.api.deleteDocument(caseId, document.id));
    } catch (error) {
      // 404: the file was already deleted, for example in another tab. That is what the
      // user wanted, so we only load the list again.
      if ((error as HttpErrorResponse).status !== 404) {
        failed = failedMessage('Could not delete the file.', error, 'Please try again.');
      }
    }

    // If the user opened another case in the meantime, show nothing about the old one.
    if (this.case().id !== caseId) {
      return;
    }
    this.deleting.set(false);
    if (failed) {
      // Keep the row and its question, so the user can press "Yes" again.
      this.error.set(failed);
      return;
    }
    this.confirming.set(undefined);
    // The text of a deleted file must not stay on the screen.
    if (this.openedDocument()?.id === document.id) {
      this.openedDocument.set(undefined);
    }
    // A new list also makes the results load again (see case-analysis.ts).
    // If a deleted file was still being read, the list tells whether to keep polling.
    this.message.set(`${document.filename} deleted.`);
    this.documents.reload();
    this.focusAfterRender.set('documents');
  }

  // The user clicked a figure's source: open that PDF at the right page.
  protected showSource(figure: Figure, documents: CaseDocument[]) {
    this.clearPageError();
    const opened = documents.find((item) => item.id === figure.document_id);
    this.rememberOpener();
    this.openedDocument.set(opened);
    this.pageToShow.set(figure.page_number);
    // Until the page is there, the focus waits in the panel, so Escape works at once.
    this.focusAfterRender.set('source');
  }

  /** Another tab asks for a page (the knowledge graph): open that PDF at the page. */
  openPage(documentId: string, pageNumber: number) {
    this.clearPageError();
    const list = this.documentList() ?? [];
    const opened = list.find((item) => item.id === documentId);
    if (opened === undefined) {
      // The graph can be newer than this list, for example after an upload in another window.
      // Only then load the list again: if that fails, the good list on the screen is lost.
      this.documents.reload();
      this.openedDocument.set(undefined);
      this.error.set(PAGE_NOT_OPENED);
      this.focusAfterRender.set('documents');
      return;
    }
    // The button that was clicked is on a tab that is now hidden, so it cannot get the
    // focus back. closeSource() then uses the heading of the list.
    this.opener = undefined;
    // The same PDF is still open, but its text failed to load: try again.
    if (this.openedDocument()?.id === opened.id && this.pages.error()) {
      this.pages.reload();
    }
    this.openedDocument.set(opened);
    this.pageToShow.set(pageNumber);
    this.focusAfterRender.set('source');
  }

  // The user clicked a PDF in the list: show its text in the side panel. A second click
  // on the same PDF closes the panel again.
  protected openDocument(chosen: CaseDocument) {
    this.clearPageError();
    if (this.openedDocument()?.id === chosen.id) {
      this.closeSource();
      return;
    }
    this.rememberOpener();
    this.openedDocument.set(chosen);
    this.pageToShow.set(null);
    // Move the focus into the panel, so the keyboard and Escape work there at once.
    this.focusAfterRender.set('source');
  }

  // Close the side panel and put the focus back on the button that opened it.
  protected closeSource() {
    this.openedDocument.set(undefined);
    if (this.opener === undefined) {
      this.focusAfterRender.set('documents');
    } else {
      this.opener.focus();
    }
    this.opener = undefined;
  }

  // Clear the message of openPage(), so it never stays next to a page that did open.
  // The problems of an upload stay: they are about other files.
  private clearPageError() {
    if (this.error() === PAGE_NOT_OPENED) {
      this.error.set('');
    }
  }

  // Remember which button opens the side panel. A button inside the panel does not count.
  private rememberOpener() {
    const active = document.activeElement;
    if (active instanceof HTMLElement && active.closest('.source') === null) {
      this.opener = active;
    }
  }

  // The user picked files: remember them for the open case.
  protected choose(fileList: FileList | null) {
    this.selected.set(Array.from(fileList ?? []));
  }

  // Runs when the user presses "Upload". It sends the files one after another.
  // If one file is refused, the others are still sent.
  protected async upload(picker: HTMLInputElement) {
    this.error.set('');
    this.message.set('');
    // Only the files picked while this case was open. Never read them from the picker
    // here: it could still hold a file picked for another case.
    const files = this.selected();
    // The button is disabled while a delete runs. This is a second guard.
    if (this.deleting()) {
      return;
    }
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
    // The new files are read in the background: poll for another 5 minutes from now.
    this.pollingSince.set(Date.now());
    this.pollingGaveUp.set(false);
    picker.value = '';
    this.selected.set([]);
    if (uploaded.length === 1) {
      this.message.set(`${uploaded[0].filename} uploaded.`);
    } else {
      this.message.set(`${uploaded.length} files uploaded.`);
    }
    // The side panel stays closed: it would cover the list where the progress is shown.
    this.documents.reload();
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
