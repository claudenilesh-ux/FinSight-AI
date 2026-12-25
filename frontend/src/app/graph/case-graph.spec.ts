// Tests for the "Knowledge graph" panel (specs/ui-02). The API is a fake that the test drives.

import { HttpErrorResponse } from '@angular/common/http';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { Observable, Subject } from 'rxjs';
import { CaseGraph, CasesApi, CreditCase } from '../api/cases-api';
import { CaseGraphPanel, EMPTY_TEXT, LOAD_ERROR, PageChoice, READING_TEXT } from './case-graph';
import { AL_NOOR, DUBAI_STAR } from './sample-graphs';

const CASE_A: CreditCase = {
  id: 'case-a',
  company_name: 'Al Noor Foods LLC',
  requested_amount: '500000',
  currency: 'AED',
  loan_months: 36,
  interest_rate: '8',
  status: 'draft',
  created_at: '2026-12-25T10:00:00Z',
};
const CASE_D: CreditCase = { ...CASE_A, id: 'case-d', company_name: 'Dubai Star Trading LLC' };

// A fake API: each getCaseGraph() gives an answer that the test sends later.
class FakeApi {
  sent: { caseId: string; answer: Subject<CaseGraph> }[] = [];

  getCaseGraph(caseId: string): Observable<CaseGraph> {
    const answer = new Subject<CaseGraph>();
    this.sent.push({ caseId, answer });
    return answer;
  }
}

