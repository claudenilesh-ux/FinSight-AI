// Tests for the "Credit memo" panel (spec 07, R23). The API's answers are made up and
// sent with HttpTestingController, so the real CasesApi builds every request.

import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { CaseMemo } from './case-memo';
import { AgentRun, AgentRunDetail, AgentStep, CreditCase, Memo } from '../api/cases-api';

const CASE_A: CreditCase = {
  id: 'case-a',
  company_name: 'Dubai Star Trading LLC',
  requested_amount: '250000',
  currency: 'AED',
  loan_months: 36,
  interest_rate: '8',
  status: 'draft',
  created_at: '2026-12-22T10:00:00Z',
};
const CASE_B: CreditCase = { ...CASE_A, id: 'case-b', company_name: 'Al Noor Foods LLC' };

const RUNS_A = '/api/cases/case-a/agent-runs';
const RUN_A = '/api/cases/case-a/agent-runs/run-1';
const MEMO_A = '/api/cases/case-a/memos/memo-1';
const RUNS_B = '/api/cases/case-b/agent-runs';

const RUN: AgentRun = {
  id: 'run-1',
  case_id: 'case-a',
  status: 'running',
  stop_reason: null,
  stop_message: null,
  trace_id: 'a'.repeat(32),
  model: 'mock',
  prompt_version: 'agent_step v1',
  steps_used: 3,
  step_budget: 9,
  most_steps: 16,
  tokens_in: 900,
  tokens_out: 100,
  token_budget: 60000,
  created_at: '2026-12-22T10:00:00Z',
  started_at: '2026-12-22T10:00:01Z',
  finished_at: null,
  memo_id: null,
};

function step(number: number, fields: Partial<AgentStep>): AgentStep {
  return {
    step_number: number,
    tool: 'get_ratios',
    arguments: {},
    outcome: 'ok',
    progress: true,
    summary: {},
    tokens_in: 300,
    tokens_out: 30,
    attempts: 1,
    latency_ms: 12,
    created_at: '2026-12-22T10:00:02Z',
    ...fields,
  };
}

const STEPS: AgentStep[] = [
  step(1, { tool: 'get_ratios', summary: { ratios_with_value: 6 } }),
  step(2, { tool: 'get_figures', summary: { figures_found: 9 } }),
  step(3, {
    tool: 'search_documents',
    arguments: { query: '<b>x</b>' },
    summary: {
      retrieval_mode: 'hybrid',
      results: [
        { filename: 'dubai-star-notes-2025.pdf', page: 3 },
        { filename: 'dubai-star-trading-2025.pdf', page: 1 },
      ],
      new_chunks: 2,
    },
  }),
];

const RUNNING: AgentRunDetail = { ...RUN, steps: STEPS };
const QUEUED: AgentRunDetail = {
  ...RUN,
  status: 'queued',
  steps_used: 0,
  step_budget: 6,
  steps: [],
};
const COMPLETED: AgentRunDetail = {
  ...RUN,
  status: 'completed',
  stop_reason: 'completed',
  stop_message: 'The memo is drafted.',
  steps_used: 8,
  step_budget: 13,
  tokens_in: 4000,
  tokens_out: 321,
  finished_at: '2026-12-22T10:00:09Z',
  memo_id: 'memo-1',
  steps: STEPS,
};
const STOPPED: AgentRunDetail = {
  ...RUN,
  status: 'stopped',
  stop_reason: 'repeated_tool_call',
  stop_message: 'The agent repeated the same tool call.',
  finished_at: '2026-12-22T10:00:09Z',
  steps: [
    step(1, { tool: 'get_ratios', summary: { ratios_with_value: 6 } }),
    step(2, {
      tool: 'get_ratios',
      outcome: 'repeated',
      progress: false,
      summary: { error: 'repeated_call', first_step: 1 },
    }),
    step(3, {
      tool: 'draft_memo_section',
      outcome: 'refused',
      progress: false,
      arguments: { section: 'overview', claims: [] },
      summary: { section: 'overview', accepted: false, problems: ['claim 1 has no citation'] },
    }),
    step(4, {
      tool: null,
      arguments: null,
      outcome: 'model_error',
      progress: false,
      summary: { error: 'model_unavailable' },
    }),
  ],
};

