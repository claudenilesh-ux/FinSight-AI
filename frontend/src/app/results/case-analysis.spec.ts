// Test for the results tables. The API's answer is made up.

import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { CaseAnalysis } from './case-analysis';
import { Analysis, CaseDocument, CaseTrends, Explanation, Figure } from '../api/cases-api';

// The API's answer when its database is down.
const DOWN = { detail: 'The database is not available right now. Please try again in a minute.' };
const UNAVAILABLE = { status: 503, statusText: 'Service Unavailable' };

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
      correction: null,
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
      correction: null,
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
      correction: null,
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
      entered_figures: [],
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
      entered_figures: [],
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
      entered_figures: [],
    },
  ],
  warnings: ['Check the documents before using these ratios.'],
  charts: [
    {
      name: 'late_customer_payments',
      question: 'How much of what customers owe is late?',
      ratios: ['overdue_share'],
      currency: 'AED',
      period: 'As at 31 December 2025',
      bars: [
        {
          name: 'owed_by_customers',
          total: '800',
          parts: [
            { name: 'more_than_60_days_late', amount: '100' },
            { name: 'not_more_than_60_days_late', amount: '700' },
          ],
        },
      ],
      problem: null,
      note: null,
    },
  ],
  documents_processing: 0,
  documents_failed: 0,
};

// The trends of case-1 (spec 13a). Most tests use a case with only one year.
const TRENDS_URL = '/api/cases/case-1/trends';
const NO_TRENDS: CaseTrends = {
  figures: [],
  skipped_figures: [],
  documents_processing: 0,
  documents_failed: 0,
};
const REVENUE_TRENDS: CaseTrends = {
  ...NO_TRENDS,
  figures: [
    {
      name: 'revenue',
      currency: 'AED',
      points: [
        {
          year: 2024,
          amount: '3800000',
          document_id: 'doc-1',
          filename: 'profit.pdf',
          page_number: 1,
        },
        {
          year: 2025,
          amount: '4200000',
          document_id: 'doc-1',
          filename: 'profit.pdf',
          page_number: 1,
        },
      ],
      change: { from_year: 2024, to_year: 2025, percent: '10.5', direction: 'up' },
      skipped: [],
    },
  ],
};

