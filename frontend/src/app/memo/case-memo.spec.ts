// Tests for the "Credit memo" panel (spec 07, R23; spec 08a, R22). The API's answers are
// made up and sent with HttpTestingController, so the real CasesApi builds every request.

import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { CaseMemo } from './case-memo';
import { AgentRun, AgentRunDetail, AgentStep, AgentTask, CreditCase, Memo } from '../api/cases-api';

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
const REVIEW_RUNS_A = '/api/cases/case-a/review-runs';

const RUN: AgentRun = {
  id: 'run-1',
  case_id: 'case-a',
  kind: 'single',
  stopped_agent: null,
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
  resumes: 0,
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
    agent: 'memo_agent',
    agent_label: 'Memo agent',
    execution: 1,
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

const RUNNING: AgentRunDetail = { ...RUN, steps: STEPS, agents: [] };
const QUEUED: AgentRunDetail = {
  ...RUN,
  status: 'queued',
  steps_used: 0,
  step_budget: 6,
  steps: [],
  agents: [],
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
  agents: [],
};
const STOPPED: AgentRunDetail = {
  ...RUN,
  status: 'stopped',
  stop_reason: 'repeated_tool_call',
  stop_message: 'The agent repeated the same tool call.',
  finished_at: '2026-12-22T10:00:09Z',
  agents: [],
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

// ---------- A multi-agent review (spec 08a) ----------

const REVIEW_RUN: AgentRun = {
  ...RUN,
  id: 'run-2',
  kind: 'review',
  prompt_version: null,
  steps_used: 4,
  step_budget: 32,
  most_steps: 32,
  token_budget: 69000,
};
const REVIEW_A = '/api/cases/case-a/agent-runs/run-2';

function task(agent: string, label: string, fields: Partial<AgentTask>): AgentTask {
  return {
    agent,
    label,
    execution: 1,
    status: 'running',
    stop_reason: null,
    stop_message: null,
    steps_used: 1,
    step_budget: 3,
    tokens_in: 400,
    tokens_out: 50,
    model: 'mock',
    prompt_version: `${agent} v1`,
    // The run started at 10:00:01, so this is 0.2 seconds after it.
    started_at: '2026-12-22T10:00:01.200Z',
    finished_at: null,
    ...fields,
  };
}

const DONE_FIELDS: Partial<AgentTask> = {
  status: 'completed',
  stop_reason: 'completed',
  stop_message: 'Done.',
  steps_used: 3,
  finished_at: '2026-12-22T10:00:02.400Z',
};

// The balance sheet analyst is done, the other two analysts still work.
const REVIEW_RUNNING: AgentRunDetail = {
  ...REVIEW_RUN,
  agents: [
    task('balance_sheet_analyst', 'Balance sheet analyst', DONE_FIELDS),
    task('profit_and_loss_analyst', 'Profit and loss analyst', {}),
    task('cash_flow_analyst', 'Cash flow analyst', { started_at: '2026-12-22T10:00:01.300Z' }),
  ],
  steps: [
    step(1, {
      agent: 'balance_sheet_analyst',
      agent_label: 'Balance sheet analyst',
      summary: { ratios_with_value: 3 },
    }),
    step(1, {
      agent: 'profit_and_loss_analyst',
      agent_label: 'Profit and loss analyst',
      arguments: { note: 'profit and loss' },
      summary: { ratios_with_value: 1 },
    }),
    step(1, {
      agent: 'cash_flow_analyst',
      agent_label: 'Cash flow analyst',
      arguments: { note: 'cash flow' },
      summary: { ratios_with_value: 2 },
    }),
  ],
};

// The critic sent the first draft back; the writer works on its second draft.
const REVIEW_ROUND_TWO: AgentRunDetail = {
  ...REVIEW_RUN,
  agents: [
    task('writer', 'Writer', DONE_FIELDS),
    task('writer', 'Writer', { execution: 2, started_at: '2026-12-22T10:00:03.100Z' }),
    task('critic', 'Critic', {
      status: 'stopped',
      stop_reason: 'sent_back',
      stop_message: 'The critic found problems and sent the draft back to the writer.',
      tokens_in: 0,
      tokens_out: 0,
      model: null,
      prompt_version: null,
      started_at: '2026-12-22T10:00:02.500Z',
      finished_at: '2026-12-22T10:00:02.600Z',
    }),
  ],
  steps: [
    step(1, {
      agent: 'writer',
      agent_label: 'Writer',
      tool: 'write_memo',
      summary: { round: 2, sections: ['overview'], claims: 1 },
      execution: 2,
    }),
  ],
};

const REVIEW_STOPPED: AgentRunDetail = {
  ...REVIEW_RUN,
  status: 'stopped',
  stop_reason: 'agent_stopped',
  stop_message: 'An agent of the review stopped before it finished.',
  stopped_agent: 'balance_sheet_analyst',
  finished_at: '2026-12-22T10:00:05Z',
  agents: [
    task('balance_sheet_analyst', 'Balance sheet analyst', {
      status: 'stopped',
      stop_reason: 'model_output_unusable',
      stop_message: 'The language model did not give a usable answer.',
      finished_at: '2026-12-22T10:00:04Z',
    }),
    task('profit_and_loss_analyst', 'Profit and loss analyst', DONE_FIELDS),
    task('cash_flow_analyst', 'Cash flow analyst', {
      status: 'skipped',
      stop_reason: 'skipped',
      stop_message: "Not needed: none of this statement's ratios has a value.",
      steps_used: 0,
      tokens_in: 0,
      tokens_out: 0,
      model: null,
      prompt_version: null,
      finished_at: '2026-12-22T10:00:01.200Z',
    }),
  ],
  steps: [
    step(1, {
      agent: 'balance_sheet_analyst',
      agent_label: 'Balance sheet analyst',
      tool: null,
      arguments: null,
      outcome: 'model_error',
      progress: false,
      summary: { error: 'model_output_unusable' },
    }),
    // An agent this web app does not know: its label is shown as the API sends it.
    step(1, { agent: 'mystery_agent', agent_label: 'X', summary: { figures_found: 2 } }),
  ],
};

const REVIEW_COMPLETED: AgentRunDetail = {
  ...REVIEW_RUN,
  status: 'completed',
  stop_reason: 'completed',
  stop_message: 'The memo is drafted.',
  steps_used: 14,
  tokens_in: 5000,
  tokens_out: 678,
  finished_at: '2026-12-22T10:00:06Z',
  memo_id: 'memo-1',
  agents: [task('balance_sheet_analyst', 'Balance sheet analyst', DONE_FIELDS)],
  steps: [],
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

  // The rows of the Agents table.
  function agentRows(): HTMLTableRowElement[] {
    return Array.from(panel().querySelectorAll<HTMLTableRowElement>('.agents tbody tr'));
  }

  // The text of each cell of a row, one entry per cell (empty cells included).
  function cellTexts(row: HTMLElement): string[] {
    const texts: string[] = [];
    for (const cell of row.querySelectorAll('td')) {
      texts.push(rowText(cell as HTMLElement));
    }
    return texts;
  }

  // The text of the "Agent" cell of every step row.
  function stepAgents(): string[] {
    const agents: string[] = [];
    for (const row of traceRows()) {
      agents.push(rowText(row.querySelector<HTMLElement>('td.agent')!));
    }
    return agents;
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

  // ---------- The multi-agent review (spec 08a, R22) ----------

  it('shows both buttons and disables both while a run of either kind works', async () => {
    vi.useFakeTimers();
    open();
    await reply(RUNS_A, []);
    expect(buttonNamed('Draft a credit memo').disabled).toBe(false);
    expect(buttonNamed('Run a multi-agent review').disabled).toBe(false);
    fixture.destroy();

    open();
    await reply(RUNS_A, [RUNNING]);
    await reply(RUN_A, RUNNING);
    expect(buttonNamed('Draft a credit memo').disabled).toBe(true);
    expect(buttonNamed('Run a multi-agent review').disabled).toBe(true);
    fixture.destroy();

    open();
    await reply(RUNS_A, [REVIEW_RUNNING]);
    await reply(REVIEW_A, REVIEW_RUNNING);
    expect(buttonNamed('Draft a credit memo').disabled).toBe(true);
    expect(buttonNamed('Run a multi-agent review').disabled).toBe(true);
    fixture.destroy();
  });

  it('starts a review with no body, shows it as queued and polls it', async () => {
    vi.useFakeTimers();
    open();
    await reply(RUNS_A, []);
    buttonNamed('Run a multi-agent review').click();
    fixture.detectChanges();
    const post = http.expectOne({ method: 'POST', url: REVIEW_RUNS_A });
    expect(post.request.body).toBeNull();
    // Both buttons wait while the request is on its way.
    expect(buttonNamed('Run a multi-agent review').disabled).toBe(true);
    expect(buttonNamed('Draft a credit memo').disabled).toBe(true);
    http.expectNone({ method: 'POST', url: RUNS_A });
    post.flush({ ...REVIEW_RUN, status: 'queued', steps_used: 0 });
    await render();
    expect(runLine()).toBe('Queued');
    expect(panel().querySelector('.agents')).toBeNull();

    await wait(2000);
    await reply(REVIEW_A, REVIEW_RUNNING);
    expect(runLine()).toBe('Running: Profit and loss analyst, Cash flow analyst');
    fixture.destroy();
  });

  it('names only the agents whose latest execution is running', async () => {
    vi.useFakeTimers();
    open();
    await reply(RUNS_A, [REVIEW_ROUND_TWO]);
    await reply(REVIEW_A, REVIEW_ROUND_TWO);
    expect(runLine()).toBe('Running: Writer');
    fixture.destroy();
  });

  it('shows the 409 message of a review start', async () => {
    open();
    await reply(RUNS_A, []);
    buttonNamed('Run a multi-agent review').click();
    fixture.detectChanges();
    await refuse(REVIEW_RUNS_A, 'POST', 409, {
      detail: 'An agent run is already in progress for this case.',
    });
    expect(alertText()).toBe('An agent run is already in progress for this case.');
    await reply(RUNS_A, []);
  });

  it('shows a finished review and stops polling, then loads its memo', async () => {
    vi.useFakeTimers();
    open();
    await reply(RUNS_A, [REVIEW_RUNNING]);
    await reply(REVIEW_A, REVIEW_RUNNING);
    await wait(2000);
    await reply(REVIEW_A, REVIEW_COMPLETED);
    await reply(MEMO_A, MEMO);
    expect(runLine()).toBe('Finished: the memo is drafted (14 steps, 5,678 tokens)');
    expect(buttonNamed('Run a multi-agent review').disabled).toBe(false);
    await wait(10000);
    http.expectNone(REVIEW_A);
  });

  it('names the stopped agent and its reason when an agent stopped', async () => {
    open();
    await reply(RUNS_A, [REVIEW_STOPPED]);
    await reply(REVIEW_A, REVIEW_STOPPED);
    expect(runLine()).toBe(
      'Stopped: An agent of the review stopped before it finished. ' +
        'Balance sheet analyst: The language model did not give a usable answer.',
    );
    expect(panel().querySelector('.memo-document')).toBeNull();
  });

  it('shows a review stopped by the critic with its message', async () => {
    open();
    const stopped: AgentRunDetail = {
      ...REVIEW_RUN,
      status: 'stopped',
      stop_reason: 'critic_rounds',
      stop_message: 'The critic refused the memo draft three times.',
      agents: [],
      steps: [],
    };
    await reply(RUNS_A, [stopped]);
    await reply(REVIEW_A, stopped);
    expect(runLine()).toBe('Stopped: The critic refused the memo draft three times.');
  });

  it('shows one row per agent execution with its status, counts and seconds', async () => {
    vi.useFakeTimers();
    open();
    await reply(RUNS_A, [REVIEW_RUNNING]);
    await reply(REVIEW_A, REVIEW_RUNNING);
    const rows = agentRows();
    expect(rows.length).toBe(3);
    expect(cellsText(rows[0])).toBe('Balance sheet analyst Done 3 450 0.2 1.4 Done.');
    // A running agent has no end time and no message yet.
    expect(cellTexts(rows[1])).toEqual([
      'Profit and loss analyst',
      'Running',
      '1',
      '450',
      '0.2',
      '',
      '',
    ]);
    expect(cellTexts(rows[2])).toEqual(['Cash flow analyst', 'Running', '1', '450', '0.3', '', '']);
    fixture.destroy();
  });

  it('marks a second execution as attempt 2 and shows the critic message', async () => {
    vi.useFakeTimers();
    open();
    await reply(RUNS_A, [REVIEW_ROUND_TWO]);
    await reply(REVIEW_A, REVIEW_ROUND_TWO);
    const rows = agentRows();
    expect(cellsText(rows[0])).toBe('Writer Done 3 450 0.2 1.4 Done.');
    expect(cellTexts(rows[1])).toEqual(['Writer attempt 2', 'Running', '1', '450', '2.1', '', '']);
    expect(cellsText(rows[2])).toBe(
      'Critic Stopped 1 0 1.5 1.6 The critic found problems and sent the draft back to the writer.',
    );
    expect(stepAgents()).toEqual(['Writer · attempt 2']);
    // The first execution has no label.
    expect(cellTexts(rows[0])[0]).toBe('Writer');
    fixture.destroy();
  });

  // ---------- A resumed review (spec 08b, R19) ----------

  // Opens the panel on one run and gives back its run line.
  async function runLineOf(run: AgentRunDetail): Promise<string> {
    vi.useFakeTimers();
    open();
    await reply(RUNS_A, [run]);
    await reply(`${RUNS_A}/${run.id}`, run);
    // A finished run also loads its memo.
    if (run.memo_id !== null) {
      await reply(MEMO_A, MEMO);
    }
    const line = runLine();
    fixture.destroy();
    return line;
  }

  const REVIEW_QUEUED: AgentRunDetail = {
    ...REVIEW_RUN,
    status: 'queued',
    steps_used: 0,
    agents: [],
    steps: [],
  };

  it('adds nothing to the run line of a review that was never resumed', async () => {
    expect(await runLineOf({ ...REVIEW_QUEUED, resumes: 0 })).toBe('Queued');
    expect(await runLineOf({ ...REVIEW_RUNNING, resumes: 0 })).toBe(
      'Running: Profit and loss analyst, Cash flow analyst',
    );
    expect(await runLineOf({ ...REVIEW_COMPLETED, resumes: 0 })).toBe(
      'Finished: the memo is drafted (14 steps, 5,678 tokens)',
    );
  });

  it('adds "(resumed once)" to every run line of a review resumed once', async () => {
    expect(await runLineOf({ ...REVIEW_QUEUED, resumes: 1 })).toBe('Queued (resumed once)');
    expect(await runLineOf({ ...REVIEW_RUNNING, resumes: 1 })).toBe(
      'Running: Profit and loss analyst, Cash flow analyst (resumed once)',
    );
    expect(await runLineOf({ ...REVIEW_COMPLETED, resumes: 1 })).toBe(
      'Finished: the memo is drafted (14 steps, 5,678 tokens) (resumed once)',
    );
    expect(await runLineOf({ ...REVIEW_STOPPED, resumes: 1 })).toBe(
      'Stopped: An agent of the review stopped before it finished. ' +
        'Balance sheet analyst: The language model did not give a usable answer. (resumed once)',
    );
  });

  it('adds "(resumed twice)" to every run line of a review resumed twice', async () => {
    const interrupted: AgentRunDetail = {
      ...REVIEW_RUN,
      status: 'stopped',
      stop_reason: 'interrupted',
      stop_message: 'The run was interrupted (the worker stopped). Start a new run.',
      resumes: 2,
      agents: [],
      steps: [],
    };
    expect(await runLineOf({ ...REVIEW_QUEUED, resumes: 2 })).toBe('Queued (resumed twice)');
    expect(await runLineOf({ ...REVIEW_RUNNING, resumes: 2 })).toBe(
      'Running: Profit and loss analyst, Cash flow analyst (resumed twice)',
    );
    expect(await runLineOf({ ...REVIEW_COMPLETED, resumes: 2 })).toBe(
      'Finished: the memo is drafted (14 steps, 5,678 tokens) (resumed twice)',
    );
    expect(await runLineOf(interrupted)).toBe(
      'Stopped: The run was interrupted (the worker stopped). Start a new run. (resumed twice)',
    );
  });

  it('leaves the run line of a single run unchanged', async () => {
    expect(await runLineOf({ ...RUNNING, resumes: 0 })).toBe('Running: step 3 of at most 9');
    expect(await runLineOf({ ...STOPPED, resumes: 0 })).toBe(
      'Stopped: The agent repeated the same tool call.',
    );
  });

  it('shows skipped and stopped agents', async () => {
    open();
    await reply(RUNS_A, [REVIEW_STOPPED]);
    await reply(REVIEW_A, REVIEW_STOPPED);
    const rows = agentRows();
    expect(cellsText(rows[0])).toBe(
      'Balance sheet analyst Stopped 1 450 0.2 3.0 The language model did not give a usable answer.',
    );
    expect(cellsText(rows[2])).toBe(
      "Cash flow analyst Skipped 0 0 0.2 0.2 Not needed: none of this statement's ratios has a value.",
    );
  });

  it('shows no Agents table for a single run', async () => {
    open();
    await reply(RUNS_A, [STOPPED]);
    await reply(RUN_A, STOPPED);
    expect(panel().querySelector('.agents')).toBeNull();
  });

  it('shows the label of each step exactly as the API sends it', async () => {
    open();
    await reply(RUNS_A, [REVIEW_STOPPED]);
    await reply(REVIEW_A, REVIEW_STOPPED);
    expect(stepAgents()).toEqual(['Balance sheet analyst', 'X']);
  });

  it('shows the Memo agent label of a single run', async () => {
    open();
    await reply(RUNS_A, [STOPPED]);
    await reply(RUN_A, STOPPED);
    expect(stepAgents()).toEqual(['Memo agent', 'Memo agent', 'Memo agent', 'Memo agent']);
  });

  it('opens the details of one step only, when two agents have the same step number', async () => {
    vi.useFakeTimers();
    open();
    await reply(RUNS_A, [REVIEW_RUNNING]);
    await reply(REVIEW_A, REVIEW_RUNNING);
    buttonNamed('details', traceRows()[2]).click();
    fixture.detectChanges();
    const shown = panel().querySelectorAll('pre.arguments');
    expect(shown.length).toBe(1);
    expect(shown[0].textContent).toContain('cash flow');
    fixture.destroy();
  });

  it('shows an agent label only as text, never as HTML', async () => {
    open();
    const detail: AgentRunDetail = structuredClone(REVIEW_STOPPED);
    detail.steps[1].agent_label = '<b>X</b>';
    detail.agents[0].label = '<i>Y</i>';
    await reply(RUNS_A, [detail]);
    await reply(REVIEW_A, detail);
    expect(stepAgents()[1]).toBe('<b>X</b>');
    expect(panel().querySelector('.trace b')).toBeNull();
    expect(panel().querySelector('.agents i')).toBeNull();
    expect(runLine()).toContain('<i>Y</i>: The language model');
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

  // The API writes this citation itself and would refuse it (spec 17).
  it('does not send back the citation of a figure entered by hand', async () => {
    const entered = {
      ...MEMO.citations[0],
      number: 5,
      kind: 'figure' as const,
      label: 'Entered by the analyst: revenue',
    };
    const findings = MEMO.sections[2];
    const claim = { ...findings.claims[0], citations: [4, 5] };
    await openWithMemo({
      ...MEMO,
      sections: [MEMO.sections[0], MEMO.sections[1], { ...findings, claims: [claim] }],
      citations: [...MEMO.citations, entered],
    });
    expect(panel().textContent).toContain('Entered by the analyst: revenue');
    typeInto(reviewerBox(), 'Layla');
    buttonNamed('Edit').click();
    fixture.detectChanges();
    buttonNamed('Save').click();
    fixture.detectChanges();
    const put = http.expectOne({ method: 'PUT', url: MEMO_A });
    expect(put.request.body.sections[2].claims[0].citations).toEqual([
      { document_id: 'doc-1', page: 3 },
    ]);
  });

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
