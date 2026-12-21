// Tests for uploading PDFs and showing their text. The API's answers are made up.

import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { CaseDocuments } from './case-documents';
import { CaseDocument, CreditCase } from '../api/cases-api';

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
  uploaded_at: '2026-12-21T05:40:00Z',
};
const LIST = '/api/cases/case-1/documents';
const ANALYSIS = '/api/cases/case-1/analysis';
const NOTHING = { documents: [], figures: [], ratios: [], warnings: [] };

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

  // Not whenStable(): one answer can start the next request, so it would wait forever.
  async function render() {
    await new Promise((done) => setTimeout(done));
    fixture.detectChanges();
  }

  // Answer one waiting request, then update the screen.
  async function reply(url: string, body: object) {
    http.expectOne({ method: 'GET', url }).flush(body);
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

  it('uploads the chosen file, then refreshes the list and opens the text', async () => {
    await reply(LIST, []);
    const file = new File(['%PDF-'], 'statement.pdf');
    choose(file);

    const post = http.expectOne({ method: 'POST', url: LIST });
    expect((post.request.body as FormData).get('file')).toEqual(file);
    post.flush(DOCUMENT);
    await render();
    await reply(LIST, [DOCUMENT]);
    await reply(ANALYSIS, NOTHING);
    await reply(`${LIST}/doc-1/pages`, [{ page_number: 1, text: 'Revenue' }]);
    expect(page.querySelector('[role=status]')!.textContent).toContain('statement.pdf uploaded');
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
    await reply(`${LIST}/doc-2/pages`, []);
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

    page.querySelector<HTMLButtonElement>('app-case-analysis button')!.click();
    fixture.detectChanges();
    await reply(`${LIST}/doc-2/pages`, [
      { page_number: 1, text: 'Cover' },
      { page_number: 2, text: 'Interest paid 90,000' },
    ]);
    expect(document.activeElement!.id).toBe('page-2');
    expect(document.activeElement!.textContent).toContain('Interest paid 90,000');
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
    await reply(`${LIST}/doc-3/pages`, []);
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
    http.expectOne({ method: 'POST', url: LIST }).flush({ ...DOCUMENT, id: 'doc-3' });
    await render();
    await reply(LIST, [DOCUMENT, CASH]);
    await reply(ANALYSIS, NOTHING);
    await reply(`${LIST}/doc-3/pages`, []);
    for (const item of deleteButtons()) {
      expect(item.disabled).toBe(false);
    }
  });
});
