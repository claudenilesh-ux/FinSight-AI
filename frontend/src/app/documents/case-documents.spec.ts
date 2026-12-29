// Tests for uploading PDFs and showing their text. The API's answers are made up.

import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { CaseDocuments, PAGE_NOT_OPENED } from './case-documents';
import { CaseDocument, CreditCase } from '../api/cases-api';

// The API's answer when its database is down.
const DOWN = { detail: 'The database is not available right now. Please try again in a minute.' };
const UNAVAILABLE = { status: 503, statusText: 'Service Unavailable' };

const CASE: CreditCase = {
  id: 'case-1',
  company_name: 'Dubai Star Trading LLC',
  requested_amount: '250000.50',
  currency: 'AED',
  loan_months: 36,
  interest_rate: '8.00',
  status: 'draft',
  created_at: '2026-12-21T05:20:44Z',
};
const DOCUMENT: CaseDocument = {
  id: 'doc-1',
  case_id: 'case-1',
  filename: 'statement.pdf',
  size_bytes: 2000,
  page_count: 2,
  pages_without_text: [2],
  pages_with_hidden_text: [],
  pages_read_by_ocr: [],
  pages_without_ocr: [],
  uploaded_at: '2026-12-21T05:40:00Z',
  status: 'ready',
  error: null,
  processed_at: '2026-12-21T05:40:03Z',
  tries: 1,
};
// The same document before the background job has read it.
const QUEUED: CaseDocument = {
  ...DOCUMENT,
  status: 'queued',
  page_count: null,
  pages_without_text: [],
  pages_with_hidden_text: [],
  pages_read_by_ocr: [],
  pages_without_ocr: [],
  processed_at: null,
  tries: 0,
};
const LIST = '/api/cases/case-1/documents';
const ANALYSIS = '/api/cases/case-1/analysis';
const NOTHING = {
  documents: [],
  figures: [],
  ratios: [],
  warnings: [],
  charts: [],
  documents_processing: 0,
};

// The results also ask for the trends of the same case (spec 13a): none here.
const NO_TRENDS = {
  figures: [],
  skipped_figures: [],
  documents_processing: 0,
  documents_failed: 0,
};

