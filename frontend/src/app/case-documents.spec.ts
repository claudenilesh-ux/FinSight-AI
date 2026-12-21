import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { CaseDocuments } from './case-documents';
import { CaseDocument, CreditCase } from './cases-api';

const CASE: CreditCase = {
  id: 'case-1',
  company_name: 'Dubai Star Trading LLC',
  requested_amount: '250000.50',
  currency: 'AED',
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

  async function reply(url: string, body: object) {
    http.expectOne({ method: 'GET', url }).flush(body);
    await fixture.whenStable();
    fixture.detectChanges();
  }

  function choose(file: File) {
    const picker = page.querySelector<HTMLInputElement>('#pdf')!;
    Object.defineProperty(picker, 'files', { value: [file], configurable: true });
    page.querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true }));
    fixture.detectChanges();
  }

  it('shows the text of each page and flags pages without text', async () => {
    await reply(LIST, [DOCUMENT]);
    expect(page.querySelector('li')!.textContent).toContain('No readable text on page 2');

    page.querySelector<HTMLButtonElement>('li button')!.click();
    fixture.detectChanges();
    http.expectOne(`${LIST}/doc-1/analysis`).flush({ figures: [], ratios: [], warnings: [] });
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
    fixture.detectChanges();
    http.expectOne({ method: 'GET', url: LIST }).flush([DOCUMENT]);
    http.expectOne(`${LIST}/doc-1/analysis`).flush({ figures: [], ratios: [], warnings: [] });
    await reply(`${LIST}/doc-1/pages`, [{ page_number: 1, text: 'Revenue' }]);
    expect(page.querySelector('[role=status]')!.textContent).toContain('statement.pdf uploaded');
  });

  it('shows the reason the API gives for refusing a file', async () => {
    await reply(LIST, []);
    choose(new File(['x'], 'notes.pdf'));
    http
      .expectOne({ method: 'POST', url: LIST })
      .flush({ detail: 'The file is not a PDF.' }, { status: 422, statusText: 'Invalid' });
    fixture.detectChanges();
    expect(page.querySelector('[role=alert]')!.textContent).toContain('The file is not a PDF.');
  });

  it('does not send a file that is too big', async () => {
    await reply(LIST, []);
    choose(new File([new Uint8Array(10 * 1024 * 1024 + 1)], 'big.pdf'));
    http.expectNone({ method: 'POST', url: LIST });
    expect(page.querySelector('[role=alert]')!.textContent).toContain('larger than 10 MB');
  });
});
