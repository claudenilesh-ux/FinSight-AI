import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { Analysis, CaseDocument } from './cases-api';
import { DocumentAnalysis } from './document-analysis';

const ANALYSIS: Analysis = {
  figures: [
    {
      name: 'revenue',
      status: 'found',
      amount: '4200000',
      currency: 'AED',
      year: 2025,
      page_number: 2,
      problem: null,
    },
    {
      name: 'total_equity',
      status: 'missing',
      amount: null,
      currency: null,
      year: null,
      page_number: null,
      problem: 'Not found in this document.',
    },
  ],
  ratios: [
    {
      name: 'overdue_share',
      question: 'Are its customers paying late?',
      formula: 'A ÷ B',
      unit: 'percent',
      value: '12.50',
      problem: null,
      limit: 'At most 10%',
      needs_review: true,
    },
    {
      name: 'current_ratio',
      question: 'Can it pay its bills?',
      formula: 'E ÷ F',
      unit: 'times',
      value: '2.33',
      problem: null,
      limit: 'At least 1.20 times',
      needs_review: false,
    },
    {
      name: 'debt_to_equity',
      question: 'Does it depend heavily on loans?',
      formula: 'C ÷ D',
      unit: 'times',
      value: null,
      problem: 'Needs a clear figure for: total equity.',
      limit: null,
      needs_review: null,
    },
  ],
  warnings: ['Check the document before using these ratios.'],
};

it('shows results with their source page, and the reason when there is no result', async () => {
  TestBed.configureTestingModule({
    imports: [DocumentAnalysis],
    providers: [provideHttpClient(), provideHttpClientTesting()],
  });
  const fixture = TestBed.createComponent(DocumentAnalysis);
  fixture.componentRef.setInput('document', { id: 'doc-1', case_id: 'case-1' } as CaseDocument);
  fixture.detectChanges();
  TestBed.inject(HttpTestingController)
    .expectOne('/api/cases/case-1/documents/doc-1/analysis')
    .flush(ANALYSIS);
  await fixture.whenStable();
  fixture.detectChanges();

  const page: HTMLElement = fixture.nativeElement;
  const [ratios, figures] = page.querySelectorAll('tbody');
  expect(ratios.rows[0].textContent).toContain('Are its customers paying late?');
  expect(ratios.rows[0].textContent).toContain('12.50%');
  expect(ratios.rows[0].textContent).toContain('Needs review');
  expect(ratios.rows[1].textContent).toContain('Within limit');
  expect(ratios.rows[2].textContent).toContain('Needs a clear figure for: total equity.');
  expect(ratios.rows[2].textContent).not.toMatch(/Within limit|Needs review/);
  expect(figures.rows[0].textContent).toContain('AED 4,200,000.00');
  expect(figures.rows[0].querySelector('a')!.getAttribute('href')).toBe('#page-2');
  expect(figures.rows[1].textContent).toContain('Not found in this document.');
  expect(page.querySelector('[role=alert]')!.textContent).toContain('Check the document');
});
