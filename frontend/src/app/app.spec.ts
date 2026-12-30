// Tests for the main screen. Run them from the frontend folder with: npm test
// No real API is used. The tests catch each request and send back a made-up answer.

import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import {
  ComponentFixture,
  DeferBlockBehavior,
  DeferBlockState,
  TestBed,
} from '@angular/core/testing';
import { App } from './app';
import { CaseGraph, CreditCase } from './api/cases-api';
import { AL_NOOR } from './graph/sample-graphs';

// The API's answer when its database is down.
const DOWN = { detail: 'The database is not available right now. Please try again in a minute.' };
const NO_CONTENT = { status: 204, statusText: 'No Content' };
const UNAVAILABLE = { status: 503, statusText: 'Service Unavailable' };

// A made-up case that the pretend API returns.
const SAVED: CreditCase = {
  id: 'b35f6d21-4f44-4cfd-9c7d-ba41108c84c8',
  company_name: 'Dubai Star Trading LLC',
  requested_amount: '250000.50',
  currency: 'AED',
  loan_months: 36,
  interest_rate: '8.00',
  status: 'draft',
  created_at: '2026-12-21T05:20:44Z',
};

const DOCUMENTS = `/api/cases/${SAVED.id}/documents`;
const GRAPH = `/api/cases/${SAVED.id}/graph`;
const HISTORY = `/api/cases/${SAVED.id}/audit-events?limit=50&offset=0`;
// How long a test waits for the code of a tab, in ms. Less than the 5 s a test may take.
const LONGEST_WAIT = 4000;
// The list asks for 21 cases to know if there is an older page, and shows 20.
const FIRST_PAGE = '/api/cases?limit=21&offset=0';
const SECOND_PAGE = '/api/cases?limit=21&offset=20';

// Made-up cases named 'Company 1', 'Company 2' and so on, newest first.
function makeCases(count: number, firstNumber = 1) {
  const cases: CreditCase[] = [];
  for (let i = 0; i < count; i++) {
    const number = firstNumber + i;
    cases.push({ ...SAVED, id: `case-${number}`, company_name: `Company ${number}` });
  }
  return cases;
}