const MEMO: Memo = {
  id: 'memo-1',
  case_id: 'case-a',
  run_id: 'run-1',
  status: 'draft',
  version: 1,
  sections: [
    {
      section: 'overview',
      title: 'Overview',
      claims: [
        {
          template:
            '{case:company_name} asks for a loan of {case:requested_amount} over {case:loan_months}.',
          text: 'Dubai Star Trading LLC asks for a loan of AED 250,000.00 over 36 months.',
          citations: [1],
        },
      ],
    },
    {
      section: 'ratios',
      title: 'Ratios against sample limits',
      claims: [
        {
          template: 'Debt service coverage is {ratio:debt_service_coverage}.',
          text: 'Debt service coverage is 1.89 times.',
          citations: [2],
        },
        {
          template: 'Current ratio is {ratio:current_ratio}.',
          text: 'Current ratio is 2.33 times.',
          citations: [3],
        },
      ],
    },
    {
      section: 'document_findings',
      title: 'From the documents',
      claims: [
        {
          template: 'The company met this covenant at the year end.',
          text: 'The company met this covenant at the year end.',
          citations: [4],
        },
      ],
    },
  ],
  citations: [
    {
      number: 1,
      kind: 'case',
      label: 'Case: loan request',
      document_id: null,
      filename: null,
      page: null,
      ratio: null,
    },
    {
      number: 2,
      kind: 'ratio',
      label: 'Ratio: debt service coverage',
      document_id: null,
      filename: null,
      page: null,
      ratio: 'debt_service_coverage',
    },
    {
      number: 3,
      kind: 'ratio',
      label: 'Ratio: current ratio',
      document_id: null,
      filename: null,
      page: null,
      ratio: 'current_ratio',
    },
    {
      number: 4,
      kind: 'document',
      label: 'dubai-star-notes-2025.pdf, page 3',
      document_id: 'doc-1',
      filename: 'dubai-star-notes-2025.pdf',
      page: 3,
      ratio: null,
    },
  ],
  notes: ['1 document is still being read.'],
  problems: [],
  can_approve: true,
  rendered_hash: 'a'.repeat(64),
  decided_by: null,
  decision_comment: null,
  decided_at: null,
  created_at: '2026-12-22T10:00:09Z',
  updated_at: '2026-12-22T10:00:09Z',
  history: [],
};

const CHECK_PROBLEMS = {
  detail: {
    message: 'The memo did not pass the checks.',
    problems: [
      'Ratios against sample limits: claim 1 has a digit; numbers come only from placeholders such as {ratio:debt_service_coverage}',
      'Overview: claim 1 has no citation',
    ],
  },
};

