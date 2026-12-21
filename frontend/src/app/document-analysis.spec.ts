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
    { name: 'net_profit_margin', formula: 'A ÷ B', unit: 'percent', value: '13.33', problem: null },
    {
      name: 'debt_to_equity',
      formula: 'C ÷ D',
      unit: 'times',
      value: null,
      problem: 'Needs a clear figure for: total equity.',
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
  expect(ratios.rows[0].textContent).toContain('13.33%');
  expect(ratios.rows[1].textContent).toContain('Needs a clear figure for: total equity.');
  expect(figures.rows[0].textContent).toContain('AED 4,200,000.00');
  expect(figures.rows[0].querySelector('a')!.getAttribute('href')).toBe('#page-2');
  expect(figures.rows[1].textContent).toContain('Not found in this document.');
  expect(page.querySelector('[role=alert]')!.textContent).toContain('Check the document');
});