describe('App', () => {
  let fixture: ComponentFixture<App>;
  let http: HttpTestingController;
  let page: HTMLElement;

  // Runs before every test: build a fresh screen.
  beforeEach(async () => {
    // jsdom has no modal dialogs yet.
    HTMLDialogElement.prototype.close ??= () => {};
    HTMLDialogElement.prototype.showModal ??= () => {};
    TestBed.configureTestingModule({
      imports: [App],
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    fixture = TestBed.createComponent(App);
    http = TestBed.inject(HttpTestingController);
    page = fixture.nativeElement;
    await fixture.whenStable();
  });

  // Runs after every test: fail if a request was sent that we did not expect.
  // The memo panel (spec 07) asks for the open case's agent runs; these tests are not
  // about it, so it gets an empty list first.
  afterEach(() => {
    // A request of a case that is no longer open was cancelled, and needs no answer.
    for (const request of http.match((sent) => sent.url.endsWith('/agent-runs'))) {
      if (!request.cancelled) {
        request.flush([]);
      }
    }
    http.verify();
  });

  // Type into the form and submit it, like a user would.
  async function fillAndSubmit(company: string, amount: string, months = '36', rate = '8') {
    for (const [id, value] of [
      ['company', company],
      ['amount', amount],
      ['months', months],
      ['rate', rate],
    ]) {
      const input = page.querySelector<HTMLInputElement>(`#${id}`)!;
      input.value = value;
      input.dispatchEvent(new Event('input'));
    }
    page.querySelector('dialog form')!.dispatchEvent(new Event('submit'));
    await fixture.whenStable();
  }

  /** Not whenStable(): it would wait for the documents request, which has no answer yet. */
  async function render() {
    await new Promise((done) => setTimeout(done));
    fixture.detectChanges();
  }

  it('shows the cases from the API and opens the newest one', async () => {
    http.expectOne(FIRST_PAGE).flush([SAVED, { ...SAVED, id: 'older', company_name: 'Older' }]);
    await render();
    const cases = page.querySelectorAll('nav li');
    expect(cases.length).toBe(2);
    expect(cases[0].textContent).toContain('Dubai Star Trading LLC');
    expect(cases[0].textContent).toContain('AED 250,000.50');
    expect(page.querySelector('h1')!.textContent).toBe('Dubai Star Trading LLC');
    expect(page.querySelector('dl')!.textContent).toMatch(/36\s+months at\s+8% a year/);
    http.expectOne(DOCUMENTS).flush([]);
  });

  it('opens an older case that has no loan terms', async () => {
    http.expectOne(FIRST_PAGE).flush([{ ...SAVED, loan_months: null, interest_rate: null }]);
    await render();
    expect(page.querySelector('dl')!.textContent).not.toContain('Loan terms');
    http.expectOne(DOCUMENTS).flush([]);
  });

  it('sends the amount as an exact string, then opens the new case', async () => {
    http.expectOne(FIRST_PAGE).flush([]);
    await fillAndSubmit('Dubai Star Trading LLC', '250000.50');

    const post = http.expectOne({ method: 'POST', url: '/api/cases' });
    expect(post.request.body).toEqual({
      company_name: 'Dubai Star Trading LLC',
      requested_amount: '250000.50',
      currency: 'AED',
      loan_months: 36,
      interest_rate: '8',
    });
    post.flush(SAVED);
    http.expectOne(FIRST_PAGE).flush([SAVED]);
    await render();
    expect(page.querySelectorAll('nav li').length).toBe(1);
    expect(page.querySelector('h1')!.textContent).toBe('Dubai Star Trading LLC');
    http.expectOne(DOCUMENTS).flush([]);
  });

  it.each(['0', '-5', '10.555', '250,000', 'abc'])('does not send amount %s', async (amount) => {
    http.expectOne(FIRST_PAGE).flush([]);
    await fillAndSubmit('Dubai Star Trading LLC', amount);
    http.expectNone({ method: 'POST', url: '/api/cases' });
    expect(page.querySelector('#amount-error')!.textContent).toContain('above zero');
  });

  it.each([
    ['0', '8', '#months-error'],
    ['361', '8', '#months-error'],
    ['12.5', '8', '#months-error'],
    ['36', '-1', '#rate-error'],
    ['36', '100.01', '#rate-error'],
    ['36', '8.125', '#rate-error'],
  ])('does not send %s months at %s%', async (months, rate, error) => {
    http.expectOne(FIRST_PAGE).flush([]);
    await fillAndSubmit('Dubai Star Trading LLC', '100', months, rate);
    http.expectNone({ method: 'POST', url: '/api/cases' });
    expect(page.querySelector(error)!.textContent).toContain('Enter a');
  });

  it.each([
    ['1', '0'],
    ['360', '100'],
  ])('accepts %s months at %s%', async (months, rate) => {
    http.expectOne(FIRST_PAGE).flush([]);
    await fillAndSubmit('Dubai Star Trading LLC', '100', months, rate);
    const { body } = http.expectOne({ method: 'POST', url: '/api/cases' }).request;
    expect([body.loan_months, body.interest_rate]).toEqual([Number(months), rate]);
  });

  it('sends the chosen currency, and only shows errors after typing or submitting', async () => {
    http.expectOne(FIRST_PAGE).flush([]);
    page.querySelector('#company')!.dispatchEvent(new Event('blur'));
    await fixture.whenStable();
    expect(page.querySelector('#company-error')!.textContent!.trim()).toBe('');

    const [, usd] = page.querySelectorAll<HTMLInputElement>('input[type=radio]');
    usd.click();
    await fillAndSubmit('Dubai Star Trading LLC', '100');
    const post = http.expectOne({ method: 'POST', url: '/api/cases' });
    expect(post.request.body.currency).toBe('USD');
  });

  it('keeps the typed values when saving fails', async () => {
    http.expectOne(FIRST_PAGE).flush([]);
    await fillAndSubmit('Dubai Star Trading LLC', '100');
    http
      .expectOne({ method: 'POST', url: '/api/cases' })
      .flush(null, { status: 500, statusText: 'Server Error' });
    await fixture.whenStable();
    expect(page.querySelector('form [role=alert]')!.textContent).toContain('was not saved');
    expect(page.querySelector<HTMLInputElement>('#company')!.value).toBe('Dubai Star Trading LLC');
  });

  it('says to try saving again in a minute when the database is down', async () => {
    http.expectOne(FIRST_PAGE).flush([]);
    await fillAndSubmit('Dubai Star Trading LLC', '100');
    http.expectOne({ method: 'POST', url: '/api/cases' }).flush(DOWN, UNAVAILABLE);
    await fixture.whenStable();
    expect(page.querySelector('form [role=alert]')!.textContent).toBe(DOWN.detail);
  });

  // --- The tabs of a case ---

  // The parts of the case that are not hidden.
  function openPanels() {
    const open: string[] = [];
    for (const panel of page.querySelectorAll<HTMLElement>('[role=tabpanel]')) {
      if (!panel.hidden) {
        open.push(panel.id);
      }
    }
    return open;
  }

  // The History panel's code is downloaded a moment after its tab opens, and only then does
  // it ask for the history. Wait until the panel is on the page. The limit is a time and not
  // a number of turns: on a busy computer 50 turns can pass before the code has arrived.
  async function renderHistory() {
    const end = Date.now() + LONGEST_WAIT;
    while (Date.now() < end) {
      await render();
      if (page.querySelector('#panel-history section.history') !== null) {
        return;
      }
    }
    throw new Error('The History panel was not shown.');
  }

  // The same for the Knowledge graph panel: wait until it asks for the graph, then answer.
  async function answerGraph(graph: CaseGraph) {
    const end = Date.now() + LONGEST_WAIT;
    while (Date.now() < end) {
      await render();
      const [request] = http.match(GRAPH);
      if (request !== undefined) {
        request.flush(graph);
        await render();
        return;
      }
    }
    throw new Error('The Knowledge graph panel did not ask for the graph.');
  }

  it('shows one part of the case at a time, by click and by arrow key', async () => {
    http.expectOne(FIRST_PAGE).flush([SAVED]);
    await render();
    http.expectOne(DOCUMENTS).flush([]);
    expect(openPanels()).toEqual(['panel-analysis']);

    click('Credit memo');
    expect(openPanels()).toEqual(['panel-memo']);

    // History is the last tab. After it comes the first one again.
    const right = new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true });
    page.querySelector('#tab-memo')!.dispatchEvent(right);
    fixture.detectChanges();
    expect(openPanels()).toEqual(['panel-graph']);
    await answerGraph(AL_NOOR);
    page.querySelector('#tab-graph')!.dispatchEvent(right);
    fixture.detectChanges();
    expect(openPanels()).toEqual(['panel-history']);
    await renderHistory();
    http.expectOne(HISTORY).flush([]);
    page.querySelector('#tab-history')!.dispatchEvent(right);
    fixture.detectChanges();
    expect(openPanels()).toEqual(['panel-analysis']);
    expect(page.querySelector('#tab-analysis')!.getAttribute('aria-selected')).toBe('true');
  });

  it('loads the history when its tab opens, and again each time it opens', async () => {
    http.expectOne(FIRST_PAGE).flush([SAVED]);
    await render();
    http.expectOne(DOCUMENTS).flush([]);
    // Closed: no request yet.
    http.expectNone(HISTORY);

    click('History');
    expect(openPanels()).toEqual(['panel-history']);
    await renderHistory();
    http.expectOne(HISTORY).flush([
      {
        id: 'event-1',
        seq: 1,
        happened_at: '2026-12-24T10:42:00Z',
        actor: 'analyst',
        action: 'case_created',
        subject_id: SAVED.id,
        detail: null,
      },
    ]);
    await render();
    expect(page.querySelector('#panel-history .events')!.textContent).toContain('Case created');

    click('Analysis');
    click('History');
    await renderHistory();
    http.expectOne(HISTORY).flush([]);
    await render();
    expect(page.querySelector('#panel-history')!.textContent).toContain(
      'Nothing has happened in this case yet.',
    );
  });

  it('loads the knowledge graph when its tab opens, and opens a page on the first tab', async () => {
    const statement = {
      id: 'doc-1',
      case_id: SAVED.id,
      filename: '1-balance-sheet.pdf',
      size_bytes: 2000,
      page_count: 1,
      pages_without_text: [],
      pages_with_hidden_text: [],
      pages_read_by_ocr: [],
      pages_without_ocr: [],
      uploaded_at: '2026-12-21T05:40:00Z',
      status: 'ready',
      error: null,
      processed_at: '2026-12-21T05:40:03Z',
      tries: 1,
    };
    http.expectOne(FIRST_PAGE).flush([SAVED]);
    await render();
    http.expectOne(DOCUMENTS).flush([statement]);
    await render();
    // The results of the first tab are not part of this test.
    http.expectOne(`/api/cases/${SAVED.id}/analysis`).flush(null, UNAVAILABLE);
    http.expectOne(`/api/cases/${SAVED.id}/trends`).flush(null, UNAVAILABLE);
    // Closed: no request yet.
    http.expectNone(GRAPH);

    click('Knowledge graph');
    await answerGraph(AL_NOOR);
    const panel = page.querySelector('#panel-graph')!;
    panel.querySelector<HTMLButtonElement>('[data-box="page:doc-1:1"]')!.click();
    fixture.detectChanges();
    panel.querySelector<HTMLButtonElement>('.groups button.link')!.click();
    await render();
    const pages = [{ page_number: 1, text: 'Total current assets 880,000' }];
    http.expectOne(`${DOCUMENTS}/doc-1/pages`).flush(pages);
    await render();
    expect(openPanels()).toEqual(['panel-analysis']);
    expect(page.querySelector('#panel-analysis .source')!.textContent).toContain(
      'Total current assets 880,000',
    );
  });

  it('keeps the open tab when another case is chosen', async () => {
    http.expectOne(FIRST_PAGE).flush(makeCases(2));
    await render();
    http.expectOne('/api/cases/case-1/documents').flush([]);
    click('Ask the documents');
    page.querySelectorAll<HTMLButtonElement>('nav li button')[1].click();
    fixture.detectChanges();
    http.expectOne('/api/cases/case-2/documents').flush([]);
    expect(page.querySelector('h1')!.textContent).toBe('Company 2');
    expect(openPanels()).toEqual(['panel-ask']);
  });

  // --- Deleting a case (spec 19) ---

  const FIRST_CASE = '/api/cases/case-1';

  // Two cases, the first one open, and the window that asks before it is deleted.
  async function askToDelete(count = 2) {
    http.expectOne(FIRST_PAGE).flush(makeCases(count));
    await render();
    http.expectOne(`${FIRST_CASE}/documents`).flush([]);
    click('Delete case');
    await vi.waitFor(() => {
      fixture.detectChanges();
      expect(deleteWindow()).not.toBeNull();
    });
  }

  function deleteWindow() {
    return page.querySelector<HTMLDialogElement>('app-delete-case dialog');
  }

  // A button inside the window.
  function windowButton(index: number) {
    return deleteWindow()!.querySelectorAll<HTMLButtonElement>('.actions button')[index];
  }

  // jsdom's stand-in for close() does not tell the page, so the test sends the event.
  async function closeWindow() {
    deleteWindow()?.dispatchEvent(new Event('close'));
    await render();
  }

  it('asks first, and "Cancel" deletes nothing', async () => {
    await askToDelete();
    expect(deleteWindow()!.textContent).toContain('Company 1');
    expect(deleteWindow()!.textContent).toContain('AED 250,000.50');
    windowButton(0).click();
    await closeWindow();
    expect(deleteWindow()).toBeNull();
    expect(page.querySelector('h1')!.textContent).toBe('Company 1');
  });

  it('does not ask about a case when another one was opened meanwhile', async () => {
    http.expectOne(FIRST_PAGE).flush(makeCases(2));
    await render();
    http.expectOne(`${FIRST_CASE}/documents`).flush([]);
    // The code of the window is still loading when the user picks the other case.
    click('Delete case');
    page.querySelectorAll<HTMLButtonElement>('nav li button')[1].click();
    fixture.detectChanges();
    http.expectOne('/api/cases/case-2/documents').flush([]);
    await new Promise((done) => setTimeout(done, 100));
    fixture.detectChanges();
    expect(page.querySelector('h1')!.textContent).toBe('Company 2');
    expect(deleteWindow()).toBeNull();
  });

  it('deletes the case once, says so and opens the newest one left', async () => {
    await askToDelete();
    windowButton(1).click();
    windowButton(1).click();
    fixture.detectChanges();
    expect(windowButton(0).disabled).toBe(true);
    http.expectOne({ method: 'DELETE', url: FIRST_CASE }).flush(null, NO_CONTENT);
    await closeWindow();
    // Nothing of the deleted case is left while the list loads.
    expect(page.querySelector('main')!.textContent).not.toContain('Company 1 ');
    expect(page.querySelector('.case-header')).toBeNull();
    expect(page.querySelectorAll('nav li').length).toBe(0);
    http.expectOne(FIRST_PAGE).flush(makeCases(1, 2));
    await render();
    http.expectOne('/api/cases/case-2/documents').flush([]);
    expect(page.querySelector('[role=status]')!.textContent).toBe('Case deleted: Company 1.');
    expect(page.querySelector('h1')!.textContent).toBe('Company 2');
    expect(deleteWindow()).toBeNull();
  });

  it('shows the help text after the last case was deleted', async () => {
    await askToDelete(1);
    windowButton(1).click();
    http.expectOne({ method: 'DELETE', url: FIRST_CASE }).flush(null, NO_CONTENT);
    await closeWindow();
    http.expectOne(FIRST_PAGE).flush([]);
    await render();
    expect(page.querySelector('main')!.textContent).toContain('No cases yet');
  });

  it('goes back to the first page of the list', async () => {
    http.expectOne(FIRST_PAGE).flush(makeCases(21));
    await render();
    http.expectOne(`${FIRST_CASE}/documents`).flush([]);
    click('Older');
    http.expectOne(SECOND_PAGE).flush(makeCases(1, 21));
    await render();
    click('Delete case');
    await vi.waitFor(() => {
      fixture.detectChanges();
      expect(deleteWindow()).not.toBeNull();
    });
    windowButton(1).click();
    http.expectOne({ method: 'DELETE', url: FIRST_CASE }).flush(null, NO_CONTENT);
    await closeWindow();
    http.expectOne(FIRST_PAGE).flush(makeCases(20, 2));
    await render();
    http.expectOne('/api/cases/case-2/documents').flush([]);
    expect(page.querySelector('h1')!.textContent).toBe('Company 2');
  });

  it('keeps the case when agents are working on it, also after an unclear first try', async () => {
    await askToDelete();
    windowButton(1).click();
    http.expectOne({ method: 'DELETE', url: FIRST_CASE }).flush(DOWN, UNAVAILABLE);
    windowButton(1).click();
    const detail = 'Agents are working on this case. Wait until they finish, then delete it.';
    http
      .expectOne({ method: 'DELETE', url: FIRST_CASE })
      .flush({ detail }, { status: 409, statusText: 'Conflict' });
    fixture.detectChanges();
    expect(deleteWindow()!.querySelector('[role=alert]')!.textContent).toBe(detail);
    await closeWindow();
    // Nothing changed, so nothing is loaded again (http.verify checks it).
    expect(page.querySelector('h1')!.textContent).toBe('Company 1');
  });

  it('treats a case that is already gone like a deleted one', async () => {
    await askToDelete();
    windowButton(1).click();
    http
      .expectOne({ method: 'DELETE', url: FIRST_CASE })
      .flush({ detail: 'Case not found' }, { status: 404, statusText: 'Not Found' });
    await closeWindow();
    http.expectOne(FIRST_PAGE).flush([]);
    await render();
    expect(page.querySelector('[role=status]')!.textContent).toBe('This case was already deleted.');
  });

  it('says "may not" without a clear answer, and loads the list when the window closes', async () => {
    await askToDelete();
    windowButton(1).click();
    http.expectOne({ method: 'DELETE', url: FIRST_CASE }).flush(DOWN, UNAVAILABLE);
    fixture.detectChanges();
    expect(deleteWindow()!.querySelector('[role=alert]')!.textContent).toBe(
      `The case may not have been deleted. ${DOWN.detail}`,
    );
    // The window can be used again.
    expect(windowButton(1).disabled).toBe(false);
    await closeWindow();
    http.expectOne(FIRST_PAGE).flush(makeCases(1, 2));
    await render();
    http.expectOne('/api/cases/case-2/documents').flush([]);
    expect(page.querySelector('h1')!.textContent).toBe('Company 2');
    expect(page.querySelector('[role=status]')!.textContent).toBe('');
  });

  it('opens the window again when Escape closed it during the delete', async () => {
    await askToDelete();
    const opened = vi.fn();
    deleteWindow()!.showModal = opened;
    windowButton(1).click();
    const escape = new Event('cancel', { cancelable: true });
    deleteWindow()!.dispatchEvent(escape);
    expect(escape.defaultPrevented).toBe(true);
    await closeWindow();
    expect(opened).toHaveBeenCalledOnce();
    http.expectOne({ method: 'DELETE', url: FIRST_CASE }).flush(null, NO_CONTENT);
    await closeWindow();
    http.expectOne(FIRST_PAGE).flush([]);
    await render();
    expect(page.querySelector('[role=status]')!.textContent).toBe('Case deleted: Company 1.');
  });

  // --- Paging through the case list ---

  // Find a button by its visible text, such as 'Older'.
  function button(text: string) {
    const buttons = Array.from(page.querySelectorAll<HTMLButtonElement>('button'));
    return buttons.find((item) => item.textContent!.trim() === text)!;
  }

  // Click a button and update the screen.
  function click(text: string) {
    button(text).click();
    fixture.detectChanges();
  }

  it('shows 20 cases and an "Older" page when 21 came back', async () => {
    http.expectOne(FIRST_PAGE).flush(makeCases(21));
    await render();
    http.expectOne('/api/cases/case-1/documents').flush([]);
    expect(page.querySelectorAll('nav li').length).toBe(20);
    expect(page.querySelector('.pager')!.textContent).toContain('Cases 1 to 20');
    expect(button('Newer').disabled).toBe(true);
    expect(button('Older').disabled).toBe(false);

    click('Older');
    // Both buttons wait while the page loads, so a double click skips only one page.
    expect(button('Newer').disabled).toBe(true);
    expect(button('Older').disabled).toBe(true);
    http.expectOne(SECOND_PAGE).flush(makeCases(1, 21));
    await render();
    expect(page.querySelectorAll('nav li').length).toBe(1);
    expect(page.querySelector('.pager')!.textContent).toContain('Cases 21 to 21');
    expect(button('Newer').disabled).toBe(false);
    expect(button('Older').disabled).toBe(true);

    click('Newer');
    // The buttons stay while the page loads.
    expect(button('Older').disabled).toBe(true);
    http.expectOne(FIRST_PAGE).flush(makeCases(21));
    await render();
    expect(page.querySelector('.pager')!.textContent).toContain('Cases 1 to 20');
  });

  it('has no older page when exactly 20 came back', async () => {
    http.expectOne(FIRST_PAGE).flush(makeCases(20));
    await render();
    http.expectOne('/api/cases/case-1/documents').flush([]);
    expect(page.querySelectorAll('nav li').length).toBe(20);
    // One page only: there is nothing to turn, so the two buttons are not shown.
    expect(page.querySelector('.pager')).toBeNull();
  });

  it('keeps the open case when it is not on the shown page', async () => {
    http.expectOne(FIRST_PAGE).flush(makeCases(21));
    await render();
    http.expectOne('/api/cases/case-1/documents').flush([]);
    click('Older');
    http.expectOne(SECOND_PAGE).flush(makeCases(1, 21));
    await render();
    // Company 1 is still open, and no row on page 2 is marked as the open case.
    expect(page.querySelector('h1')!.textContent).toBe('Company 1');
    expect(page.querySelector('[aria-current=true]')).toBeNull();
  });

  it('says "No more cases" on an empty later page, with "Newer" enabled', async () => {
    http.expectOne(FIRST_PAGE).flush(makeCases(21));
    await render();
    http.expectOne('/api/cases/case-1/documents').flush([]);
    click('Older');
    http.expectOne(SECOND_PAGE).flush([]);
    await render();
    expect(page.querySelector('.rail')!.textContent).toContain('No more cases');
    expect(page.querySelector('main')!.textContent).not.toContain('No cases yet');
    expect(button('Newer').disabled).toBe(false);
    expect(button('Older').disabled).toBe(true);
  });

  it('says "No cases yet" on an empty first page', async () => {
    http.expectOne(FIRST_PAGE).flush([]);
    await render();
    expect(page.querySelector('main')!.textContent).toContain('No cases yet');
    expect(page.querySelector('.rail')!.textContent).not.toContain('No more cases');
    expect(page.querySelector('.pager')).toBeNull();
  });

  it('says to try again in a minute when the database is down', async () => {
    http.expectOne(FIRST_PAGE).flush(DOWN, UNAVAILABLE);
    await render();
    expect(page.querySelector('.rail [role=alert]')!.textContent).toBe(
      `Cases could not be loaded. ${DOWN.detail}`,
    );
  });

  it('"Try again" loads the same page again', async () => {
    http.expectOne(FIRST_PAGE).flush(makeCases(21));
    await render();
    http.expectOne('/api/cases/case-1/documents').flush([]);
    click('Older');
    http.expectOne(SECOND_PAGE).flush(null, { status: 500, statusText: 'Server Error' });
    await render();
    expect(page.querySelector('.rail [role=alert]')!.textContent).toContain('could not be loaded');
    // After a failed load we do not know what comes next, so "Older" cannot skip ahead.
    expect(button('Older').disabled).toBe(true);
    expect(button('Newer').disabled).toBe(false);

    click('Try again');
    http.expectOne(SECOND_PAGE).flush(makeCases(1, 21));
    await render();
    expect(page.querySelector('.pager')!.textContent).toContain('Cases 21 to 21');
  });

  it('unfolds the case list when it fails to load, so a phone shows the error too', async () => {
    // On a phone the list is folded away, and it holds the error and "Try again".
    http.expectOne(FIRST_PAGE).flush(null, { status: 500, statusText: 'Server Error' });
    await render();
    expect(page.querySelector('.rail-list.open [role=alert]')).not.toBeNull();

    click('Try again');
    http.expectOne(FIRST_PAGE).flush([SAVED]);
    await render();
    http.expectOne(DOCUMENTS).flush([]);
    expect(page.querySelector('.rail-list.open')).toBeNull();
  });

  it('stops waiting for an older page when a case is created meanwhile', async () => {
    http.expectOne(FIRST_PAGE).flush(makeCases(21));
    await render();
    http.expectOne('/api/cases/case-1/documents').flush([]);
    click('Older');
    const older = http.expectOne(SECOND_PAGE);

    await fillAndSubmit('Dubai Star Trading LLC', '250000.50');
    http.expectOne({ method: 'POST', url: '/api/cases' }).flush(SAVED);
    // Only the first page counts now, so a late answer for page 2 cannot replace it.
    expect(older.cancelled).toBe(true);
    http.expectOne(FIRST_PAGE).flush([SAVED]);
    await render();
    http.expectOne(DOCUMENTS).flush([]);
  });

  it('says that a case was created, outside the bar at the top, until a case is opened', async () => {
    http.expectOne(FIRST_PAGE).flush([]);
    await render();
    await fillAndSubmit('Dubai Star Trading LLC', '250000.50');
    http.expectOne({ method: 'POST', url: '/api/cases' }).flush(SAVED);
    http.expectOne(FIRST_PAGE).flush([SAVED]);
    await render();
    http.expectOne(DOCUMENTS).flush([]);
    const message = page.querySelector('main > .saved')!;
    expect(message.textContent).toBe('Case created for Dubai Star Trading LLC.');

    page.querySelector<HTMLButtonElement>('nav li button')!.click();
    fixture.detectChanges();
    expect(message.textContent).toBe('');
  });

  it('goes back to the first page after creating a case', async () => {
    http.expectOne(FIRST_PAGE).flush(makeCases(21));
    await render();
    http.expectOne('/api/cases/case-1/documents').flush([]);
    click('Older');
    http.expectOne(SECOND_PAGE).flush(makeCases(1, 21));
    await render();

    await fillAndSubmit('Dubai Star Trading LLC', '250000.50');
    http.expectOne({ method: 'POST', url: '/api/cases' }).flush(SAVED);
    http.expectOne(FIRST_PAGE).flush([SAVED, ...makeCases(20)]);
    await render();
    http.expectOne(DOCUMENTS).flush([]);
    expect(page.querySelector('.pager')!.textContent).toContain('Cases 1 to 20');
    expect(page.querySelector('[aria-current=true]')!.textContent).toContain(
      'Dubai Star Trading LLC',
    );
  });
});