describe('CaseDocuments', () => {
  let fixture: ComponentFixture<CaseDocuments>;
  let http: HttpTestingController;
  let page: HTMLElement;

  beforeEach(() => {
    TestBed.configureTestingModule({
      imports: [CaseDocuments],
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    fixture = TestBed.createComponent(CaseDocuments);
    fixture.componentRef.setInput('case', CASE);
    http = TestBed.inject(HttpTestingController);
    page = fixture.nativeElement;
    fixture.detectChanges();
  });

  afterEach(() => http.verify());

  afterEach(() => vi.useRealTimers());

  // Not whenStable(): one answer can start the next request, so it would wait forever.
  async function render() {
    if (vi.isFakeTimers()) {
      // With fake timers, a real wait would never end: move the fake clock by 0 ms instead.
      await vi.advanceTimersByTimeAsync(0);
    } else {
      await new Promise((done) => setTimeout(done));
    }
    fixture.detectChanges();
  }

  // Answer one waiting request, then update the screen.
  async function reply(url: string, body: object) {
    http.expectOne({ method: 'GET', url }).flush(body);
    if (url.endsWith('/analysis')) {
      const trends = url.replace('/analysis', '/trends');
      http.expectOne({ method: 'GET', url: trends }).flush(NO_TRENDS);
    }
    await render();
  }

  // Pretend that the user picked these files.
  function pick(...files: File[]) {
    const picker = page.querySelector<HTMLInputElement>('#pdf')!;
    Object.defineProperty(picker, 'files', { value: files, configurable: true });
    picker.dispatchEvent(new Event('change'));
    fixture.detectChanges();
  }

  // Pretend that the user pressed Upload.
  function submit() {
    page.querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true }));
    fixture.detectChanges();
  }

  // Pretend that the user picked these files and pressed Upload.
  function choose(...files: File[]) {
    pick(...files);
    submit();
  }

  it('shows the text of each page and flags pages without text', async () => {
    await reply(LIST, [DOCUMENT]);
    await reply(ANALYSIS, NOTHING);
    expect(page.querySelector('li')!.textContent).toContain('No readable text on page 2');

    page.querySelector<HTMLButtonElement>('li button')!.click();
    fixture.detectChanges();
    await reply(`${LIST}/doc-1/pages`, [
      { page_number: 1, text: 'Revenue 4,200,000' },
      { page_number: 2, text: '' },
    ]);
    const articles = page.querySelectorAll('article');
    expect(articles[0].textContent).toContain('Revenue 4,200,000');
    expect(articles[1].textContent).toContain('may be a scan');
  });

  // The text of the documents list, found inside the named Documents panel.
  function documentListText() {
    const list = page.querySelector('section.documents ul');
    expect(list).not.toBeNull();
    return list!.textContent!.replace(/\s+/g, ' ');
  }

  it('says when hidden text was removed from pages of a ready document', async () => {
    await reply(LIST, [{ ...DOCUMENT, pages_with_hidden_text: [3, 5] }]);
    await reply(ANALYSIS, NOTHING);
    expect(documentListText()).toContain('Hidden text removed from page 3, 5. Needs review.');
    // It is shown as a warning, under the "No readable text" line.
    const notes = Array.from(page.querySelectorAll('section.documents li p.error'));
    const texts = notes.map((note) => note.textContent!.trim().replace(/\s+/g, ' '));
    expect(texts).toEqual([
      'No readable text on page 2',
      'Hidden text removed from page 3, 5. Needs review.',
    ]);
  });

  it('says nothing about hidden text when no page had any', async () => {
    await reply(LIST, [DOCUMENT]);
    await reply(ANALYSIS, NOTHING);
    expect(documentListText()).toContain('statement.pdf');
    expect(documentListText()).not.toContain('Hidden text');
  });

  it('says nothing about hidden text while the document is not ready', async () => {
    await reply(LIST, [{ ...QUEUED, pages_with_hidden_text: [3] }]);
    await reply(ANALYSIS, { ...NOTHING, documents_processing: 1 });
    expect(documentListText()).toContain('statement.pdf');
    expect(documentListText()).not.toContain('Hidden text');
  });

  // The warning lines of the first document, as plain text.
  function documentNotes() {
    const notes = Array.from(page.querySelectorAll('section.documents li p.error'));
    const texts: string[] = [];
    for (const note of notes) {
      texts.push(note.textContent!.trim().replace(/\s+/g, ' '));
    }
    return texts;
  }

  it('says when several pages were read from a scan', async () => {
    await reply(LIST, [{ ...DOCUMENT, pages_without_text: [], pages_read_by_ocr: [1, 2, 3] }]);
    await reply(ANALYSIS, NOTHING);
    expect(documentNotes()).toEqual(['Pages 1, 2, 3 read from a scan (OCR). Check their figures.']);
  });

  it('says when one page was read from a scan', async () => {
    await reply(LIST, [{ ...DOCUMENT, pages_without_text: [], pages_read_by_ocr: [2] }]);
    await reply(ANALYSIS, NOTHING);
    expect(documentNotes()).toEqual(['Page 2 read from a scan (OCR). Check its figures.']);
  });

  it('says when several scanned pages were not read, without a second line for them', async () => {
    await reply(LIST, [
      { ...DOCUMENT, page_count: 22, pages_without_text: [21, 22], pages_without_ocr: [21, 22] },
    ]);
    await reply(ANALYSIS, NOTHING);
    // No "No readable text" line: every page in it is already named by the scan line.
    expect(documentNotes()).toEqual(['Pages 21, 22 look scanned but were not read.']);
  });

  it('says when one scanned page was not read', async () => {
    await reply(LIST, [
      { ...DOCUMENT, page_count: 21, pages_without_text: [21], pages_without_ocr: [21] },
    ]);
    await reply(ANALYSIS, NOTHING);
    expect(documentNotes()).toEqual(['Page 21 looks scanned but was not read.']);
  });

  it('keeps the other empty pages in the "No readable text" line', async () => {
    await reply(LIST, [
      { ...DOCUMENT, page_count: 22, pages_without_text: [2, 21, 22], pages_without_ocr: [21, 22] },
    ]);
    await reply(ANALYSIS, NOTHING);
    expect(documentNotes()).toEqual([
      'No readable text on page 2',
      'Pages 21, 22 look scanned but were not read.',
    ]);
  });

  it('shows both lines for a blank scan: it was read, and nothing was found', async () => {
    await reply(LIST, [{ ...DOCUMENT, pages_without_text: [2], pages_read_by_ocr: [2] }]);
    await reply(ANALYSIS, NOTHING);
    expect(documentNotes()).toEqual([
      'No readable text on page 2',
      'Page 2 read from a scan (OCR). Check its figures.',
    ]);
  });

  it('says nothing about scans when no page was scanned', async () => {
    await reply(LIST, [{ ...DOCUMENT, pages_without_text: [] }]);
    await reply(ANALYSIS, NOTHING);
    expect(documentListText()).toContain('statement.pdf');
    expect(documentListText()).not.toContain('scan');
    expect(documentNotes()).toEqual([]);
  });

  it('says nothing about scans while the document is not ready', async () => {
    await reply(LIST, [{ ...QUEUED, pages_read_by_ocr: [1], pages_without_ocr: [2] }]);
    await reply(ANALYSIS, { ...NOTHING, documents_processing: 1 });
    expect(documentListText()).toContain('statement.pdf');
    expect(documentListText()).not.toContain('scan');
  });

  it('uploads the chosen file, then refreshes the list and keeps the side panel closed', async () => {
    await reply(LIST, []);
    const file = new File(['%PDF-'], 'statement.pdf');
    choose(file);

    // The API answers 202 with a queued document: its pages are read later.
    const post = http.expectOne({ method: 'POST', url: LIST });
    expect((post.request.body as FormData).get('file')).toEqual(file);
    post.flush(QUEUED, { status: 202, statusText: 'Accepted' });
    await render();
    await reply(LIST, [QUEUED]);
    await reply(ANALYSIS, { ...NOTHING, documents_processing: 1 });
    expect(page.querySelector('[role=status]')!.textContent).toContain('statement.pdf uploaded');
    // The side panel would cover the list, where the progress is shown.
    expect(page.querySelector('#source')).toBeNull();
    http.expectNone(`${LIST}/doc-1/pages`);
  });

  it('loads the results again when another document is added', async () => {
    await reply(LIST, [DOCUMENT]);
    await reply(ANALYSIS, NOTHING);
    choose(new File(['%PDF-'], 'cash.pdf'));
    const added = { ...DOCUMENT, id: 'doc-2', filename: 'cash.pdf' };
    http.expectOne({ method: 'POST', url: LIST }).flush(added);
    await render();
    await reply(LIST, [DOCUMENT, added]);
    await reply(ANALYSIS, NOTHING);
  });

  it('opens the right file at the right page from a figure', async () => {
    document.body.append(page); // Only attached elements can take focus.
    const cash = { ...DOCUMENT, id: 'doc-2', filename: 'cash.pdf' };
    await reply(LIST, [DOCUMENT, cash]);
    const figure = {
      name: 'interest_paid',
      status: 'found',
      amount: '90000',
      currency: 'AED',
      year: 2025,
      period: null,
      document_id: 'doc-2',
      filename: 'cash.pdf',
      page_number: 2,
      problem: null,
    };
    await reply(ANALYSIS, { ...NOTHING, figures: [figure] });

    page.querySelector<HTMLButtonElement>('app-case-analysis .figures button')!.click();
    fixture.detectChanges();
    // While the pages load, the focus is already in the panel, so Escape closes it.
    expect(document.activeElement!.id).toBe('source');
    await reply(`${LIST}/doc-2/pages`, [
      { page_number: 1, text: 'Cover' },
      { page_number: 2, text: 'Interest paid 90,000' },
    ]);
    expect(document.activeElement!.id).toBe('page-2');
    expect(document.activeElement!.textContent).toContain('Interest paid 90,000');
  });

  it('opens a page for another tab, and gives the focus to the list when it closes', async () => {
    document.body.append(page); // Only attached elements can take focus.
    await reply(LIST, [DOCUMENT]);
    await reply(ANALYSIS, NOTHING);

    // A file that is not in the list, for example deleted in another window.
    fixture.componentInstance.openPage('doc-9', 1);
    await render();
    expect(page.querySelector('section.documents [role=alert]')!.textContent).toBe(PAGE_NOT_OPENED);
    expect(page.querySelector('#source')).toBeNull();
    expect(document.activeElement!.id).toBe('documents');
    // The list may be old, so it is loaded again.
    await reply(LIST, [DOCUMENT]);

    fixture.componentInstance.openPage('doc-1', 2);
    await render();
    // The file is in the list, so the list is not loaded again.
    http.expectNone(LIST);
    // The old message is gone.
    expect(page.querySelector('section.documents [role=alert]')!.textContent).toBe('');
    await reply(`${LIST}/doc-1/pages`, [
      { page_number: 1, text: 'Cover' },
      { page_number: 2, text: 'Revenue' },
    ]);
    expect(document.activeElement!.id).toBe('page-2');

    document.activeElement!.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }),
    );
    await render();
    expect(page.querySelector('#source')).toBeNull();
    // The button that asked for the page is on another tab, so the heading gets the focus.
    expect(document.activeElement!.id).toBe('documents');
  });

  it('tries again when a page whose text failed to load is asked for again', async () => {
    await reply(LIST, [DOCUMENT]);
    await reply(ANALYSIS, NOTHING);
    fixture.componentInstance.openPage('doc-1', 1);
    await render();
    http.expectOne(`${LIST}/doc-1/pages`).flush(DOWN, UNAVAILABLE);
    await render();
    expect(page.querySelector('.source')!.textContent).toContain('could not be loaded');

    fixture.componentInstance.openPage('doc-1', 1);
    await render();
    await reply(`${LIST}/doc-1/pages`, [{ page_number: 1, text: 'Cover' }]);
    expect(page.querySelector('.source')!.textContent).toContain('Cover');
    expect(page.querySelector('.source')!.textContent).not.toContain('could not be loaded');
  });

  it('clears "could not be opened" once the user opens the file in the list', async () => {
    await reply(LIST, [DOCUMENT]);
    await reply(ANALYSIS, NOTHING);
    fixture.componentInstance.openPage('doc-9', 1);
    await render();
    await reply(LIST, [DOCUMENT]);
    page.querySelector<HTMLButtonElement>('li button.document')!.click();
    await render();
    expect(page.querySelector('section.documents [role=alert]')!.textContent).toBe('');
    await reply(`${LIST}/doc-1/pages`, [{ page_number: 1, text: 'Cover' }]);
  });

  it('closes the side panel with Escape and gives the focus back', async () => {
    document.body.append(page); // Only attached elements can take focus.
    await reply(LIST, [DOCUMENT]);
    await reply(ANALYSIS, NOTHING);
    const opener = page.querySelector<HTMLButtonElement>('li button.document')!;
    opener.focus();
    opener.click();
    fixture.detectChanges();
    await reply(`${LIST}/doc-1/pages`, [{ page_number: 1, text: 'Revenue' }]);
    expect(document.activeElement!.id).toBe('source');

    document.activeElement!.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }),
    );
    await render();
    expect(page.querySelector('#source')).toBeNull();
    expect(document.activeElement).toBe(opener);
  });

  it('shows the reason the API gives for refusing a file', async () => {
    await reply(LIST, []);
    choose(new File(['x'], 'notes.pdf'));
    http
      .expectOne({ method: 'POST', url: LIST })
      .flush({ detail: 'The file is not a PDF.' }, { status: 422, statusText: 'Invalid' });
    await render();
    expect(page.querySelector('[role=alert]')!.textContent).toContain('The file is not a PDF.');
  });

  it('uploads several files in order, and one refused file does not stop the rest', async () => {
    await reply(LIST, []);
    choose(...['1.pdf', '2.pdf', '3.pdf'].map((name) => new File(['%PDF-'], name)));
    const post = () => http.expectOne({ method: 'POST', url: LIST });
    const button = page.querySelector<HTMLButtonElement>('form button')!;

    expect(button.textContent).toContain('Uploading 1 of 3');
    expect(button.disabled).toBe(true);
    post().flush({ ...DOCUMENT, id: 'doc-1' });
    await render();
    post().flush(
      { detail: 'This file is already attached to the case.' },
      { status: 409, statusText: 'Conflict' },
    );
    await render();
    const last = post();
    expect((last.request.body.get('file') as File).name).toBe('3.pdf');
    last.flush({ ...DOCUMENT, id: 'doc-3' });
    await render();

    expect(page.querySelector('[role=status]')!.textContent).toBe('2 files uploaded.');
    expect(page.querySelector('[role=alert]')!.textContent).toBe(
      '2.pdf: This file is already attached to the case.',
    );
    await reply(LIST, [DOCUMENT]);
    await reply(ANALYSIS, NOTHING);
  });

  it('does not send a file that is too big', async () => {
    await reply(LIST, []);
    choose(new File([new Uint8Array(10 * 1024 * 1024 + 1)], 'big.pdf'));
    await render();
    http.expectNone({ method: 'POST', url: LIST });
    expect(page.querySelector('[role=alert]')!.textContent).toContain('larger than 10 MB');
  });

  // Found in a review: a PDF picked for Company A was sent to Company B.
  it('forgets the picked file when another case is opened', async () => {
    await reply(LIST, []);
    pick(new File(['%PDF-'], 'company-a.pdf'));
    expect(page.querySelector('label[for=pdf]')!.textContent).toContain('company-a.pdf');

    const spy = vi.fn();
    const picker = page.querySelector<HTMLInputElement>('#pdf')!;
    Object.defineProperty(picker, 'value', { set: spy, get: () => '', configurable: true });

    fixture.componentRef.setInput('case', { ...CASE, id: 'case-2', company_name: 'Company B' });
    fixture.detectChanges();
    await reply('/api/cases/case-2/documents', []);

    // The native file picker and the file name on the screen are both cleared.
    expect(spy).toHaveBeenCalledWith('');
    expect(page.querySelector('label[for=pdf]')!.textContent).toContain('Choose PDFs');

    // Pressing Upload now sends nothing to Company B.
    submit();
    http.expectNone({ method: 'POST', url: '/api/cases/case-2/documents' });
    http.expectNone({ method: 'POST', url: LIST });
    expect(page.querySelector('[role=alert]')!.textContent).toContain('Choose a PDF file first.');
  });

  // --- Deleting a document ---

  const CASH: CaseDocument = { ...DOCUMENT, id: 'doc-2', filename: 'cash.pdf' };

  // Find a button by its visible text, such as 'Yes'.
  function button(text: string) {
    const buttons = Array.from(page.querySelectorAll<HTMLButtonElement>('button'));
    return buttons.find((item) => item.textContent!.trim() === text);
  }

  // The Delete buttons of all rows, in order.
  function deleteButtons() {
    return Array.from(page.querySelectorAll<HTMLButtonElement>('button.delete'));
  }

  // Show two documents, then press Delete on the first one and "Yes".
  async function deleteFirstOfTwo() {
    await reply(LIST, [DOCUMENT, CASH]);
    await reply(ANALYSIS, NOTHING);
    deleteButtons()[0].click();
    fixture.detectChanges();
    button('Yes')!.click();
    fixture.detectChanges();
    return http.expectOne({ method: 'DELETE', url: `${LIST}/doc-1` });
  }

  it('asks "Yes / No" in the row, and "No" deletes nothing', async () => {
    document.body.append(page); // Only attached elements can take focus.
    await reply(LIST, [DOCUMENT]);
    await reply(ANALYSIS, NOTHING);

    deleteButtons()[0].click();
    fixture.detectChanges();
    await render();
    expect(page.querySelector('li')!.textContent).toContain('Delete this file?');
    expect(document.activeElement).toBe(button('No'));

    button('No')!.click();
    fixture.detectChanges();
    await render();
    http.expectNone({ method: 'DELETE', url: `${LIST}/doc-1` });
    expect(page.querySelector('li')!.textContent).not.toContain('Delete this file?');
    // The focus goes back to the row's Delete button.
    expect(document.activeElement).toBe(deleteButtons()[0]);
    page.remove();
  });

  it('asks in one row at a time', async () => {
    await reply(LIST, [DOCUMENT, CASH]);
    await reply(ANALYSIS, NOTHING);
    deleteButtons()[0].click();
    fixture.detectChanges();
    // The second row still has its Delete button. Pressing it moves the question there.
    deleteButtons()[0].click();
    fixture.detectChanges();
    const rows = page.querySelectorAll('li');
    expect(rows[0].textContent).not.toContain('Delete this file?');
    expect(rows[1].textContent).toContain('Delete this file?');
    expect(page.querySelectorAll('.confirm').length).toBe(1);
  });

  it('forgets the question when another case is opened', async () => {
    await reply(LIST, [DOCUMENT]);
    await reply(ANALYSIS, NOTHING);
    deleteButtons()[0].click();
    fixture.detectChanges();

    fixture.componentRef.setInput('case', { ...CASE, id: 'case-2' });
    fixture.detectChanges();
    await reply('/api/cases/case-2/documents', [{ ...DOCUMENT, case_id: 'case-2' }]);
    await reply('/api/cases/case-2/analysis', NOTHING);
    expect(page.querySelector('.confirm')).toBeNull();
  });

  it('deletes after "Yes", then loads the list and the results again', async () => {
    document.body.append(page);
    // Open the text of the file that will be deleted.
    await reply(LIST, [DOCUMENT, CASH]);
    await reply(ANALYSIS, NOTHING);
    page.querySelector<HTMLButtonElement>('li button.document')!.click();
    fixture.detectChanges();
    await reply(`${LIST}/doc-1/pages`, [{ page_number: 1, text: 'Revenue' }]);
    expect(page.querySelector('#source')).not.toBeNull();

    deleteButtons()[0].click();
    fixture.detectChanges();
    button('Yes')!.click();
    fixture.detectChanges();
    const request = http.expectOne({ method: 'DELETE', url: `${LIST}/doc-1` });

    // While the delete runs, every Delete, Yes and No button and the upload are disabled.
    expect(button('Yes')!.disabled).toBe(true);
    expect(button('No')!.disabled).toBe(true);
    expect(deleteButtons()[0].disabled).toBe(true);
    expect(button('Upload')!.disabled).toBe(true);

    request.flush(null, { status: 204, statusText: 'No Content' });
    await render();
    await reply(LIST, [CASH]);
    await reply(ANALYSIS, NOTHING);
    expect(page.querySelectorAll('li').length).toBe(1);
    // The text of the deleted file is gone, and the focus is on the Documents heading.
    expect(page.querySelector('#source')).toBeNull();
    expect(document.activeElement!.id).toBe('documents');
    expect(page.querySelector('[role=status]')!.textContent).toBe('statement.pdf deleted.');
    expect(button('Upload')!.disabled).toBe(false);
    page.remove();
  });

  it('keeps the row and shows an error when the delete fails', async () => {
    const request = await deleteFirstOfTwo();
    request.flush(null, { status: 500, statusText: 'Server Error' });
    await render();
    expect(page.querySelector('[role=alert]')!.textContent).toBe(
      'Could not delete the file. Please try again.',
    );
    expect(page.querySelectorAll('li').length).toBe(2);
    // The list is not loaded again, and the buttons work again.
    http.expectNone({ method: 'GET', url: LIST });
    expect(button('Yes')!.disabled).toBe(false);
  });

  it('says to try the delete again in a minute when the database is down', async () => {
    const request = await deleteFirstOfTwo();
    request.flush(DOWN, UNAVAILABLE);
    await render();
    expect(page.querySelector('[role=alert]')!.textContent).toBe(
      `Could not delete the file. ${DOWN.detail}`,
    );
  });

  // Found in a review: after a failed try, a successful "Yes" still showed the old error.
  it('shows only the success message when "Yes" works after a failed try', async () => {
    const failing = await deleteFirstOfTwo();
    failing.flush(null, { status: 500, statusText: 'Server Error' });
    await render();
    expect(page.querySelector('[role=alert]')!.textContent).toBe(
      'Could not delete the file. Please try again.',
    );

    // The question is still shown, so the user presses "Yes" again.
    button('Yes')!.click();
    fixture.detectChanges();
    const retry = http.expectOne({ method: 'DELETE', url: `${LIST}/doc-1` });
    retry.flush(null, { status: 204, statusText: 'No Content' });
    await render();
    await reply(LIST, [CASH]);
    await reply(ANALYSIS, NOTHING);

    expect(page.querySelector('[role=alert]')!.textContent).toBe('');
    expect(page.querySelector('[role=status]')!.textContent).toBe('statement.pdf deleted.');
  });

  it('keeps the picked file during a delete, and upload() sends nothing until it ends', async () => {
    pick(new File(['%PDF-'], 'more.pdf'));
    const request = await deleteFirstOfTwo();
    // The picked file is still shown while the delete runs.
    expect(page.querySelector('label[for=pdf]')!.textContent).toContain('more.pdf');
    // Submitting the form skips the disabled button, so only the guard in upload() stops it.
    submit();
    http.expectNone({ method: 'POST', url: LIST });

    request.flush(null, { status: 500, statusText: 'Server Error' });
    await render();
    expect(page.querySelector('label[for=pdf]')!.textContent).toContain('more.pdf');
  });

  it('reloads the list without an error when the file was already deleted (404)', async () => {
    const request = await deleteFirstOfTwo();
    request.flush({ detail: 'Document not found' }, { status: 404, statusText: 'Not Found' });
    await render();
    await reply(LIST, [CASH]);
    await reply(ANALYSIS, NOTHING);
    expect(page.querySelector('[role=alert]')!.textContent).toBe('');
    expect(page.querySelectorAll('li').length).toBe(1);
  });

  it('shows nothing on the new case when the delete ends after switching case', async () => {
    const request = await deleteFirstOfTwo();
    fixture.componentRef.setInput('case', { ...CASE, id: 'case-2' });
    fixture.detectChanges();
    await reply('/api/cases/case-2/documents', []);

    request.flush(null, { status: 500, statusText: 'Server Error' });
    await render();
    expect(page.querySelector('[role=alert]')!.textContent).toBe('');
    expect(page.querySelector('[role=status]')!.textContent).toBe('');
    // The old case's list is not asked for again.
    http.expectNone({ method: 'GET', url: LIST });
  });

  it('shows nothing on the new case when a delete succeeds after switching case', async () => {
    const request = await deleteFirstOfTwo();
    fixture.componentRef.setInput('case', { ...CASE, id: 'case-2' });
    fixture.detectChanges();
    await reply('/api/cases/case-2/documents', []);

    request.flush(null, { status: 204, statusText: 'No Content' });
    await render();
    expect(page.querySelector('[role=status]')!.textContent).toBe('');
    http.expectNone({ method: 'GET', url: LIST });
    http.expectNone({ method: 'GET', url: '/api/cases/case-2/documents' });
  });

  it('disables every Delete button during an upload', async () => {
    await reply(LIST, [DOCUMENT, CASH]);
    await reply(ANALYSIS, NOTHING);
    choose(new File(['%PDF-'], 'more.pdf'));
    expect(deleteButtons().length).toBe(2);
    for (const item of deleteButtons()) {
      expect(item.disabled).toBe(true);
    }
    const added = { ...DOCUMENT, id: 'doc-3' };
    http.expectOne({ method: 'POST', url: LIST }).flush(added);
    await render();
    await reply(LIST, [DOCUMENT, CASH, added]);
    await reply(ANALYSIS, NOTHING);
    for (const item of deleteButtons()) {
      expect(item.disabled).toBe(false);
    }
  });

  // --- Background reading: status labels, polling and the page viewer ---

  const PROCESSING: CaseDocument = { ...QUEUED, status: 'processing', tries: 1 };
  const FAILED: CaseDocument = {
    ...QUEUED,
    id: 'doc-9',
    filename: 'broken.pdf',
    status: 'failed',
    error: 'The PDF is damaged.',
    tries: 1,
  };
  const STILL_PROCESSING = 'Still processing. Refresh to check again.';
  const REFRESH_FAILED = 'Could not refresh the list. Trying again…';

  // The row of the list that shows this file name.
  function row(filename: string) {
    const rows = Array.from(page.querySelectorAll<HTMLElement>('section.documents li'));
    const found = rows.find((item) => item.textContent!.includes(filename));
    if (found === undefined) {
      throw new Error(`No row for ${filename}`);
    }
    return found;
  }

  // The area at the bottom that shows the text of the opened file.
  function viewer() {
    return page.querySelector<HTMLElement>('section.source')!;
  }

  // Move the fake clock on, then update the screen.
  async function wait(milliseconds: number) {
    await vi.advanceTimersByTimeAsync(milliseconds);
    fixture.detectChanges();
  }

  it('shows "Processing…" without a page count, and the reason for a failed file', async () => {
    const cash = { ...PROCESSING, id: 'doc-2', filename: 'cash.pdf' };
    await reply(LIST, [QUEUED, cash, FAILED]);
    await reply(ANALYSIS, NOTHING);

    expect(row('statement.pdf').textContent).toContain('Processing…');
    expect(row('statement.pdf').textContent).not.toMatch(/page/);
    expect(row('cash.pdf').textContent).toContain('Processing…');
    expect(row('broken.pdf').textContent).toContain('Could not be processed: The PDF is damaged.');
    expect(row('broken.pdf').textContent).not.toContain('Processing…');
    // A failed file can still be deleted.
    expect(row('broken.pdf').querySelector('button.delete')).not.toBeNull();
  });

  it('shows the page count and no "Processing…" for a ready file', async () => {
    await reply(LIST, [DOCUMENT]);
    await reply(ANALYSIS, NOTHING);
    expect(row('statement.pdf').textContent).toContain('2 pages');
    expect(row('statement.pdf').textContent).not.toContain('Processing…');
  });

  it('asks for the list every 2 seconds while a file is unfinished, then stops', async () => {
    vi.useFakeTimers();
    await reply(LIST, [QUEUED]);
    await reply(ANALYSIS, { ...NOTHING, documents_processing: 1 });

    // Not before 2 seconds.
    await wait(1999);
    http.expectNone({ method: 'GET', url: LIST });
    await wait(1);
    await reply(LIST, [PROCESSING]);
    expect(row('statement.pdf').textContent).toContain('Processing…');

    await wait(2000);
    await reply(LIST, [DOCUMENT]);
    // It became ready: the label goes, the page count shows, and the results load again.
    await reply(ANALYSIS, NOTHING);
    expect(row('statement.pdf').textContent).toContain('2 pages');
    expect(row('statement.pdf').textContent).not.toContain('Processing…');

    // Nothing is unfinished any more: no more polling.
    await wait(10000);
    http.expectNone({ method: 'GET', url: LIST });
  });

  it('keeps the list and polls again after a poll that failed', async () => {
    vi.useFakeTimers();
    await reply(LIST, [QUEUED]);
    await reply(ANALYSIS, NOTHING);

    // One poll fails: the last list stays, with a short note instead of the full error.
    await wait(2000);
    http
      .expectOne({ method: 'GET', url: LIST })
      .flush('down', { status: 500, statusText: 'Server Error' });
    await render();
    const documents = page.querySelector('section.documents')!;
    expect(row('statement.pdf').textContent).toContain('Processing…');
    expect(documents.textContent).toContain(REFRESH_FAILED);
    expect(documents.textContent).not.toContain('Documents could not be loaded');
    // The results stay too, and do not load again.
    expect(page.querySelector('app-case-analysis')).not.toBeNull();
    http.expectNone({ method: 'GET', url: ANALYSIS });

    // The next poll works: the file is ready and the note goes away.
    await wait(2000);
    await reply(LIST, [DOCUMENT]);
    await reply(ANALYSIS, NOTHING);
    expect(row('statement.pdf').textContent).toContain('2 pages');
    expect(documents.textContent).not.toContain(REFRESH_FAILED);
  });

  it('keeps polling after several failed polls, and still stops after 5 minutes', async () => {
    vi.useFakeTimers();
    await reply(LIST, [QUEUED]);
    await reply(ANALYSIS, NOTHING);

    // Every poll fails for 5 minutes.
    for (let i = 1; i < 150; i++) {
      await wait(2000);
      http
        .expectOne({ method: 'GET', url: LIST })
        .flush('down', { status: 500, statusText: 'Server Error' });
      await render();
    }
    await wait(2000);
    http.expectNone({ method: 'GET', url: LIST });
    const documents = page.querySelector('section.documents')!;
    expect(documents.textContent).toContain(STILL_PROCESSING);
    // It no longer says it is trying again, because it is not.
    expect(documents.textContent).not.toContain(REFRESH_FAILED);
    await wait(60000);
    http.expectNone({ method: 'GET', url: LIST });
  });

  it('shows the full error when the first load of the list fails', async () => {
    vi.useFakeTimers();
    http
      .expectOne({ method: 'GET', url: LIST })
      .flush('down', { status: 500, statusText: 'Server Error' });
    await render();
    const documents = page.querySelector('section.documents')!;
    expect(documents.textContent).toContain('Documents could not be loaded');
    expect(documents.textContent).not.toContain(REFRESH_FAILED);
    await wait(10000);
    http.expectNone({ method: 'GET', url: LIST });
  });

  it('says to try again in a minute when the database is down', async () => {
    http.expectOne({ method: 'GET', url: LIST }).flush(DOWN, UNAVAILABLE);
    await render();
    expect(page.querySelector('section.documents [role=alert]')!.textContent).toBe(
      `Documents could not be loaded. ${DOWN.detail}`,
    );
  });

  it('says to try again in a minute after too many requests (429)', async () => {
    const detail = 'Too many requests. Please try again in a minute.';
    http
      .expectOne({ method: 'GET', url: LIST })
      .flush({ detail }, { status: 429, statusText: 'Too Many Requests' });
    await render();
    expect(page.querySelector('section.documents [role=alert]')!.textContent).toBe(
      `Documents could not be loaded. ${detail}`,
    );
  });

  it('does not poll when every file is ready or failed', async () => {
    vi.useFakeTimers();
    await reply(LIST, [DOCUMENT, FAILED]);
    await reply(ANALYSIS, NOTHING);
    await wait(10000);
    http.expectNone({ method: 'GET', url: LIST });
  });

  it('stops polling the old case when another case is opened', async () => {
    vi.useFakeTimers();
    await reply(LIST, [QUEUED]);
    await reply(ANALYSIS, NOTHING);

    fixture.componentRef.setInput('case', { ...CASE, id: 'case-2' });
    fixture.detectChanges();
    await reply('/api/cases/case-2/documents', []);
    await wait(10000);
    http.expectNone({ method: 'GET', url: LIST });
    http.expectNone({ method: 'GET', url: '/api/cases/case-2/documents' });
  });

  it('polls the new case when it has an unfinished file', async () => {
    vi.useFakeTimers();
    await reply(LIST, [DOCUMENT]);
    await reply(ANALYSIS, NOTHING);

    fixture.componentRef.setInput('case', { ...CASE, id: 'case-2' });
    fixture.detectChanges();
    const other = { ...QUEUED, case_id: 'case-2' };
    await reply('/api/cases/case-2/documents', [other]);
    await reply('/api/cases/case-2/analysis', NOTHING);
    await wait(2000);
    await reply('/api/cases/case-2/documents', [other]);
    http.expectNone({ method: 'GET', url: LIST });
  });

  it('does not poll during a delete, and goes on after it', async () => {
    vi.useFakeTimers();
    await reply(LIST, [QUEUED, CASH]);
    await reply(ANALYSIS, NOTHING);

    // Delete the ready file while the other one is still queued.
    deleteButtons()[1].click();
    fixture.detectChanges();
    button('Yes')!.click();
    fixture.detectChanges();
    const request = http.expectOne({ method: 'DELETE', url: `${LIST}/doc-2` });
    await wait(6000);
    http.expectNone({ method: 'GET', url: LIST });

    // The delete works: the list loads once, and polling goes on.
    request.flush(null, { status: 204, statusText: 'No Content' });
    await render();
    await reply(LIST, [QUEUED]);
    await reply(ANALYSIS, NOTHING);
    await wait(2000);
    await reply(LIST, [QUEUED]);
  });

  it('goes on polling after a delete that failed', async () => {
    vi.useFakeTimers();
    await reply(LIST, [QUEUED, CASH]);
    await reply(ANALYSIS, NOTHING);
    deleteButtons()[1].click();
    fixture.detectChanges();
    button('Yes')!.click();
    fixture.detectChanges();
    const request = http.expectOne({ method: 'DELETE', url: `${LIST}/doc-2` });
    await wait(3000);
    http.expectNone({ method: 'GET', url: LIST });

    request.flush(null, { status: 500, statusText: 'Server Error' });
    await render();
    await wait(2000);
    await reply(LIST, [QUEUED, CASH]);
  });

  it('stops after 5 minutes and says so, and a new upload starts again', async () => {
    vi.useFakeTimers();
    await reply(LIST, [QUEUED]);
    await reply(ANALYSIS, NOTHING);

    // 5 minutes are 150 polls of 2 seconds. The file never becomes ready.
    for (let i = 1; i < 150; i++) {
      await wait(2000);
      await reply(LIST, [QUEUED]);
    }
    expect(page.textContent).not.toContain(STILL_PROCESSING);
    await wait(2000);
    http.expectNone({ method: 'GET', url: LIST });
    expect(page.querySelector('section.documents')!.textContent).toContain(STILL_PROCESSING);
    await wait(60000);
    http.expectNone({ method: 'GET', url: LIST });

    // A new upload polls for another 5 minutes, and the message goes away.
    choose(new File(['%PDF-'], 'cash.pdf'));
    const added = { ...QUEUED, id: 'doc-2', filename: 'cash.pdf' };
    http.expectOne({ method: 'POST', url: LIST }).flush(added);
    await render();
    await reply(LIST, [QUEUED, added]);
    await reply(ANALYSIS, NOTHING);
    expect(page.textContent).not.toContain(STILL_PROCESSING);
    await wait(2000);
    await reply(LIST, [QUEUED, added]);
  });

  it('starts the 5 minutes again when another case is opened', async () => {
    vi.useFakeTimers();
    await reply(LIST, [QUEUED]);
    await reply(ANALYSIS, NOTHING);
    // 4 minutes on case-1.
    for (let i = 0; i < 120; i++) {
      await wait(2000);
      await reply(LIST, [QUEUED]);
    }

    fixture.componentRef.setInput('case', { ...CASE, id: 'case-2' });
    fixture.detectChanges();
    const other = { ...QUEUED, case_id: 'case-2' };
    const otherList = '/api/cases/case-2/documents';
    await reply(otherList, [other]);
    await reply('/api/cases/case-2/analysis', NOTHING);
    // 2 more minutes: case-2 is still polled, because its 5 minutes started at the change.
    for (let i = 0; i < 60; i++) {
      await wait(2000);
      await reply(otherList, [other]);
    }
    expect(page.textContent).not.toContain(STILL_PROCESSING);
  });

  it('shows "Pages are not ready yet." and loads the pages when the file becomes ready', async () => {
    vi.useFakeTimers();
    await reply(LIST, [QUEUED]);
    await reply(ANALYSIS, NOTHING);
    row('statement.pdf').querySelector<HTMLButtonElement>('button.document')!.click();
    fixture.detectChanges();
    await render();
    expect(viewer().textContent).toContain('Pages are not ready yet.');
    http.expectNone(`${LIST}/doc-1/pages`);

    // Still processing: still no pages request.
    await wait(2000);
    await reply(LIST, [PROCESSING]);
    http.expectNone(`${LIST}/doc-1/pages`);
    expect(viewer().textContent).toContain('Pages are not ready yet.');

    // Ready: the pages load by themselves.
    await wait(2000);
    await reply(LIST, [DOCUMENT]);
    await reply(ANALYSIS, NOTHING);
    await reply(`${LIST}/doc-1/pages`, [{ page_number: 1, text: 'Revenue 4,200,000' }]);
    expect(viewer().textContent).toContain('Revenue 4,200,000');
    expect(viewer().textContent).not.toContain('Pages are not ready yet.');
  });

  it('does not load the open file again while another file is still processing', async () => {
    vi.useFakeTimers();
    const cash = { ...PROCESSING, id: 'doc-2', filename: 'cash.pdf' };
    await reply(LIST, [DOCUMENT, cash]);
    await reply(ANALYSIS, { ...NOTHING, documents_processing: 1 });
    row('statement.pdf').querySelector<HTMLButtonElement>('button.document')!.click();
    fixture.detectChanges();
    await reply(`${LIST}/doc-1/pages`, [{ page_number: 1, text: 'Revenue 4,200,000' }]);
    expect(viewer().textContent).toContain('Revenue 4,200,000');

    // Three polls: each one sends a new list, but the open file has not changed.
    // Like the real API, each answer holds new objects, so we send copies.
    for (let poll = 0; poll < 3; poll++) {
      await wait(2000);
      await reply(LIST, [{ ...DOCUMENT }, { ...cash }]);
      // Its pages are not asked for again, and its text stays on the screen.
      http.expectNone(`${LIST}/doc-1/pages`);
      expect(viewer().textContent).toContain('Revenue 4,200,000');
    }
  });

  it('shows the reason instead of pages for a failed file', async () => {
    await reply(LIST, [FAILED]);
    await reply(ANALYSIS, NOTHING);
    row('broken.pdf').querySelector<HTMLButtonElement>('button.document')!.click();
    fixture.detectChanges();
    await render();
    expect(viewer().textContent).toContain('Could not be processed: The PDF is damaged.');
    expect(viewer().textContent).not.toContain('Pages are not ready yet.');
    http.expectNone(`${LIST}/doc-9/pages`);
  });
});