it('shows results with their source page, and the reason when there is no result', async () => {
  TestBed.configureTestingModule({
    imports: [CaseAnalysis],
    providers: [provideHttpClient(), provideHttpClientTesting()],
  });
  const fixture = TestBed.createComponent(CaseAnalysis);
  fixture.componentRef.setInput('documents', [{ id: 'doc-1', case_id: 'case-1' } as CaseDocument]);
  fixture.detectChanges();
  const http = TestBed.inject(HttpTestingController);
  http.expectOne('/api/cases/case-1/analysis').flush(ANALYSIS);
  http.expectOne(TRENDS_URL).flush(NO_TRENDS);
  await fixture.whenStable();
  fixture.detectChanges();

  const page: HTMLElement = fixture.nativeElement;
  const [, checks, figures] = page.querySelectorAll('tbody');
  const overdue = ratioRow(page, 'Overdue share');
  expect(overdue.textContent).toContain('Are its customers paying late?');
  expect(overdue.textContent).toContain('12.50%');
  expect(overdue.textContent).toContain('Needs review');
  expect(overdue.textContent).toContain('At most 10%');
  expect(ratioRow(page, 'Current ratio').textContent).toContain('Within limit');
  expect(ratioRow(page, 'Current ratio').textContent).toContain('At least 1.20 times');
  // The limit is at 50%. Results that need review are drawn to its left.
  const [late, current] = page.querySelectorAll<HTMLElement>('.marker');
  expect(parseFloat(late.style.left)).toBe(37.5); // 12.50 against a maximum of 10
  expect(parseFloat(current.style.left)).toBeGreaterThan(50);
  expect(page.querySelector('.summary')!.textContent).toBe(
    'Outside the sample limit: Overdue share. Not calculated: 1 of 3 ratios.',
  );
  const debt = ratioRow(page, 'Debt to equity');
  expect(debt.textContent).toContain('Needs a clear figure for: total equity.');
  expect(debt.textContent).not.toMatch(/Within limit|Needs review/);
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

// ---- Helpers for the explanation tests ----

// The ratio row whose header starts with this name, such as 'Current ratio'.
function ratioRow(page: HTMLElement, name: string) {
  const rows = page.querySelectorAll<HTMLTableRowElement>('table.ratios tbody tr');
  for (const row of rows) {
    const header = row.querySelector('th');
    if (header !== null && header.textContent!.trim().startsWith(name)) {
      return row;
    }
  }
  throw new Error(`No ratio row named ${name}`);
}

// The "Explain" button in the row of this ratio, or null when the row has none.
function explainButton(page: HTMLElement, name: string) {
  const buttons = ratioRow(page, name).querySelectorAll('button');
  for (const button of buttons) {
    if (button.textContent!.includes('Explain')) {
      return button;
    }
  }
  return null;
}

// The place right below a ratio row where its explanation appears.
function explanationArea(page: HTMLElement, name: string) {
  const next = ratioRow(page, name).nextElementSibling as HTMLElement;
  expect(next.classList).toContain('explanation-row');
  return next.querySelector<HTMLElement>('[aria-live=polite]')!;
}

// Wait until Angular has handled every answer, then update the screen.
async function settle(fixture: ComponentFixture<CaseAnalysis>) {
  await fixture.whenStable();
  fixture.detectChanges();
}

// Show the results of case-1, ready for clicks. A test can pass its own analysis.
async function showResults(analysis: Analysis = ANALYSIS) {
  TestBed.configureTestingModule({
    imports: [CaseAnalysis],
    providers: [provideHttpClient(), provideHttpClientTesting()],
  });
  const fixture = TestBed.createComponent(CaseAnalysis);
  fixture.componentRef.setInput('documents', [{ id: 'doc-1', case_id: 'case-1' } as CaseDocument]);
  fixture.detectChanges();
  const http = TestBed.inject(HttpTestingController);
  http.expectOne('/api/cases/case-1/analysis').flush(analysis);
  http.expectOne(TRENDS_URL).flush(NO_TRENDS);
  await settle(fixture);
  const page: HTMLElement = fixture.nativeElement;
  return { fixture, http, page };
}

// A made-up answer from the API. Pass only the fields that differ.
function answer(changes: Partial<Explanation>): Explanation {
  const base: Explanation = {
    ratio: 'current_ratio',
    status: 'ok',
    explanation: 'Dubai Star Trading LLC has 2.33 times its short-term debts in short-term assets.',
    reason: null,
    sources: [
      { document_id: 'doc-1', filename: '1-balance-sheet.pdf', page_number: 1 },
      { document_id: 'doc-3', filename: 'notes.pdf', page_number: 3 },
    ],
    model: 'mock',
    prompt_version: 'explain_ratio v1',
  };
  return { ...base, ...changes };
}

const EXPLAIN_URL = '/api/cases/case-1/ratios/current_ratio/explanation';
const FAILED = 'Could not get an explanation. Please try again.';

// ---- Explanation tests ----

it('explains one ratio at a time and shows the text, sources and model below its row', async () => {
  const { fixture, http, page } = await showResults();

  // Only ratios with a value have a button, and its name says which ratio it explains.
  expect(explainButton(page, 'Debt to equity')).toBeNull();
  expect(explainButton(page, 'Overdue share')!.getAttribute('aria-label')).toBe(
    'Explain Overdue share',
  );

  explainButton(page, 'Current ratio')!.click();
  fixture.detectChanges();

  // While it runs, every Explain button is disabled and the clicked one says so.
  const request = http.expectOne(EXPLAIN_URL);
  expect(request.request.method).toBe('POST');
  expect(request.request.body).toBeNull();
  const clicked = explainButton(page, 'Current ratio')!;
  expect(clicked.textContent!.trim()).toBe('Explaining…');
  expect(clicked.getAttribute('aria-label')).toBe('Explaining Current ratio');
  expect(clicked.disabled).toBe(true);
  expect(explainButton(page, 'Overdue share')!.disabled).toBe(true);
  expect(explainButton(page, 'Overdue share')!.textContent!.trim()).toBe('Explain');

  request.flush(answer({}));
  await settle(fixture);

  const area = explanationArea(page, 'Current ratio');
  expect(area.textContent).toContain('has 2.33 times its short-term debts');
  expect(area.textContent).toContain('AI draft. Every number was checked against the results.');
  expect(area.textContent).toContain('Sources: 1-balance-sheet.pdf, page 1, notes.pdf, page 3');
  expect(area.textContent).toContain('Model: mock · prompt explain_ratio v1');
  // The other ratio shows nothing, and the buttons work again.
  expect(explanationArea(page, 'Overdue share').textContent!.trim()).toBe('');
  expect(explainButton(page, 'Current ratio')!.textContent!.trim()).toBe('Explain');
  expect(explainButton(page, 'Current ratio')!.disabled).toBe(false);
  expect(explainButton(page, 'Overdue share')!.disabled).toBe(false);
  http.verify();
});

// The reasons the API gives for a withheld explanation (backend/routes/explanations.py).
const NUMBER_NOT_IN_RESULTS = 'The explanation contained a number that is not in the results.';
const GUARD_WITHHELD =
  'The explanation was withheld because it broke a safety rule: no credit decision, ' +
  'no instruction from a document and no personal details.';

// Asks for the Current ratio explanation, answers with this reply and gives the area text.
async function explainWith(reply: Explanation) {
  const { fixture, http, page } = await showResults();
  explainButton(page, 'Current ratio')!.click();
  http.expectOne(EXPLAIN_URL).flush(reply);
  await settle(fixture);
  const area = explanationArea(page, 'Current ratio');
  http.verify();
  return area.textContent!;
}

it('shows the reason of a withheld explanation that had a number not in the results', async () => {
  const text = await explainWith(
    answer({ status: 'withheld', explanation: null, reason: NUMBER_NOT_IN_RESULTS }),
  );
  expect(text.trim()).toBe(NUMBER_NOT_IN_RESULTS);
  expect(text).not.toContain('AI draft');
});

it('shows the reason of a withheld explanation that broke a safety rule', async () => {
  const text = await explainWith(
    answer({ status: 'withheld', explanation: null, reason: GUARD_WITHHELD }),
  );
  expect(text.trim()).toBe(GUARD_WITHHELD);
  expect(text).not.toContain('a number that is not in the results');
  expect(text).not.toContain('AI draft');
});

it('shows the fixed message when a withheld explanation has no reason', async () => {
  const text = await explainWith(answer({ status: 'withheld', explanation: null, reason: null }));
  expect(text.trim()).toBe(
    'The explanation was held back because it contained a number that is not in the results.',
  );
});

it('shows the fixed message when explanations are unavailable, whatever the reason', async () => {
  const text = await explainWith(
    answer({
      status: 'unavailable',
      explanation: null,
      reason: 'The language model could not be reached.',
    }),
  );
  expect(text.trim()).toBe(
    'Explanations are not available right now. The results above do not depend on them.',
  );
  expect(text).not.toContain('AI draft');
});

it('shows one general message for any failed request, and clears it on the next click', async () => {
  const { fixture, http, page } = await showResults();
  const failures = [
    { status: 404, statusText: 'Not Found' },
    { status: 409, statusText: 'Conflict' },
    { status: 500, statusText: 'Server Error' },
  ];

  for (const failure of failures) {
    explainButton(page, 'Current ratio')!.click();
    fixture.detectChanges();
    // The message of the try before is gone as soon as the user clicks.
    expect(explanationArea(page, 'Current ratio').textContent).not.toContain(FAILED);
    http.expectOne(EXPLAIN_URL).flush({ detail: 'Some error' }, failure);
    await settle(fixture);
    expect(explanationArea(page, 'Current ratio').textContent!.trim()).toBe(FAILED);
  }

  // The database is down: the API's own sentence.
  explainButton(page, 'Current ratio')!.click();
  http.expectOne(EXPLAIN_URL).flush(DOWN, UNAVAILABLE);
  await settle(fixture);
  expect(explanationArea(page, 'Current ratio').textContent!.trim()).toBe(DOWN.detail);

  // No network at all.
  explainButton(page, 'Current ratio')!.click();
  http.expectOne(EXPLAIN_URL).error(new ProgressEvent('error'));
  await settle(fixture);
  expect(explanationArea(page, 'Current ratio').textContent!.trim()).toBe(FAILED);

  // A later success replaces the error.
  explainButton(page, 'Current ratio')!.click();
  http.expectOne(EXPLAIN_URL).flush(answer({}));
  await settle(fixture);
  const area = explanationArea(page, 'Current ratio');
  expect(area.textContent).not.toContain(FAILED);
  expect(area.textContent).toContain('AI draft');
});

it('clears explanations when the results load again, and ignores an answer that comes late', async () => {
  const { fixture, http, page } = await showResults();

  // An explanation is on the screen.
  explainButton(page, 'Current ratio')!.click();
  http.expectOne(EXPLAIN_URL).flush(answer({}));
  await settle(fixture);
  expect(explanationArea(page, 'Current ratio').textContent).toContain('AI draft');

  // Another explanation is running when a file is uploaded (a new documents list).
  explainButton(page, 'Overdue share')!.click();
  fixture.detectChanges();
  const late = http.expectOne('/api/cases/case-1/ratios/overdue_share/explanation');
  fixture.componentRef.setInput('documents', [
    { id: 'doc-1', case_id: 'case-1' } as CaseDocument,
    { id: 'doc-2', case_id: 'case-1' } as CaseDocument,
  ]);
  fixture.detectChanges();
  http.expectOne('/api/cases/case-1/analysis').flush(ANALYSIS);
  http.expectOne(TRENDS_URL).flush(NO_TRENDS);
  await settle(fixture);

  expect(explanationArea(page, 'Current ratio').textContent!.trim()).toBe('');
  expect(explainButton(page, 'Overdue share')!.textContent!.trim()).toBe('Explain');
  expect(explainButton(page, 'Overdue share')!.disabled).toBe(false);

  // The old answer arrives after the reload: it is not shown.
  late.flush(answer({ ratio: 'overdue_share' }));
  await settle(fixture);
  expect(explanationArea(page, 'Overdue share').textContent!.trim()).toBe('');
  expect(explainButton(page, 'Current ratio')!.disabled).toBe(false);
});

it('shows the Explain button also for a ratio with a value but no limit', async () => {
  // Debt to equity gets a value, but still has no minimum and no maximum.
  const ratios = [];
  for (const ratio of ANALYSIS.ratios) {
    if (ratio.name === 'debt_to_equity') {
      ratios.push({ ...ratio, value: '0.88', problem: null, needs_review: null });
    } else {
      ratios.push(ratio);
    }
  }
  const { fixture, http, page } = await showResults({ ...ANALYSIS, ratios: ratios });

  expect(ratioRow(page, 'Debt to equity').textContent).toContain('None set');
  const button = explainButton(page, 'Debt to equity')!;
  expect(button.getAttribute('aria-label')).toBe('Explain Debt to equity');
  button.click();
  fixture.detectChanges();
  expect(explainButton(page, 'Debt to equity')!.textContent!.trim()).toBe('Explaining…');
  http
    .expectOne('/api/cases/case-1/ratios/debt_to_equity/explanation')
    .flush(
      answer({ ratio: 'debt_to_equity', explanation: 'It has 0.88 of debt for each 1 of equity.' }),
    );
  await settle(fixture);
  expect(explanationArea(page, 'Debt to equity').textContent).toContain('0.88 of debt');
  http.verify();
});

// ---- Background reading: when the results load again, and the "still processing" note ----

// A document of case-1 with only the fields the results look at.
function doc(id: string, status: CaseDocument['status']) {
  return { id: id, case_id: 'case-1', status: status } as CaseDocument;
}

// Show an explanation of the current ratio, so a test can see whether it survives.
async function openExplanation(fixture: ComponentFixture<CaseAnalysis>, page: HTMLElement) {
  explainButton(page, 'Current ratio')!.click();
  TestBed.inject(HttpTestingController).expectOne(EXPLAIN_URL).flush(answer({}));
  await settle(fixture);
  expect(explanationArea(page, 'Current ratio').textContent).toContain('AI draft');
}

it('keeps the results and the explanation when a poll changes nothing', async () => {
  const { fixture, http, page } = await showResults();
  fixture.componentRef.setInput('documents', [doc('doc-1', 'ready'), doc('doc-2', 'queued')]);
  fixture.detectChanges();
  http.expectOne('/api/cases/case-1/analysis').flush({ ...ANALYSIS, documents_processing: 1 });
  http.expectOne(TRENDS_URL).flush(NO_TRENDS);
  await settle(fixture);
  await openExplanation(fixture, page);

  // A poll brings a new list with the same statuses: nothing is loaded again.
  fixture.componentRef.setInput('documents', [doc('doc-1', 'ready'), doc('doc-2', 'queued')]);
  await settle(fixture);
  // From queued to processing changes nothing in the results either.
  fixture.componentRef.setInput('documents', [doc('doc-1', 'ready'), doc('doc-2', 'processing')]);
  await settle(fixture);
  http.expectNone('/api/cases/case-1/analysis');
  http.expectNone(TRENDS_URL);
  expect(explanationArea(page, 'Current ratio').textContent).toContain('AI draft');
  http.verify();
});

it('loads the results again when a document becomes ready or failed', async () => {
  const { fixture, http, page } = await showResults();
  fixture.componentRef.setInput('documents', [doc('doc-1', 'ready'), doc('doc-2', 'processing')]);
  fixture.detectChanges();
  http.expectOne('/api/cases/case-1/analysis').flush({ ...ANALYSIS, documents_processing: 1 });
  http.expectOne(TRENDS_URL).flush(NO_TRENDS);
  await settle(fixture);
  await openExplanation(fixture, page);

  // Ready: the results load again and the old explanation is cleared.
  fixture.componentRef.setInput('documents', [doc('doc-1', 'ready'), doc('doc-2', 'ready')]);
  fixture.detectChanges();
  http.expectOne('/api/cases/case-1/analysis').flush(ANALYSIS);
  http.expectOne(TRENDS_URL).flush(NO_TRENDS);
  await settle(fixture);
  expect(explanationArea(page, 'Current ratio').textContent!.trim()).toBe('');

  // A new upload (queued), then that file failing: each loads the results again.
  fixture.componentRef.setInput('documents', [
    doc('doc-1', 'ready'),
    doc('doc-2', 'ready'),
    doc('doc-3', 'queued'),
  ]);
  fixture.detectChanges();
  http.expectOne('/api/cases/case-1/analysis').flush({ ...ANALYSIS, documents_processing: 1 });
  http.expectOne(TRENDS_URL).flush(NO_TRENDS);
  await settle(fixture);
  fixture.componentRef.setInput('documents', [
    doc('doc-1', 'ready'),
    doc('doc-2', 'ready'),
    doc('doc-3', 'failed'),
  ]);
  fixture.detectChanges();
  http.expectOne('/api/cases/case-1/analysis').flush(ANALYSIS);
  http.expectOne(TRENDS_URL).flush(NO_TRENDS);
  await settle(fixture);
  http.verify();
});

it('says how many documents are still processing, in singular or plural', async () => {
  const note = (page: HTMLElement) => page.querySelector('p.processing');

  const one = await showResults({ ...ANALYSIS, documents_processing: 1 });
  expect(note(one.page)!.textContent!.trim()).toBe(
    '1 document still processing. Its figures are not included yet.',
  );
  TestBed.resetTestingModule();

  const two = await showResults({ ...ANALYSIS, documents_processing: 2 });
  expect(note(two.page)!.textContent!.trim()).toBe(
    '2 documents still processing. Their figures are not included yet.',
  );
  TestBed.resetTestingModule();

  const none = await showResults(ANALYSIS);
  expect(note(none.page)).toBeNull();
  expect(none.page.textContent).not.toContain('still processing');
});

it('says how many documents could not be processed, in singular or plural', async () => {
  const note = (page: HTMLElement) => page.querySelector('p.failed');

  const one = await showResults({ ...ANALYSIS, documents_failed: 1 });
  expect(note(one.page)!.textContent!.trim()).toBe(
    '1 document could not be processed and is not included.',
  );
  TestBed.resetTestingModule();

  const two = await showResults({ ...ANALYSIS, documents_failed: 2 });
  expect(note(two.page)!.textContent!.trim()).toBe(
    '2 documents could not be processed and are not included.',
  );
  TestBed.resetTestingModule();

  const none = await showResults(ANALYSIS);
  expect(note(none.page)).toBeNull();
  expect(none.page.textContent).not.toContain('could not be processed');
});

it('shows the processing note and the failed note together', async () => {
  const { page } = await showResults({ ...ANALYSIS, documents_processing: 1, documents_failed: 1 });
  expect(page.querySelector('p.processing')!.textContent).toContain('1 document still processing');
  expect(page.querySelector('p.failed')!.textContent).toContain(
    '1 document could not be processed',
  );
});

it('puts the notes and warnings first, then the charts, then the ratios', async () => {
  const { fixture, http, page } = await showResults();
  fixture.componentRef.setInput('documents', [doc('doc-1', 'ready'), doc('doc-2', 'queued')]);
  fixture.detectChanges();
  http.expectOne('/api/cases/case-1/analysis').flush({ ...ANALYSIS, documents_processing: 1 });
  http.expectOne(TRENDS_URL).flush(NO_TRENDS);
  await settle(fixture);

  const blocks = page.querySelectorAll('.processing, .warning, app-case-charts, table.ratios');
  const order = Array.from(blocks).map((block) => block.tagName);
  expect(order).toEqual(['P', 'P', 'APP-CASE-CHARTS', 'TABLE']);
  // The main finding is shown once, above the charts.
  expect(page.querySelectorAll('.summary').length).toBe(1);
  const glance = page.querySelector('section[aria-labelledby=glance]')!;
  expect(glance.querySelector('.summary')).not.toBeNull();
  expect(glance.textContent).toContain('How much of what customers owe is late?');
});

// ---- Over the years (spec 13a) ----

it('shows the trends under At a glance, after the results', async () => {
  TestBed.configureTestingModule({
    imports: [CaseAnalysis],
    providers: [provideHttpClient(), provideHttpClientTesting()],
  });
  const fixture = TestBed.createComponent(CaseAnalysis);
  fixture.componentRef.setInput('documents', [doc('doc-1', 'ready')]);
  fixture.detectChanges();
  const http = TestBed.inject(HttpTestingController);
  http.expectOne('/api/cases/case-1/analysis').flush(ANALYSIS);
  http.expectOne(TRENDS_URL).flush(REVENUE_TRENDS);
  await settle(fixture);
  const page: HTMLElement = fixture.nativeElement;

  const blocks = page.querySelectorAll('section[aria-labelledby=glance], app-figure-trends');
  const order = Array.from(blocks).map((block) => block.tagName);
  expect(order).toEqual(['SECTION', 'APP-FIGURE-TRENDS']);
  const trends = page.querySelector('app-figure-trends')!;
  expect(trends.textContent).toContain('Over the years');
  expect(trends.textContent).toContain('Revenue: up 10.5% from 2024 to 2025');
  http.verify();
});

it('shows no trends block for a case with only one year', async () => {
  const { page } = await showResults();
  expect(page.querySelector('app-figure-trends')!.textContent!.trim()).toBe('');
  expect(page.textContent).not.toContain('Over the years');
});

it('says "Trends could not be loaded" when the trends fail, and keeps the results', async () => {
  TestBed.configureTestingModule({
    imports: [CaseAnalysis],
    providers: [provideHttpClient(), provideHttpClientTesting()],
  });
  const fixture = TestBed.createComponent(CaseAnalysis);
  fixture.componentRef.setInput('documents', [doc('doc-1', 'ready')]);
  fixture.detectChanges();
  const http = TestBed.inject(HttpTestingController);
  http.expectOne('/api/cases/case-1/analysis').flush(ANALYSIS);
  http.expectOne(TRENDS_URL).flush('boom', { status: 500, statusText: 'Internal Server Error' });
  await settle(fixture);
  const page: HTMLElement = fixture.nativeElement;

  const error = page.querySelector('.trends-error')!;
  expect(error.getAttribute('role')).toBe('alert');
  expect(error.textContent!.trim()).toBe('Trends could not be loaded.');
  // The ratios are still there.
  expect(ratioRow(page, 'Current ratio').textContent).toContain('Within limit');
});

it("gives the API's own sentence when the trends fail with a 503", async () => {
  TestBed.configureTestingModule({
    imports: [CaseAnalysis],
    providers: [provideHttpClient(), provideHttpClientTesting()],
  });
  const fixture = TestBed.createComponent(CaseAnalysis);
  fixture.componentRef.setInput('documents', [doc('doc-1', 'ready')]);
  fixture.detectChanges();
  const http = TestBed.inject(HttpTestingController);
  http.expectOne('/api/cases/case-1/analysis').flush(ANALYSIS);
  http.expectOne(TRENDS_URL).flush(DOWN, UNAVAILABLE);
  await settle(fixture);
  const page: HTMLElement = fixture.nativeElement;
  expect(page.querySelector('.trends-error')!.textContent!.trim()).toBe(
    `Trends could not be loaded. ${DOWN.detail}`,
  );
});

it('loads the trends after the document list, and again when a document becomes ready', async () => {
  TestBed.configureTestingModule({
    imports: [CaseAnalysis],
    providers: [provideHttpClient(), provideHttpClientTesting()],
  });
  const fixture = TestBed.createComponent(CaseAnalysis);
  const http = TestBed.inject(HttpTestingController);
  // The list arrives: only then are the trends asked for, for the case of that list.
  fixture.componentRef.setInput('documents', [doc('doc-1', 'ready'), doc('doc-2', 'processing')]);
  fixture.detectChanges();
  http.expectOne('/api/cases/case-1/analysis').flush({ ...ANALYSIS, documents_processing: 1 });
  http.expectOne(TRENDS_URL).flush({ ...NO_TRENDS, documents_processing: 1 });
  await settle(fixture);
  const page: HTMLElement = fixture.nativeElement;
  expect(page.textContent).not.toContain('Over the years');

  // A poll with the same statuses asks for nothing.
  fixture.componentRef.setInput('documents', [doc('doc-1', 'ready'), doc('doc-2', 'processing')]);
  await settle(fixture);
  http.expectNone(TRENDS_URL);

  // The second document is ready: the trends load again and now show its years.
  fixture.componentRef.setInput('documents', [doc('doc-1', 'ready'), doc('doc-2', 'ready')]);
  fixture.detectChanges();
  http.expectOne('/api/cases/case-1/analysis').flush(ANALYSIS);
  http.expectOne(TRENDS_URL).flush(REVENUE_TRENDS);
  await settle(fixture);
  expect(page.textContent).toContain('Revenue: up 10.5% from 2024 to 2025');
  http.verify();
});

it('goes straight to a table and takes the focus along', async () => {
  const { page } = await showResults();
  document.body.append(page); // Only attached elements can take focus.
  const title = page.querySelector<HTMLElement>('#figures')!;
  // The test browser cannot scroll, so we only look at which title is asked for.
  const scroll = vi.fn();
  title.scrollIntoView = scroll;
  const button = [...page.querySelectorAll<HTMLButtonElement>('.jumps button')].find(
    (one) => one.textContent === 'Figures',
  );
  button!.click();
  expect(scroll).toHaveBeenCalledOnce();
  expect(document.activeElement).toBe(title);
  page.remove();
});

// ---- Figures entered by hand (spec 17) ----

const CORRECTION_URL = '/api/cases/case-1/corrections/total_equity';
const REASON = 'Share capital + reserves, page 3';

// The results after total equity was entered by hand.
function enteredAnalysis(): Analysis {
  const [revenue, equity, loan] = ANALYSIS.figures;
  const entered: Figure = {
    ...equity,
    status: 'found',
    amount: '500',
    currency: 'AED',
    year: 2025,
    period: {
      measurement: 'point_in_time',
      frequency: null,
      financial_year: 2025,
      start: null,
      end: '2025-12-31',
    },
    problem: null,
    correction: { reason: REASON, created_at: '2025-12-31T10:00:00Z', read: equity },
  };
  const debt = {
    ...ANALYSIS.ratios[2],
    value: '0.70',
    problem: null,
    entered_figures: ['total_equity'],
  };
  return {
    ...ANALYSIS,
    figures: [revenue, entered, loan],
    ratios: [ANALYSIS.ratios[0], ANALYSIS.ratios[1], debt],
  };
}

// The button at the end of a figure's row.
function figureButton(page: HTMLElement, label: string) {
  return page.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`);
}

// The test browser cannot open a <dialog>, so these do what it would.
beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
    this.dispatchEvent(new Event('close'));
  };
});

function type(page: HTMLElement, id: string, value: string) {
  const field = page.querySelector<HTMLInputElement>(`#${id}`)!;
  field.value = value;
  field.dispatchEvent(new Event('input'));
  field.dispatchEvent(new Event('blur'));
}

function pressSave(page: HTMLElement) {
  page.querySelector<HTMLButtonElement>('app-correct-figure button.primary')!.click();
}

it('enters a missing figure and shows the new results with where it came from', async () => {
  const { fixture, http, page } = await showResults();
  expect(figureButton(page, 'Correct Revenue')).not.toBeNull();
  // The new loan is calculated, so it has no button.
  expect(page.querySelectorAll('.correct button').length).toBe(2);

  figureButton(page, 'Enter Total equity')!.click();
  await settle(fixture);
  const dialog = page.querySelector('app-correct-figure')!;
  expect(dialog.textContent).toContain('Not found in the documents.');
  expect(dialog.textContent).toContain('As at');
  // The date most figures have is filled in.
  expect(page.querySelector<HTMLInputElement>('#figure-date')!.value).toBe('2025-12-31');
  expect(dialog.textContent).not.toContain('Use the documents again');

  // Nothing typed yet: the errors appear and nothing is sent.
  pressSave(page);
  await settle(fixture);
  expect(dialog.textContent).toContain('Enter an amount without commas');
  expect(dialog.textContent).toContain('Say where the amount comes from');

  type(page, 'figure-amount', '500');
  type(page, 'figure-reason', REASON);
  pressSave(page);
  const request = http.expectOne(CORRECTION_URL);
  expect(request.request.method).toBe('PUT');
  expect(request.request.body).toEqual({
    amount: '500',
    currency: 'AED',
    period_end: '2025-12-31',
    reason: REASON,
  });
  request.flush({});
  fixture.detectChanges();
  await Promise.resolve();
  http.expectOne('/api/cases/case-1/analysis').flush(enteredAnalysis());
  await settle(fixture);

  expect(page.querySelector('app-correct-figure')).toBeNull();
  const row = page.querySelectorAll('tbody')[2].rows[1];
  expect(row.textContent).toContain('AED 500.00');
  expect(row.textContent).toContain('As at 31 Dec 2025');
  expect(row.textContent).toContain('Entered by the analyst');
  expect(row.textContent).toContain(REASON);
  expect(row.textContent).toContain('In the documents: Not found in the documents.');
  expect(row.textContent).not.toContain('Calculated from the loan amount');
  expect(ratioRow(page, 'Debt to equity').textContent).toContain(
    'Uses figures entered by the analyst: total equity',
  );
  expect(ratioRow(page, 'Current ratio').textContent).not.toContain('entered by the analyst');
});

it('keeps the window and what was typed when a save fails', async () => {
  const { fixture, http, page } = await showResults();
  figureButton(page, 'Enter Total equity')!.click();
  await settle(fixture);
  type(page, 'figure-amount', '-500.5');
  type(page, 'figure-reason', REASON);
  pressSave(page);
  http.expectOne(CORRECTION_URL).flush(DOWN, UNAVAILABLE);
  await settle(fixture);
  const dialog = page.querySelector('app-correct-figure')!;
  expect(dialog.textContent).toContain(DOWN.detail);
  expect(page.querySelector<HTMLInputElement>('#figure-amount')!.value).toBe('-500.5');

  // The next try starts without the old message.
  pressSave(page);
  fixture.detectChanges();
  expect(dialog.textContent).not.toContain(DOWN.detail);
  http.expectOne(CORRECTION_URL);
});

// The answer can be lost after the figure was saved (review of PR 62).
it('loads the results again when a window with an uncertain save is closed', async () => {
  const { fixture, http, page } = await showResults();
  figureButton(page, 'Enter Total equity')!.click();
  await settle(fixture);
  type(page, 'figure-amount', '500');
  type(page, 'figure-reason', REASON);
  pressSave(page);
  http.expectOne(CORRECTION_URL).error(new ProgressEvent('error'));
  await settle(fixture);
  expect(page.querySelector('app-correct-figure')!.textContent).toContain(
    'The entry may not have been saved.',
  );
  http.expectNone('/api/cases/case-1/analysis');

  page.querySelector<HTMLDialogElement>('app-correct-figure dialog')!.close();
  fixture.detectChanges();
  await Promise.resolve();
  http.expectOne('/api/cases/case-1/analysis').flush(enteredAnalysis());
  await settle(fixture);
  expect(page.querySelector('app-correct-figure')).toBeNull();
  expect(figureButton(page, 'Edit Total equity')).not.toBeNull();
});

// A second Escape closes the window without asking (review of PR 62).
it('opens the window again when it is closed while a save runs', async () => {
  const { fixture, http, page } = await showResults();
  figureButton(page, 'Enter Total equity')!.click();
  await settle(fixture);
  type(page, 'figure-amount', '500');
  type(page, 'figure-reason', REASON);
  pressSave(page);
  const dialog = page.querySelector<HTMLDialogElement>('app-correct-figure dialog')!;
  dialog.close();
  await settle(fixture);
  expect(dialog.open).toBe(true);

  http.expectOne(CORRECTION_URL).flush({});
  fixture.detectChanges();
  await Promise.resolve();
  http.expectOne('/api/cases/case-1/analysis').flush(enteredAnalysis());
  await settle(fixture);
  expect(page.querySelector('app-correct-figure')).toBeNull();
  expect(figureButton(page, 'Edit Total equity')).not.toBeNull();
});

it('asks for a full year and refuses a minus sign for a figure that cannot be negative', async () => {
  const { fixture, http, page } = await showResults();
  figureButton(page, 'Correct Revenue')!.click();
  await settle(fixture);
  const dialog = page.querySelector('app-correct-figure')!;
  expect(dialog.textContent).toContain('Full year ended');
  expect(dialog.textContent).toContain('Only the amount of a full year');
  expect(dialog.textContent).toMatch(/AED 4,200,000\.00,\s+profit\.pdf, page\s2/);
  type(page, 'figure-amount', '-5');
  type(page, 'figure-reason', REASON);
  pressSave(page);
  await settle(fixture);
  expect(dialog.textContent).toContain('Enter an amount without commas');
  http.verify();
});

it('uses the documents again, and drops an explanation of the old numbers', async () => {
  const { fixture, http, page } = await showResults(enteredAnalysis());
  explainButton(page, 'Current ratio')!.click();
  fixture.detectChanges();
  const explanation = http.expectOne(EXPLAIN_URL);

  figureButton(page, 'Edit Total equity')!.click();
  await settle(fixture);
  expect(page.querySelector<HTMLInputElement>('#figure-amount')!.value).toBe('500');
  expect(page.querySelector<HTMLTextAreaElement>('#figure-reason')!.value).toBe(REASON);
  page.querySelector<HTMLButtonElement>('app-correct-figure .undo')!.click();
  const request = http.expectOne(CORRECTION_URL);
  expect(request.request.method).toBe('DELETE');
  request.flush(null);
  fixture.detectChanges();
  await Promise.resolve();
  http.expectOne('/api/cases/case-1/analysis').flush(ANALYSIS);
  // The explanation of the old results arrives late.
  explanation.flush(answer({}));
  await settle(fixture);
  expect(explanationArea(page, 'Current ratio').textContent!.trim()).toBe('');
  expect(explainButton(page, 'Current ratio')!.disabled).toBe(false);
  expect(page.textContent).not.toContain('Entered by the analyst');
});

// The answer on its way was worked out before the save (build verifier, 2026-12-30).
it('asks again when a figure is saved while results are still loading', async () => {
  const { fixture, http, page } = await showResults();
  figureButton(page, 'Enter Total equity')!.click();
  await settle(fixture);
  type(page, 'figure-amount', '500');
  type(page, 'figure-reason', REASON);
  // A second document has been read, so the results load again.
  fixture.componentRef.setInput('documents', [
    { id: 'doc-1', case_id: 'case-1' } as CaseDocument,
    { id: 'doc-2', case_id: 'case-1' } as CaseDocument,
  ]);
  fixture.detectChanges();
  const old = http.expectOne('/api/cases/case-1/analysis');
  http.expectOne(TRENDS_URL).flush(NO_TRENDS);

  pressSave(page);
  http.expectOne(CORRECTION_URL).flush({});
  fixture.detectChanges();
  await Promise.resolve();
  expect(old.cancelled).toBe(true);
  http.expectOne('/api/cases/case-1/analysis').flush(enteredAnalysis());
  await settle(fixture);
  expect(figureButton(page, 'Edit Total equity')).not.toBeNull();
});

it('starts with the date most figures have, not with the end of a quarter', async () => {
  const [revenue, equity, loan] = ANALYSIS.figures;
  const quarter = { ...revenue, period: { ...revenue.period!, end: '2025-09-30' } };
  const assets = {
    ...equity,
    name: 'total_assets',
    period: { ...revenue.period!, end: '2025-12-31' },
  };
  const debt = { ...assets, name: 'long_term_debt' };
  const { fixture, page } = await showResults({
    ...ANALYSIS,
    figures: [quarter, assets, debt, loan],
  });
  figureButton(page, 'Correct Revenue')!.click();
  await settle(fixture);
  expect(page.querySelector<HTMLInputElement>('#figure-date')!.value).toBe('2025-12-31');
});

it('names the entered figures among the sources of an explanation', async () => {
  const { fixture, http, page } = await showResults(enteredAnalysis());
  explainButton(page, 'Debt to equity')!.click();
  fixture.detectChanges();
  http
    .expectOne('/api/cases/case-1/ratios/debt_to_equity/explanation')
    .flush(answer({ ratio: 'debt_to_equity', sources: [] }));
  await settle(fixture);
  expect(explanationArea(page, 'Debt to equity').textContent).toContain(
    'Sources: entered by the analyst: total equity',
  );
});