describe('CaseMemo', () => {
  let fixture: ComponentFixture<CaseMemo>;
  let http: HttpTestingController;
  let page: HTMLElement;

  beforeEach(() => {
    TestBed.configureTestingModule({
      imports: [CaseMemo],
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
  });

  afterEach(() => http.verify());
  afterEach(() => vi.useRealTimers());

  // Build the panel for case A. Call vi.useFakeTimers() before this when a test needs it.
  function open() {
    fixture = TestBed.createComponent(CaseMemo);
    fixture.componentRef.setInput('case', CASE_A);
    http = TestBed.inject(HttpTestingController);
    page = fixture.nativeElement;
    fixture.detectChanges();
  }

  // Let the answers reach the screen.
  async function render() {
    if (vi.isFakeTimers()) {
      await vi.advanceTimersByTimeAsync(0);
    } else {
      await new Promise((done) => setTimeout(done));
    }
    fixture.detectChanges();
  }

  async function wait(milliseconds: number) {
    await vi.advanceTimersByTimeAsync(milliseconds);
    fixture.detectChanges();
  }

  async function reply(url: string, body: object, method = 'GET') {
    http.expectOne({ method, url }).flush(body);
    await render();
  }

  async function refuse(url: string, method: string, status: number, body: object) {
    http.expectOne({ method, url }).flush(body, { status, statusText: 'Refused' });
    await render();
  }

  // Open the panel with a completed run and its draft memo.
  async function openWithMemo(memo: Memo = MEMO) {
    open();
    await reply(RUNS_A, [COMPLETED]);
    await reply(RUN_A, COMPLETED);
    await reply(MEMO_A, memo);
  }

  // The panel itself, found by its heading's container.
  function panel(): HTMLElement {
    return page.querySelector<HTMLElement>('section.memo-panel')!;
  }

  function buttonNamed(name: string, inside: HTMLElement = panel()): HTMLButtonElement {
    for (const button of inside.querySelectorAll('button')) {
      if (button.textContent!.trim() === name) {
        return button;
      }
    }
    throw new Error(`No button named ${name}`);
  }

  function hasButton(name: string): boolean {
    for (const button of panel().querySelectorAll('button')) {
      if (button.textContent!.trim() === name) {
        return true;
      }
    }
    return false;
  }

  function runLine(): string {
    return panel().querySelector('.run-line')!.textContent!.trim();
  }

  function alertText(): string {
    const alert = panel().querySelector('[role=alert]');
    if (alert === null) {
      return '';
    }
    return alert.textContent!.replace(/\s+/g, ' ').trim();
  }

  function alertItems(): string[] {
    const items: string[] = [];
    for (const item of panel().querySelectorAll('[role=alert] li')) {
      items.push(item.textContent!.trim());
    }
    return items;
  }

  function traceRows(): HTMLTableRowElement[] {
    return Array.from(panel().querySelectorAll<HTMLTableRowElement>('.trace tbody tr.step'));
  }

  function rowText(row: HTMLElement): string {
    return row.textContent!.replace(/\s+/g, ' ').trim();
  }

  // The texts of a row's cells (or a list's items), joined by one space.
  function partsText(parent: HTMLElement, selector: string): string {
    const parts: string[] = [];
    for (const part of parent.querySelectorAll(selector)) {
      parts.push(rowText(part as HTMLElement));
    }
    return parts.join(' ');
  }

  function cellsText(row: HTMLElement): string {
    return partsText(row, 'td');
  }

  function typeInto(box: HTMLInputElement | HTMLTextAreaElement, text: string) {
    box.value = text;
    box.dispatchEvent(new Event('input'));
    fixture.detectChanges();
  }

  function reviewerBox(): HTMLInputElement {
    return panel().querySelector<HTMLInputElement>('#memo-reviewer')!;
  }

  function commentBox(): HTMLTextAreaElement {
    return panel().querySelector<HTMLTextAreaElement>('#memo-comment')!;
  }

  function claimBoxes(): HTMLTextAreaElement[] {
    return Array.from(panel().querySelectorAll<HTMLTextAreaElement>('.edit-claim textarea'));
  }

  // ---------- The run ----------

  it('shows the button and no run when the case has none', async () => {
    open();
    await reply(RUNS_A, []);
    expect(panel().querySelector('h2')!.textContent).toBe('Credit memo');
    expect(buttonNamed('Draft a credit memo').disabled).toBe(false);
    expect(runLine()).toBe('');
    expect(panel().querySelector('.trace')).toBeNull();
  });

  it('keeps the button disabled while the latest run is queued or running', async () => {
    vi.useFakeTimers();
    open();
    await reply(RUNS_A, [QUEUED]);
    await reply(RUN_A, QUEUED);
    expect(runLine()).toBe('Queued');
    expect(buttonNamed('Draft a credit memo').disabled).toBe(true);

    await wait(2000);
    await reply(RUN_A, RUNNING);
    expect(runLine()).toBe('Running: step 3 of at most 9');
    expect(buttonNamed('Draft a credit memo').disabled).toBe(true);
    fixture.destroy();
  });

  it('starts a run with no body, shows it and polls it', async () => {
    vi.useFakeTimers();
    open();
    await reply(RUNS_A, []);
    buttonNamed('Draft a credit memo').click();
    fixture.detectChanges();
    const post = http.expectOne({ method: 'POST', url: RUNS_A });
    expect(post.request.body).toBeNull();
    // The button waits while the request is on its way.
    expect(buttonNamed('Draft a credit memo').disabled).toBe(true);
    post.flush({ ...RUN, status: 'queued', steps_used: 0, step_budget: 6 });
    await render();
    expect(runLine()).toBe('Queued');

    await wait(2000);
    await reply(RUN_A, RUNNING);
    expect(runLine()).toBe('Running: step 3 of at most 9');
    fixture.destroy();
  });

  it('polls every 2 seconds and stops when the run ends, then loads its memo', async () => {
    vi.useFakeTimers();
    open();
    await reply(RUNS_A, [QUEUED]);
    await reply(RUN_A, QUEUED);

    await wait(1999);
    http.expectNone(RUN_A);
    await wait(1);
    await reply(RUN_A, RUNNING);

    await wait(2000);
    await reply(RUN_A, COMPLETED);
    await reply(MEMO_A, MEMO);
    expect(runLine()).toBe('Finished: the memo is drafted (8 steps, 4,321 tokens)');
    expect(buttonNamed('Draft a credit memo').disabled).toBe(false);

    // The run has ended: no more polling.
    await wait(10000);
    http.expectNone(RUN_A);
  });

  it('stops polling when the case changes, and loads the new case only', async () => {
    vi.useFakeTimers();
    open();
    await reply(RUNS_A, [QUEUED]);
    await reply(RUN_A, QUEUED);
    // A poll is on its way when the case changes.
    await wait(2000);
    const late = http.expectOne(RUN_A);

    fixture.componentRef.setInput('case', CASE_B);
    fixture.detectChanges();
    await reply(RUNS_B, []);
    expect(late.cancelled).toBe(true);
    expect(runLine()).toBe('');

    // No request of the old case after the change.
    await wait(10000);
    http.expectNone((request) => request.url.includes('case-a'));
  });

  it('stops polling when the panel is destroyed', async () => {
    vi.useFakeTimers();
    open();
    await reply(RUNS_A, [RUNNING]);
    await reply(RUN_A, RUNNING);
    fixture.destroy();
    await vi.advanceTimersByTimeAsync(10000);
    http.expectNone(RUN_A);
  });

  it('shows a stopped run with its reason and no memo', async () => {
    open();
    await reply(RUNS_A, [STOPPED]);
    await reply(RUN_A, STOPPED);
    expect(runLine()).toBe('Stopped: The agent repeated the same tool call.');
    expect(panel().querySelector('.memo-document')).toBeNull();
    expect(buttonNamed('Draft a credit memo').disabled).toBe(false);
  });

  it('shows the 409 message when a run is already in progress', async () => {
    open();
    await reply(RUNS_A, []);
    buttonNamed('Draft a credit memo').click();
    fixture.detectChanges();
    await refuse(RUNS_A, 'POST', 409, {
      detail: 'An agent run is already in progress for this case.',
    });
    expect(alertText()).toBe('An agent run is already in progress for this case.');
    // The panel loads the latest run again, to show the one in progress.
    await reply(RUNS_A, []);
  });

  // ---------- The trace ----------

  it('shows one row per step with a short result', async () => {
    vi.useFakeTimers();
    open();
    await reply(RUNS_A, [RUNNING]);
    await reply(RUN_A, RUNNING);
    const rows = traceRows();
    expect(rows.length).toBe(3);
    expect(cellsText(rows[0])).toContain(
      '1 get_ratios ok new information 6 ratios with a value 330 12',
    );
    expect(rowText(rows[1])).toContain('9 figures found');
    expect(rowText(rows[2])).toContain(
      '2 passages, 2 new: dubai-star-notes-2025.pdf, page 3; dubai-star-trading-2025.pdf, page 1',
    );
    fixture.destroy();
  });

  it('describes repeated, refused and failed steps', async () => {
    open();
    await reply(RUNS_A, [STOPPED]);
    await reply(RUN_A, STOPPED);
    const rows = traceRows();
    expect(cellsText(rows[1])).toContain('repeated no new information repeat of step 1');
    expect(rowText(rows[2])).toContain('Overview refused: claim 1 has no citation');
    expect(cellsText(rows[3])).toContain('model_error no new information model unavailable');
  });

  it('shows a step argument only as text, never as HTML', async () => {
    vi.useFakeTimers();
    open();
    await reply(RUNS_A, [RUNNING]);
    await reply(RUN_A, RUNNING);
    const row = traceRows()[2];
    expect(panel().querySelector('pre.arguments')).toBeNull();
    buttonNamed('details', row).click();
    fixture.detectChanges();
    const shown = panel().querySelector('pre.arguments')!;
    expect(shown.textContent).toContain('<b>x</b>');
    expect(shown.querySelector('b')).toBeNull();
    fixture.destroy();
  });

  // ---------- The memo ----------

  it('shows the draft memo with its sections, citation numbers and notes', async () => {
    await openWithMemo();
    const memo = panel().querySelector<HTMLElement>('.memo-document')!;
    expect(memo.querySelector('.badge')!.textContent!.trim()).toBe('Draft');
    expect(memo.textContent).toContain(
      'AI-drafted, needs review. FinSight does not approve or reject credit; a person decides.',
    );
    const titles: string[] = [];
    for (const title of memo.querySelectorAll('h3')) {
      titles.push(title.textContent!.trim());
    }
    expect(titles).toEqual(['Overview', 'Ratios against sample limits', 'From the documents']);

    const claims = memo.querySelectorAll('.claims li');
    expect(rowText(claims[0] as HTMLElement)).toBe(
      'Dubai Star Trading LLC asks for a loan of AED 250,000.00 over 36 months. [1]',
    );
    expect(rowText(claims[2] as HTMLElement)).toBe('Current ratio is 2.33 times. [3]');

    // Each section lists its own citations.
    const lists = memo.querySelectorAll('.section-citations');
    expect(partsText(lists[1] as HTMLElement, 'li')).toBe(
      '[2] Ratio: debt service coverage [3] Ratio: current ratio',
    );
    expect(rowText(lists[2] as HTMLElement)).toBe('[4] dubai-star-notes-2025.pdf, page 3');
    expect(memo.querySelector('.notes')!.textContent).toContain('1 document is still being read.');
    expect(memo.querySelector('.memo-problems')).toBeNull();
  });

  it('lists the problems of a draft', async () => {
    await openWithMemo({
      ...MEMO,
      problems: [
        'Ratios against sample limits: claim 1 uses ratio current_ratio, which has no value',
      ],
      can_approve: false,
    });
    expect(panel().querySelector('.memo-problems')!.textContent).toContain(
      'claim 1 uses ratio current_ratio, which has no value',
    );
    typeInto(reviewerBox(), 'Layla');
    expect(buttonNamed('Approve memo').disabled).toBe(true);
  });

  // ---------- Edit, approve, reject ----------

  it('sends the exact edit body and shows the new version', async () => {
    await openWithMemo();
    typeInto(reviewerBox(), '  Layla  ');
    buttonNamed('Edit').click();
    fixture.detectChanges();
    expect(panel().querySelector('.placeholder-help')!.textContent).toContain(
      '{ratio:debt_service_coverage}',
    );
    const boxes = claimBoxes();
    expect(boxes.length).toBe(4);
    typeInto(boxes[1], 'Debt service coverage is {ratio:debt_service_coverage} in the year.');
    // Remove the second ratios claim.
    const removeButtons = panel().querySelectorAll<HTMLButtonElement>('.edit-claim button.remove');
    removeButtons[2].click();
    fixture.detectChanges();
    buttonNamed('Save').click();
    fixture.detectChanges();

    const put = http.expectOne({ method: 'PUT', url: MEMO_A });
    expect(put.request.body).toEqual({
      reviewer: 'Layla',
      comment: null,
      version: 1,
      sections: [
        {
          section: 'overview',
          claims: [
            {
              template: MEMO.sections[0].claims[0].template,
              citations: [{ case: 'loan_request' }],
            },
          ],
        },
        {
          section: 'ratios',
          claims: [
            {
              template: 'Debt service coverage is {ratio:debt_service_coverage} in the year.',
              citations: [{ ratio: 'debt_service_coverage' }],
            },
          ],
        },
        {
          section: 'document_findings',
          claims: [
            {
              template: 'The company met this covenant at the year end.',
              citations: [{ document_id: 'doc-1', page: 3 }],
            },
          ],
        },
      ],
    });
    put.flush({ ...MEMO, version: 2 });
    await render();
    expect(claimBoxes().length).toBe(0);
    expect(panel().querySelector('.memo-document')!.textContent).toContain('Version 2');
  });

  it('lists the problems of a refused edit and keeps the editor open', async () => {
    await openWithMemo();
    typeInto(reviewerBox(), 'Layla');
    buttonNamed('Edit').click();
    fixture.detectChanges();
    typeInto(claimBoxes()[1], 'Debt service coverage is 1.9 times.');
    buttonNamed('Save').click();
    fixture.detectChanges();
    await refuse(MEMO_A, 'PUT', 422, CHECK_PROBLEMS);
    expect(alertText()).toContain('The memo did not pass the checks.');
    expect(alertItems()).toEqual(CHECK_PROBLEMS.detail.problems);
    expect(claimBoxes().length).toBe(4);

    // The next try clears the old problems at its start.
    buttonNamed('Save').click();
    fixture.detectChanges();
    expect(alertText()).toBe('');
    await reply(MEMO_A, { ...MEMO, version: 2 }, 'PUT');
  });

  it('approves with the reviewer and shows who approved', async () => {
    await openWithMemo();
    expect(panel().textContent).toContain(
      'Approving makes this text final. It is not a credit decision.',
    );
    // No reviewer yet: the actions wait.
    expect(buttonNamed('Approve memo').disabled).toBe(true);
    typeInto(reviewerBox(), 'Layla');
    buttonNamed('Approve memo').click();
    fixture.detectChanges();
    const post = http.expectOne({ method: 'POST', url: `${MEMO_A}/approve` });
    // The hash of the text the reviewer read goes with the approval (PR 9 review, R4).
    expect(post.request.body).toEqual({
      reviewer: 'Layla',
      comment: null,
      version: 1,
      rendered_hash: 'a'.repeat(64),
    });
    post.flush({
      ...MEMO,
      status: 'approved',
      decided_by: 'Layla',
      decided_at: '2026-12-22T14:05:00',
      can_approve: false,
    });
    await render();
    const memo = panel().querySelector<HTMLElement>('.memo-document')!;
    expect(memo.querySelector('.badge')!.textContent!.trim()).toBe('Approved');
    expect(memo.querySelector('.decision')!.textContent!.trim()).toBe(
      'Approved by Layla, 22 Dec 2026 14:05',
    );
    expect(hasButton('Edit')).toBe(false);
    expect(hasButton('Reject')).toBe(false);
    expect(hasButton('Approve memo')).toBe(false);
  });

  it('lists the problems of a refused approval', async () => {
    await openWithMemo();
    typeInto(reviewerBox(), 'Layla');
    buttonNamed('Approve memo').click();
    fixture.detectChanges();
    await refuse(`${MEMO_A}/approve`, 'POST', 409, CHECK_PROBLEMS);
    expect(alertItems()).toEqual(CHECK_PROBLEMS.detail.problems);
  });

  it('shows a plain 409 message, such as a stale version', async () => {
    await openWithMemo();
    typeInto(reviewerBox(), 'Layla');
    buttonNamed('Approve memo').click();
    fixture.detectChanges();
    await refuse(`${MEMO_A}/approve`, 'POST', 409, {
      detail: 'The memo was changed by someone else. Reload it.',
    });
    expect(alertText()).toBe('The memo was changed by someone else. Reload it.');
    expect(alertItems()).toEqual([]);
  });

  // Changed after the PR 9 review (2026-12-22, R4): the text changed since it was read.
  it('reloads the memo and explains when its values changed before the approval', async () => {
    await openWithMemo();
    typeInto(reviewerBox(), 'Layla');
    buttonNamed('Approve memo').click();
    fixture.detectChanges();
    const message =
      "The memo's values changed since you opened it. Read it again before approving.";
    await refuse(`${MEMO_A}/approve`, 'POST', 409, { detail: message });

    // The memo is read again, and the message stays while the new text is shown.
    const changedText = 'Dubai Star Trading LLC asks for a loan of AED 300,000.00 over 36 months.';
    const changed: Memo = structuredClone(MEMO);
    changed.sections[0].claims[0].text = changedText;
    changed.rendered_hash = 'b'.repeat(64);
    await reply(MEMO_A, changed);
    expect(alertText()).toBe(message);
    expect(panel().textContent).toContain(changedText);

    // The next approval sends the new hash.
    buttonNamed('Approve memo').click();
    fixture.detectChanges();
    const post = http.expectOne({ method: 'POST', url: `${MEMO_A}/approve` });
    expect(post.request.body.rendered_hash).toBe('b'.repeat(64));
    expect(alertText()).toBe('');
    post.flush({ ...changed, status: 'approved', can_approve: false });
    await render();
  });

  it('blocks a reject without a comment, then rejects with one', async () => {
    await openWithMemo();
    typeInto(reviewerBox(), 'Layla');
    expect(buttonNamed('Reject').disabled).toBe(true);
    typeInto(commentBox(), '   ');
    expect(buttonNamed('Reject').disabled).toBe(true);
    buttonNamed('Reject').click();
    http.expectNone(`${MEMO_A}/reject`);

    typeInto(commentBox(), 'The overview misses the security.');
    buttonNamed('Reject').click();
    fixture.detectChanges();
    const post = http.expectOne({ method: 'POST', url: `${MEMO_A}/reject` });
    expect(post.request.body).toEqual({
      reviewer: 'Layla',
      comment: 'The overview misses the security.',
      version: 1,
    });
    post.flush({
      ...MEMO,
      status: 'rejected',
      decided_by: 'Layla',
      decision_comment: 'The overview misses the security.',
      decided_at: '2026-12-22T14:05:00',
      can_approve: false,
    });
    await render();
    const memo = panel().querySelector<HTMLElement>('.memo-document')!;
    expect(memo.querySelector('.badge')!.textContent!.trim()).toBe('Rejected');
    expect(memo.querySelector('.decision')!.textContent!.trim()).toBe(
      'Rejected by Layla: The overview misses the security.',
    );
    expect(hasButton('Edit')).toBe(false);
  });

  it('limits the reviewer name to 100 characters', async () => {
    await openWithMemo();
    expect(reviewerBox().getAttribute('maxlength')).toBe('100');
    expect(commentBox().getAttribute('maxlength')).toBe('1000');
  });
});