describe('CaseGraphPanel', () => {
  let api: FakeApi;
  let fixture: ComponentFixture<CaseGraphPanel>;
  let panel: HTMLElement;

  beforeEach(() => {
    api = new FakeApi();
    TestBed.configureTestingModule({
      imports: [CaseGraphPanel],
      providers: [{ provide: CasesApi, useValue: api }],
    });
    fixture = TestBed.createComponent(CaseGraphPanel);
    fixture.componentRef.setInput('case', CASE_A);
    fixture.componentRef.setInput('active', true);
    fixture.detectChanges();
    panel = fixture.nativeElement;
  });

  // Answer the newest request.
  function answer(graph: CaseGraph) {
    api.sent[api.sent.length - 1].answer.next(graph);
    fixture.detectChanges();
  }

  function fail(status: number, body: unknown) {
    const error = new HttpErrorResponse({ status, error: body });
    api.sent[api.sent.length - 1].answer.error(error);
    fixture.detectChanges();
  }

  function setInput(name: string, value: unknown) {
    fixture.componentRef.setInput(name, value);
    fixture.detectChanges();
  }

  function box(id: string) {
    return panel.querySelector<HTMLButtonElement>(`[data-box="${id}"]`)!;
  }

  function choose(id: string) {
    box(id).click();
    fixture.detectChanges();
  }

  function button(text: string) {
    const buttons = Array.from(panel.querySelectorAll('button'));
    return buttons.find((item) => item.textContent!.trim() === text);
  }

  // The text of an element with spaces made single.
  function text(element: Element | null) {
    return element!.textContent!.replace(/\s+/g, ' ').trim();
  }

  // The panel under the picture: each group's title and its lines.
  function groups() {
    const found: Record<string, string[]> = {};
    for (const group of panel.querySelectorAll('.groups > div')) {
      found[text(group.querySelector('h4'))] = Array.from(group.querySelectorAll('li')).map(text);
    }
    return found;
  }

  function marked() {
    const items = Array.from(panel.querySelectorAll('.column li.linked button'));
    return items.map((item) => item.getAttribute('data-box'));
  }

  it('shows the four columns with values, states and amounts as text', () => {
    answer(AL_NOOR);
    const titles = Array.from(panel.querySelectorAll('.column h3')).map(text);
    expect(titles).toEqual(['Ratios', 'Figures', 'Found on', 'Files']);
    expect(text(box('ratio:current_ratio'))).toBe('Current ratio 1.10 times Needs review');
    expect(text(box('ratio:debt_to_equity'))).toBe('Debt to equity 1.55 times');
    expect(text(box('ratio:net_profit_margin'))).toBe('Net profit margin Not calculated');
    expect(text(box('figure:interest_paid'))).toBe('Interest paid AED -60,000.00');
    expect(text(box('figure:revenue'))).toBe('Revenue Unclear');
    expect(text(box('page:doc-1:1'))).toBe('Page 1 1-balance-sheet.pdf');
    expect(text(box('case:case-a'))).toBe('Loan request From the case');
    expect(text(box('document:doc-1'))).toBe('1-balance-sheet.pdf');
    expect(text(box('document:doc-4'))).toBe('4-draft-summary.pdf No figures taken');
  });

  it('says "Within limit" for a ratio inside its limit', () => {
    answer(DUBAI_STAR);
    expect(text(box('ratio:current_ratio'))).toBe('Current ratio 2.33 times Within limit');
  });

  it('draws the lines of all links in the three gaps', () => {
    answer(AL_NOOR);
    const counts = Array.from(panel.querySelectorAll('svg.lines')).map(
      (drawing) => drawing.querySelectorAll('path').length,
    );
    // 20 uses; 15 found figures on pages and the loan; 3 pages in their files.
    expect(counts).toEqual([20, 16, 3]);
  });

  it('marks what is linked to the chosen box and says it in words', () => {
    answer(AL_NOOR);
    choose('ratio:current_ratio');
    expect(box('ratio:current_ratio').getAttribute('aria-pressed')).toBe('true');
    expect(marked()).toEqual([
      'ratio:current_ratio',
      'figure:total_current_assets',
      'figure:total_current_liabilities',
      'page:doc-1:1',
      'document:doc-1',
    ]);
    // Two lines to the figures, two to the page, one to the file.
    expect(panel.querySelectorAll('path.linked')).toHaveLength(5);
    expect(text(panel.querySelector('.chosen-head h3'))).toBe('Current ratio');
    expect(text(panel.querySelector('.chosen-facts'))).toBe(
      '1.10 times Needs review At least 1.20 times',
    );
    expect(groups()).toEqual({
      Figures: [
        'Total current assets AED 880,000.00 1-balance-sheet.pdf, page 1',
        'Total current liabilities AED 800,000.00 1-balance-sheet.pdf, page 1',
      ],
      'Found on': ['1-balance-sheet.pdf, page 1'],
      Files: ['1-balance-sheet.pdf'],
    });
  });

  it('shows everything again after a second click or "Show everything"', () => {
    answer(AL_NOOR);
    choose('ratio:current_ratio');
    choose('ratio:current_ratio');
    expect(marked()).toEqual([]);
    expect(panel.querySelector('.chosen-head')).toBeNull();

    document.body.append(panel); // Only an element on the page can have the focus.
    choose('document:doc-1');
    button('Show everything')!.click();
    fixture.detectChanges();
    expect(marked()).toEqual([]);
    expect(panel.querySelector('.following')).toBeNull();
    // The button is gone, so the focus is on the box that was chosen.
    expect(document.activeElement).toBe(box('document:doc-1'));
  });

  it('gives the problem of a figure and of a ratio', () => {
    answer(AL_NOOR);
    choose('figure:revenue');
    expect(text(panel.querySelector('.problem'))).toBe(
      'Different amounts in 2-profit-and-loss.pdf page 1, 4-draft-summary.pdf page 1.',
    );
    expect(groups()).toEqual({ Ratios: ['Net profit margin Not calculated'] });
    choose('ratio:net_profit_margin');
    expect(text(panel.querySelector('.problem'))).toBe('Needs a clear figure for: revenue.');
  });

  it('lists the loan request, and says when nothing is linked', () => {
    answer(AL_NOOR);
    choose('figure:new_loan_payments');
    expect(groups()['Found on']).toEqual(['Loan request From the case']);
    choose('document:doc-4');
    expect(text(panel.querySelector('.chosen'))).toContain('Nothing is linked to it.');
  });

  it('asks the parent to open a page, also for the chosen page itself', () => {
    const asked: PageChoice[] = [];
    fixture.componentInstance.showPage.subscribe((page) => asked.push(page));
    answer(DUBAI_STAR);
    choose('ratio:overdue_share');
    const links = panel.querySelectorAll<HTMLButtonElement>('.groups button.link');
    expect(Array.from(links).map(text)).toEqual([
      'dubai-star-trading-2025.pdf, page 1',
      'dubai-star-trading-2025.pdf, page 3',
    ]);
    links[1].click();
    choose('page:doc-1:2');
    panel.querySelector<HTMLButtonElement>('.groups button.link')!.click();
    expect(asked).toEqual([
      { documentId: 'doc-1', pageNumber: 3 },
      { documentId: 'doc-1', pageNumber: 2 },
    ]);
  });

  it('says which documents are missing, and loads again on request', () => {
    answer({ ...AL_NOOR, documents_processing: 1, documents_failed: 2 });
    choose('ratio:current_ratio');
    expect(text(panel)).toContain('1 document still processing. Its figures are not included yet.');
    expect(text(panel)).toContain('2 documents could not be processed and are not included.');
    button('Load again')!.click();
    fixture.detectChanges();
    expect(api.sent).toHaveLength(2);
    answer({ ...AL_NOOR, documents_failed: 1 });
    // The chosen box is forgotten, and there is nothing left to wait for.
    expect(marked()).toEqual([]);
    expect(button('Load again')).toBeUndefined();
    expect(text(panel)).toContain('1 document could not be processed and is not included.');
  });

  it('shows a text instead of the picture when no document is in the graph', () => {
    const nodes = AL_NOOR.nodes.filter((node) => node.kind === 'figure' || node.kind === 'ratio');
    const empty: CaseGraph = { ...AL_NOOR, nodes, edges: [] };
    answer({ ...empty, documents_failed: 1 });
    expect(text(panel.querySelector('.empty'))).toBe(EMPTY_TEXT);
    expect(panel.querySelector('.map')).toBeNull();

    setInput('case', CASE_D);
    answer({ ...empty, documents_processing: 2, documents_failed: 1 });
    expect(text(panel.querySelector('.empty'))).toBe(READING_TEXT);
    expect(button('Load again')).toBeDefined();
  });

  it('shows an error with "Try again"', () => {
    fail(500, null);
    expect(text(panel.querySelector('[role=alert]'))).toBe(LOAD_ERROR);
    button('Try again')!.click();
    fixture.detectChanges();
    expect(panel.querySelector('[role=alert]')).toBeNull();
    const detail = 'The database is not available now. Please try again in a minute.';
    fail(503, { detail });
    expect(text(panel.querySelector('[role=alert]'))).toBe(`${LOAD_ERROR} ${detail}`);
  });

  it('loads when the tab opens, and never shows the graph of another case', () => {
    const first = api.sent[0];
    setInput('case', CASE_D);
    expect(api.sent.map((request) => request.caseId)).toEqual(['case-a', 'case-d']);
    answer(DUBAI_STAR);
    // The late answer for the first case changes nothing.
    first.answer.next(AL_NOOR);
    fixture.detectChanges();
    expect(text(panel)).not.toContain('1-balance-sheet.pdf');

    setInput('active', false);
    expect(api.sent).toHaveLength(2);
    setInput('active', true);
    expect(api.sent).toHaveLength(3);
    // The old picture is gone while the new one loads.
    expect(panel.querySelector('.map')).toBeNull();
  });

  it('shows a file name as plain text', () => {
    const graph: CaseGraph = structuredClone(AL_NOOR);
    for (const node of graph.nodes) {
      if (node.kind === 'document' && node.document_id === 'doc-4') {
        node.filename = '<img src=x onerror=alert(1)>.pdf';
      }
    }
    answer(graph);
    expect(panel.querySelector('img')).toBeNull();
    expect(text(box('document:doc-4'))).toContain('<img src=x onerror=alert(1)>.pdf');
  });
});
