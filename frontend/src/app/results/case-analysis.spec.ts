// Test for the results tables. The API's answer is made up.

import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { CaseAnalysis } from './case-analysis';
import { Analysis, CaseDocument, Figure } from '../api/cases-api';

// One ratio needs review, one is within its limit and one could not be calculated.
const ANALYSIS: Analysis = {
  documents: [
    {
      document_id: 'doc-1',
      filename: 'profit.pdf',
      document_type: 'financial_statement',
      company_found: 'Dubai Star Trading LLC',
      ownership: 'verified',
      use_for_calculations: true,
      use_for_questions: 'yes',
      problem: null,
    },
    {
      document_id: 'doc-2',
      filename: 'other.pdf',
      document_type: 'balance_sheet',
      company_found: 'Al Noor Foods LLC',
      ownership: 'mismatch',
      use_for_calculations: false,
      use_for_questions: 'no',
      problem: 'It names Al Noor Foods LLC, not Dubai Star Trading LLC.',
    },
  ],
  figures: [
    {
      name: 'revenue',
      status: 'found',
      amount: '4200000',
      currency: 'AED',
      year: 2025,
      period: {
        measurement: 'period',
        frequency: 'annual',
        financial_year: 2025,
        start: '2025-01-01',
        end: '2025-12-31',
      },
      document_id: 'doc-1',
      filename: 'profit.pdf',
      page_number: 2,
      problem: null,
    },
    {
      name: 'total_equity',
      status: 'missing',
      amount: null,
      currency: null,
      year: null,
      period: null,
      document_id: null,
      filename: null,
      page_number: null,
      problem: 'Not found in the documents.',
    },
    {
      name: 'new_loan_payments',
      status: 'found',
      amount: '94009.08',
      currency: 'AED',
      year: null,
      period: null,
      document_id: null,
      filename: null,
      page_number: null,
      problem: null,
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
      minimum: null,
      maximum: '10',
      needs_review: true,
    },
    {
      name: 'current_ratio',
      question: 'Can it pay its bills?',
      formula: 'E ÷ F',
      unit: 'times',
      value: '2.33',
      problem: null,
      minimum: '1.20',
      maximum: null,
      needs_review: false,
    },
    {
      name: 'debt_to_equity',
      question: 'Does it depend heavily on loans?',
      formula: 'C ÷ D',
      unit: 'times',
      value: null,
      problem: 'Needs a clear figure for: total equity.',
      minimum: null,
      maximum: null,
      needs_review: null,
    },
  ],
  warnings: ['Check the documents before using these ratios.'],
};

it('shows results with their source page, and the reason when there is no result', async () => {
  TestBed.configureTestingModule({
    imports: [CaseAnalysis],
    providers: [provideHttpClient(), provideHttpClientTesting()],
  });
  const fixture = TestBed.createComponent(CaseAnalysis);
  fixture.componentRef.setInput('documents', [{ id: 'doc-1', case_id: 'case-1' } as CaseDocument]);
  fixture.detectChanges();
  TestBed.inject(HttpTestingController).expectOne('/api/cases/case-1/analysis').flush(ANALYSIS);
  await fixture.whenStable();
  fixture.detectChanges();

  const page: HTMLElement = fixture.nativeElement;
  const [ratios, checks, figures] = page.querySelectorAll('tbody');
  expect(ratios.rows[0].textContent).toContain('Are its customers paying late?');
  expect(ratios.rows[0].textContent).toContain('12.50%');
  expect(ratios.rows[0].textContent).toContain('Needs review');
  expect(ratios.rows[0].textContent).toContain('At most 10%');
  expect(ratios.rows[1].textContent).toContain('Within limit');
  expect(ratios.rows[1].textContent).toContain('At least 1.20 times');
  // The limit is at 50%. Results that need review are drawn to its left.
  const [late, current] = page.querySelectorAll<HTMLElement>('.marker');
  expect(parseFloat(late.style.left)).toBe(37.5); // 12.50 against a maximum of 10
  expect(parseFloat(current.style.left)).toBeGreaterThan(50);
  expect(page.querySelector('.summary')!.textContent).toBe(
    'Outside the sample limit: Overdue share. Not calculated: 1 of 3 ratios.',
  );
  expect(ratios.rows[2].textContent).toContain('Needs a clear figure for: total equity.');
  expect(ratios.rows[2].textContent).not.toMatch(/Within limit|Needs review/);
  expect(checks.rows[0].textContent).toContain('Financial statement');
  expect(checks.rows[0].textContent).toContain('Yes');
  expect(checks.rows[1].textContent).toContain('Balance sheet');
  expect(checks.rows[1].textContent).toContain('No. It names Al Noor Foods LLC');
  expect(figures.rows[0].textContent).toContain('AED 4,200,000.00');
  expect(figures.rows[0].textContent).toContain('Year ended 31 Dec 2025');
  const source = figures.rows[0].querySelector('button')!;
  expect(source.textContent).toMatch(/profit\.pdf, page\s2/);
  let shown: Figure | undefined;
  fixture.componentInstance.showSource.subscribe((figure) => (shown = figure));
  source.click();
  expect(shown).toEqual(ANALYSIS.figures[0]);
  expect(figures.rows[1].textContent).toContain('Not found in the documents.');
  expect(figures.rows[2].textContent).toContain('AED 94,009.08');
  expect(figures.rows[2].textContent).toContain('Calculated from the loan amount');
  expect(figures.rows[2].querySelector('button')).toBeNull();
  expect(page.querySelector('[role=alert]')!.textContent).toContain('Check the documents');
});
