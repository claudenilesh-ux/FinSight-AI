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
});