describe('App, when the code of a part cannot be downloaded', () => {
  it('says so in the part, and for "New case" only after the button is pressed', async () => {
    TestBed.configureTestingModule({
      imports: [App],
      providers: [provideHttpClient(), provideHttpClientTesting()],
      deferBlockBehavior: DeferBlockBehavior.Manual, // The test decides what each part shows.
    });
    const fixture = TestBed.createComponent(App);
    const page: HTMLElement = fixture.nativeElement;
    const http = TestBed.inject(HttpTestingController);
    http.expectOne(FIRST_PAGE).flush([SAVED]);
    fixture.detectChanges();
    http.expectOne(DOCUMENTS).flush([]);
    const parts = await fixture.getDeferBlocks();
    expect(parts.length).toBe(5);
    for (const part of parts) {
      await part.render(DeferBlockState.Error);
    }

    expect(page.querySelector('#panel-ask')!.textContent).toContain('could not be loaded');
    expect(page.querySelector('#panel-memo')!.textContent).toContain('could not be loaded');
    expect(page.querySelector('#panel-graph')!.textContent).toContain('could not be loaded');
    expect(page.querySelector('#panel-history')!.textContent).toContain('could not be loaded');
    expect(page.querySelector('.load-failed-window')).toBeNull();

    page.querySelector<HTMLButtonElement>('.new-case')!.click();
    fixture.detectChanges();
    expect(page.querySelector('.load-failed-window')!.textContent).toContain('could not be loaded');
  });
});
