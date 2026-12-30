// The "Credit memo" panel of one case (spec 07, R23): a button that starts the agent,
// the run's status and its steps, and the drafted memo that a person edits, approves
// or rejects. Spec 08a (R22) adds a second button for a multi-agent review and a table
// of its agents.
//
// Step arguments are the model's own words and may copy document text, so everything
// is shown as plain text ({{ }}), never as HTML. Agent names on screen come from the API
// (AgentTask.label, AgentStep.agent_label); this file keeps no list of them.

import { DatePipe } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import {
  Component,
  computed,
  DestroyRef,
  effect,
  inject,
  input,
  signal,
  untracked,
} from '@angular/core';
import { Observable, Subscription } from 'rxjs';
import {
  AgentRunDetail,
  AgentRun,
  AgentStep,
  AgentTask,
  AgentTaskStatus,
  CasesApi,
  CreditCase,
  Memo,
  MemoCitation,
  MemoCitationIn,
  MemoSection,
  MemoSectionIn,
  MemoSectionName,
} from '../api/cases-api';
import { AgentTimeline } from './agent-timeline';

// The API has the same limits and checks them again.
export const MOST_REVIEWER_CHARACTERS = 100;
export const MOST_COMMENT_CHARACTERS = 1000;
// How often a running run is asked for again.
export const POLL_EVERY_MS = 2000;
export const GENERAL_ERROR = 'Something went wrong. Please try again.';
// The API's 409 when the memo's text changed after it was read (approve only).
export const VALUES_CHANGED =
  "The memo's values changed since you opened it. Read it again before approving.";

// The placeholders a person may use in a claim, shown as help while editing.
export const PLACEHOLDER_HELP =
  'Numbers come only from placeholders: {ratio:debt_service_coverage}, {limit:current_ratio}, ' +
  '{result:overdue_share}, {figure:revenue}, {case:company_name}, {case:requested_amount}, ' +
  '{case:loan_months}. Do not type digits.';

// What a step's section names mean on screen.
const SECTION_TITLES: Record<string, string> = {
  overview: 'Overview',
  ratios: 'Ratios against sample limits',
  document_findings: 'From the documents',
};

// What an agent's status means on screen.
const TASK_STATUS_TEXT: Record<AgentTaskStatus, string> = {
  running: 'Running',
  completed: 'Done',
  stopped: 'Stopped',
  skipped: 'Skipped',
};

// One claim while a person edits it.
interface EditClaim {
  template: string;
  citations: MemoCitationIn[];
}

// One section while a person edits it.
interface EditSection {
  section: MemoSectionName;
  title: string;
  claims: EditClaim[];
}

// An error to show: one sentence and, for the memo checks, the list of problems.
interface PanelError {
  message: string;
  problems: string[];
}

// The latest run is still working.
function isActive(run: AgentRunDetail | null): boolean {
  if (run === null) {
    return false;
  }
  return run.status === 'queued' || run.status === 'running';
}

// Reads a value of the summary as a number, or null.
function numberIn(summary: Record<string, unknown>, key: string): number | null {
  const value = summary[key];
  if (typeof value === 'number') {
    return value;
  }
  return null;
}

// Reads a value of the summary as text, or null.
function textIn(summary: Record<string, unknown>, key: string): string | null {
  const value = summary[key];
  if (typeof value === 'string') {
    return value;
  }
  return null;
}

// "overview" -> "Overview". An unknown name is shown as it is.
function sectionTitle(name: string | null): string {
  if (name === null) {
    return '';
  }
  const title = SECTION_TITLES[name];
  if (title === undefined) {
    return name;
  }
  return title;
}

// The short result of a search: "4 passages, 2 new: notes.pdf, page 3; ...".
function searchText(summary: Record<string, unknown>): string {
  const results = summary['results'];
  if (!Array.isArray(results)) {
    return '';
  }
  const pages: string[] = [];
  for (const result of results) {
    pages.push(`${result.filename}, page ${result.page}`);
  }
  let text = `${results.length} passages`;
  const newChunks = numberIn(summary, 'new_chunks');
  if (newChunks !== null) {
    text = `${text}, ${newChunks} new`;
  }
  if (pages.length > 0) {
    text = `${text}: ${pages.join('; ')}`;
  }
  return text;
}

// The short result of a draft: "Overview accepted" or "Overview refused: <problems>".
function draftText(summary: Record<string, unknown>): string {
  const title = sectionTitle(textIn(summary, 'section'));
  if (summary['accepted'] === true) {
    return `${title} accepted`;
  }
  const problems = summary['problems'];
  if (Array.isArray(problems) && problems.length > 0) {
    return `${title} refused: ${problems.join('; ')}`;
  }
  return `${title} refused`;
}

// The short result of an error summary.
function errorText(summary: Record<string, unknown>, error: string): string {
  if (error === 'repeated_call') {
    return `repeat of step ${numberIn(summary, 'first_step')}`;
  }
  return error.replaceAll('_', ' ');
}

// A short result of one step, built only from its summary (which never holds page text).
export function stepResult(step: AgentStep): string {
  const summary = step.summary;
  const error = textIn(summary, 'error');
  if (error !== null) {
    return errorText(summary, error);
  }
  const stopReason = textIn(summary, 'stop_reason');
  if (stopReason !== null) {
    return `stopped: ${stopReason.replaceAll('_', ' ')}`;
  }
  const ratios = numberIn(summary, 'ratios_with_value');
  if (ratios !== null) {
    return `${ratios} ratios with a value`;
  }
  const figures = numberIn(summary, 'figures_found');
  if (figures !== null) {
    return `${figures} figures found`;
  }
  if ('results' in summary) {
    return searchText(summary);
  }
  if ('accepted' in summary) {
    return draftText(summary);
  }
  const filename = textIn(summary, 'filename');
  if (filename !== null) {
    return `${filename}, page ${numberIn(summary, 'page')}`;
  }
  const accepted = summary['sections_accepted'];
  if (Array.isArray(accepted)) {
    return `finished with ${accepted.length} of 3 sections accepted`;
  }
  return '';
}

// The latest execution of each agent, in the order the API lists the agents.
export function latestTasks(tasks: AgentTask[]): AgentTask[] {
  const latest: AgentTask[] = [];
  for (const task of tasks) {
    let found = false;
    for (let index = 0; index < latest.length; index++) {
      if (latest[index].agent === task.agent) {
        found = true;
        if (task.execution > latest[index].execution) {
          latest[index] = task;
        }
      }
    }
    if (!found) {
      latest.push(task);
    }
  }
  return latest;
}

// "Running: Balance sheet analyst, Cash flow analyst": the agents working right now.
function reviewRunningLine(run: AgentRunDetail): string {
  const labels: string[] = [];
  for (const task of latestTasks(run.agents)) {
    if (task.status === 'running') {
      labels.push(task.label);
    }
  }
  if (labels.length === 0) {
    return 'Running';
  }
  return `Running: ${labels.join(', ')}`;
}

// For a review that stopped because one agent stopped: "<label>: <its stop message>".
function stoppedAgentText(run: AgentRunDetail): string | null {
  if (run.stop_reason !== 'agent_stopped' || run.stopped_agent === null) {
    return null;
  }
  for (const task of latestTasks(run.agents)) {
    if (task.agent === run.stopped_agent) {
      return `${task.label}: ${task.stop_message ?? task.stop_reason}`;
    }
  }
  return null;
}

// The line that says where the run is.
export function runLine(run: AgentRunDetail | null): string {
  if (run === null) {
    return '';
  }
  return statusLine(run) + resumedText(run.resumes);
}

// " (resumed once)" or " (resumed twice)" after a review that was resumed; empty otherwise.
export function resumedText(resumes: number): string {
  if (resumes === 1) {
    return ' (resumed once)';
  }
  if (resumes === 2) {
    return ' (resumed twice)';
  }
  return '';
}

// The run's status in plain words, without the resumes.
function statusLine(run: AgentRunDetail): string {
  if (run.status === 'queued') {
    return 'Queued';
  }
  if (run.status === 'running') {
    if (run.kind === 'review') {
      return reviewRunningLine(run);
    }
    return `Running: step ${run.steps_used} of at most ${run.step_budget}`;
  }
  if (run.status === 'completed') {
    const tokens = (run.tokens_in + run.tokens_out).toLocaleString('en-US');
    return `Finished: the memo is drafted (${run.steps_used} steps, ${tokens} tokens)`;
  }
  let message = run.stop_message;
  if (message === null) {
    message = run.stop_reason;
  }
  const agentText = stoppedAgentText(run);
  if (agentText !== null) {
    return `Stopped: ${message} ${agentText}`;
  }
  return `Stopped: ${message}`;
}

// Seconds from the run's start to a time, with one decimal ("1.4"); empty when unknown.
export function secondsAfter(runStartedAt: string | null, time: string | null): string {
  if (runStartedAt === null || time === null) {
    return '';
  }
  const milliseconds = Date.parse(time) - Date.parse(runStartedAt);
  return (milliseconds / 1000).toFixed(1);
}

// "attempt 2" for a later execution of an agent; empty for the first.
// (The name stays roundText: a parallel UI redesign owns the names, spec 08b.)
export function roundText(execution: number): string {
  if (execution > 1) {
    return `attempt ${execution}`;
  }
  return '';
}

// The text of a step's "Agent" cell: the label from the API, plus the attempt.
export function stepAgentText(step: AgentStep): string {
  const round = roundText(step.execution);
  if (round === '') {
    return step.agent_label;
  }
  return `${step.agent_label} · ${round}`;
}

// One key per step. Steps of different agents can have the same number.
function stepKey(step: AgentStep): string {
  return `${step.agent}/${step.execution}/${step.step_number}`;
}

// The citation a client sends back for a memo citation (Shared contract).
function citationIn(citation: MemoCitation): MemoCitationIn {
  if (citation.kind === 'document') {
    return { document_id: citation.document_id ?? '', page: citation.page ?? 0 };
  }
  if (citation.kind === 'ratio') {
    return { ratio: citation.ratio ?? '' };
  }
  return { case: 'loan_request' };
}

// Turns an API error into what the panel shows. A memo check gives a message and a list
// of problems; most others give one sentence in "detail".
export function panelError(error: unknown): PanelError {
  if (!(error instanceof HttpErrorResponse)) {
    return { message: GENERAL_ERROR, problems: [] };
  }
  const body = error.error;
  if (body === null || typeof body !== 'object' || !('detail' in body)) {
    return { message: GENERAL_ERROR, problems: [] };
  }
  const detail = body.detail;
  if (typeof detail === 'string') {
    return { message: detail, problems: [] };
  }
  // FastAPI's list of problems for a wrong request body.
  if (Array.isArray(detail)) {
    const problems: string[] = [];
    for (const problem of detail) {
      if (problem && typeof problem.msg === 'string') {
        problems.push(problem.msg);
      }
    }
    return { message: 'The API refused the request.', problems };
  }
  // The memo checks: {"message": ..., "problems": [...]}.
  if (detail !== null && typeof detail === 'object') {
    const checks = detail as { message?: unknown; problems?: unknown };
    let message = GENERAL_ERROR;
    if (typeof checks.message === 'string') {
      message = checks.message;
    }
    const problems: string[] = [];
    if (Array.isArray(checks.problems)) {
      for (const problem of checks.problems) {
        problems.push(String(problem));
      }
    }
    return { message, problems };
  }
  return { message: GENERAL_ERROR, problems: [] };
}

@Component({
  selector: 'app-case-memo',
  imports: [AgentTimeline, DatePipe],
  styleUrl: './case-memo.css',
  templateUrl: './case-memo.html',
})
export class CaseMemo {
  private readonly api = inject(CasesApi);

  // The open case, from the parent.
  readonly case = input.required<CreditCase>();

  protected readonly maxReviewer = MOST_REVIEWER_CHARACTERS;
  protected readonly maxComment = MOST_COMMENT_CHARACTERS;
  protected readonly placeholderHelp = PLACEHOLDER_HELP;

  // The latest run of the case with its steps, or null when there is none.
  protected readonly run = signal<AgentRunDetail | null>(null);
  // The memo of the latest run, when it drafted one.
  protected readonly memo = signal<Memo | null>(null);
  // True while a start request is on its way.
  protected readonly starting = signal(false);
  // True while an edit, approval or rejection is on its way.
  protected readonly saving = signal(false);
  protected readonly error = signal<PanelError | null>(null);
  // The steps whose arguments are shown, by step key (agent, execution, step number).
  protected readonly openSteps = signal<string[]>([]);
  protected readonly reviewer = signal('');
  protected readonly comment = signal('');
  // The sections being edited, or null when the memo is not being edited.
  protected readonly editing = signal<EditSection[] | null>(null);

  // The waiting timer of the next poll, or undefined when none is waiting.
  private pollTimer: ReturnType<typeof setTimeout> | undefined;
  // Every request that is on its way. A case change stops them all.
  private requests = new Subscription();
  // Counts case changes. An answer counts only while its number is still the current one,
  // so an answer of the old case can never show in the new one.
  private requestNumber = 0;

  protected readonly runText = computed(() => runLine(this.run()));
  // True while the latest run is queued or running. The main screen reads it too, to show
  // a dot on the "Credit memo" tab.
  readonly working = computed(() => isActive(this.run()));

  // Both start buttons wait while a run of either kind works or a start is on its way.
  protected readonly canStart = computed(() => {
    if (this.starting()) {
      return false;
    }
    return !isActive(this.run());
  });

  // Every action needs a reviewer's name, and nothing else may be on its way.
  protected readonly canAct = computed(() => {
    const name = this.reviewer().trim();
    if (name.length === 0 || name.length > MOST_REVIEWER_CHARACTERS) {
      return false;
    }
    return !this.saving();
  });

  protected readonly canReject = computed(() => {
    if (!this.canAct()) {
      return false;
    }
    return this.comment().trim().length > 0;
  });

  constructor() {
    // When another case opens: stop everything of the old case and load the new one.
    effect(() => {
      this.case();
      untracked(() => {
        this.clear();
        this.loadLatestRun();
      });
    });
    // No timer and no request may run after the panel is gone.
    inject(DestroyRef).onDestroy(() => this.stopEverything());
  }

  // ---------- Requests ----------

  // Sends a request and runs onAnswer or onError, but only if the case did not change
  // since the request started.
  private send<T>(
    request: Observable<T>,
    onAnswer: (value: T) => void,
    onError: (error: unknown) => void,
  ) {
    const number = this.requestNumber;
    const subscription = request.subscribe({
      next: (value) => {
        if (number === this.requestNumber) {
          onAnswer(value);
        }
      },
      error: (error: unknown) => {
        if (number === this.requestNumber) {
          onError(error);
        }
      },
    });
    this.requests.add(subscription);
  }

  // Stop the waiting poll and every request on its way, and ignore their answers.
  private stopEverything() {
    this.stopPolling();
    this.requests.unsubscribe();
    this.requests = new Subscription();
    this.requestNumber = this.requestNumber + 1;
  }

  // Empty the panel for a new case.
  private clear() {
    this.stopEverything();
    this.run.set(null);
    this.memo.set(null);
    this.starting.set(false);
    this.saving.set(false);
    this.error.set(null);
    this.openSteps.set([]);
    this.reviewer.set('');
    this.comment.set('');
    this.editing.set(null);
  }

  // ---------- The run ----------

  // Ask for the case's runs and show the newest one.
  private loadLatestRun() {
    const caseId = this.case().id;
    this.send(
      this.api.listAgentRuns(caseId),
      (runs) => {
        if (runs.length === 0) {
          this.run.set(null);
          this.memo.set(null);
          return;
        }
        this.loadRun(runs[0].id);
      },
      (error) => this.error.set(panelError(error)),
    );
  }

  // Ask for one run with its steps.
  private loadRun(runId: string) {
    const caseId = this.case().id;
    this.send(
      this.api.getAgentRun(caseId, runId),
      (detail) => this.showRun(detail),
      (error) => {
        this.error.set(panelError(error));
        // A failed poll tries again, so a short network problem does not stop the screen.
        if (isActive(this.run())) {
          this.schedulePoll();
        }
      },
    );
  }

  // Show a run. While it works, ask again in 2 seconds; when it drafted a memo, load it.
  private showRun(detail: AgentRunDetail) {
    this.run.set(detail);
    if (isActive(detail)) {
      this.schedulePoll();
      return;
    }
    if (detail.memo_id !== null) {
      this.loadMemo(detail.memo_id);
    }
  }

  private schedulePoll() {
    this.stopPolling();
    this.pollTimer = setTimeout(() => this.poll(), POLL_EVERY_MS);
  }

  private stopPolling() {
    if (this.pollTimer !== undefined) {
      clearTimeout(this.pollTimer);
      this.pollTimer = undefined;
    }
  }

  private poll() {
    this.pollTimer = undefined;
    const run = this.run();
    if (run === null) {
      return;
    }
    this.loadRun(run.id);
  }

  // Runs when the analyst presses "Draft a credit memo" (one agent, spec 07).
  protected start() {
    if (!this.canStart()) {
      return;
    }
    this.startWith(this.api.startAgentRun(this.case().id));
  }

  // Runs when the analyst presses "Run a multi-agent review" (spec 08a).
  protected startReview() {
    if (!this.canStart()) {
      return;
    }
    this.startWith(this.api.startReviewRun(this.case().id));
  }

  // Sends a start request of either kind and shows the new run.
  private startWith(request: Observable<AgentRun>) {
    // Old results go away at the start of every attempt.
    this.error.set(null);
    this.starting.set(true);
    this.send(
      request,
      (run) => {
        this.starting.set(false);
        this.memo.set(null);
        this.editing.set(null);
        this.openSteps.set([]);
        // A new run has no steps yet.
        this.showRun({ ...run, steps: [], agents: [] });
      },
      (error) => {
        this.starting.set(false);
        this.error.set(panelError(error));
        // A run in progress (409) or a run the queue refused (503) is in the list.
        this.loadLatestRun();
      },
    );
  }

  // ---------- The trace ----------

  protected result(step: AgentStep): string {
    return stepResult(step);
  }

  protected progressText(step: AgentStep): string {
    if (step.progress) {
      return 'new information';
    }
    return 'no new information';
  }

  // Only a step with arguments gets a "details" button.
  protected hasArguments(step: AgentStep): boolean {
    if (step.arguments === null) {
      return false;
    }
    return Object.keys(step.arguments).length > 0;
  }

  // The arguments as indented JSON text. The template shows it as text, never as HTML.
  protected argumentsText(step: AgentStep): string {
    return JSON.stringify(step.arguments, null, 2);
  }

  protected key(step: AgentStep): string {
    return stepKey(step);
  }

  protected isOpen(step: AgentStep): boolean {
    return this.openSteps().includes(stepKey(step));
  }

  // Show or hide the arguments of one step.
  protected toggle(step: AgentStep) {
    const key = stepKey(step);
    const open = this.openSteps();
    if (!open.includes(key)) {
      this.openSteps.set([...open, key]);
      return;
    }
    const stillOpen: string[] = [];
    for (const openKey of open) {
      if (openKey !== key) {
        stillOpen.push(openKey);
      }
    }
    this.openSteps.set(stillOpen);
  }

  protected stepAgent(step: AgentStep): string {
    return stepAgentText(step);
  }

  // ---------- The agents of a review ----------

  protected round(task: AgentTask): string {
    return roundText(task.execution);
  }

  protected statusText(task: AgentTask): string {
    return TASK_STATUS_TEXT[task.status] ?? task.status;
  }

  protected startedText(run: AgentRunDetail, task: AgentTask): string {
    return secondsAfter(run.started_at, task.started_at);
  }

  // Empty while the agent is still running.
  protected endedText(run: AgentRunDetail, task: AgentTask): string {
    return secondsAfter(run.started_at, task.finished_at);
  }

  // ---------- The memo ----------

  private loadMemo(memoId: string) {
    const caseId = this.case().id;
    this.send(
      this.api.getMemo(caseId, memoId),
      (memo) => this.memo.set(memo),
      (error) => this.error.set(panelError(error)),
    );
  }

  // The citations one section uses, each once, in order of first use.
  protected sectionCitations(memo: Memo, section: MemoSection): MemoCitation[] {
    const numbers: number[] = [];
    for (const claim of section.claims) {
      for (const number of claim.citations) {
        if (!numbers.includes(number)) {
          numbers.push(number);
        }
      }
    }
    const found: MemoCitation[] = [];
    for (const number of numbers) {
      for (const citation of memo.citations) {
        if (citation.number === number) {
          found.push(citation);
        }
      }
    }
    return found;
  }

  protected badge(memo: Memo): string {
    if (memo.status === 'approved') {
      return 'Approved';
    }
    if (memo.status === 'rejected') {
      return 'Rejected';
    }
    return 'Draft';
  }

  protected onReviewer(event: Event) {
    this.reviewer.set((event.target as HTMLInputElement).value);
  }

  protected onComment(event: Event) {
    this.comment.set((event.target as HTMLTextAreaElement).value);
  }

  // The comment to send: null when the box is empty.
  private commentToSend(): string | null {
    const comment = this.comment().trim();
    if (comment.length === 0) {
      return null;
    }
    return comment;
  }

  // "Edit": every claim becomes a text box of its template. Citations stay as they are.
  protected startEditing() {
    const memo = this.memo();
    if (memo === null || memo.status !== 'draft') {
      return;
    }
    this.error.set(null);
    const sections: EditSection[] = [];
    for (const section of memo.sections) {
      const claims: EditClaim[] = [];
      for (const claim of section.claims) {
        const citations: MemoCitationIn[] = [];
        for (const number of claim.citations) {
          for (const citation of memo.citations) {
            // The API cites a figure entered by hand itself, so it is never sent back.
            if (citation.number === number && citation.kind !== 'figure') {
              citations.push(citationIn(citation));
            }
          }
        }
        claims.push({ template: claim.template, citations });
      }
      sections.push({
        section: section.section as MemoSectionName,
        title: section.title,
        claims,
      });
    }
    this.editing.set(sections);
  }

  protected cancelEditing() {
    this.error.set(null);
    this.editing.set(null);
  }

  // A person typed in one claim's box. The sections are copied, so the signal changes.
  protected onClaim(sectionIndex: number, claimIndex: number, event: Event) {
    const text = (event.target as HTMLTextAreaElement).value;
    const sections = this.editing();
    if (sections === null) {
      return;
    }
    const copy = this.copySections(sections);
    copy[sectionIndex].claims[claimIndex].template = text;
    this.editing.set(copy);
  }

  protected removeClaim(sectionIndex: number, claimIndex: number) {
    const sections = this.editing();
    if (sections === null) {
      return;
    }
    const copy = this.copySections(sections);
    copy[sectionIndex].claims.splice(claimIndex, 1);
    this.editing.set(copy);
  }

  private copySections(sections: EditSection[]): EditSection[] {
    const copy: EditSection[] = [];
    for (const section of sections) {
      const claims: EditClaim[] = [];
      for (const claim of section.claims) {
        claims.push({ template: claim.template, citations: claim.citations });
      }
      copy.push({ section: section.section, title: section.title, claims });
    }
    return copy;
  }

  // "Save": send the edited templates. The API checks them and lists any problems.
  protected save() {
    const memo = this.memo();
    const sections = this.editing();
    if (memo === null || sections === null || !this.canAct()) {
      return;
    }
    const body: MemoSectionIn[] = [];
    for (const section of sections) {
      body.push({ section: section.section, claims: section.claims });
    }
    this.error.set(null);
    this.saving.set(true);
    const edit = {
      reviewer: this.reviewer().trim(),
      comment: this.commentToSend(),
      version: memo.version,
      sections: body,
    };
    this.send(
      this.api.editMemo(this.case().id, memo.id, edit),
      (saved) => {
        this.saving.set(false);
        this.editing.set(null);
        this.memo.set(saved);
      },
      (error) => this.failAction(error),
    );
  }

  // "Approve memo": makes the text final. It is not a credit decision.
  protected approve() {
    const memo = this.memo();
    if (memo === null || !memo.can_approve || !this.canAct()) {
      return;
    }
    this.error.set(null);
    this.saving.set(true);
    // The hash of the text on screen: the API refuses (409) if the text changed since.
    const decision = {
      reviewer: this.reviewer().trim(),
      comment: this.commentToSend(),
      version: memo.version,
      rendered_hash: memo.rendered_hash,
    };
    this.send(
      this.api.approveMemo(this.case().id, memo.id, decision),
      (approved) => this.finishAction(approved),
      (error) => this.failApproval(memo.id, error),
    );
  }

  // "Reject": needs a comment.
  protected reject() {
    const memo = this.memo();
    if (memo === null || !this.canReject()) {
      return;
    }
    this.error.set(null);
    this.saving.set(true);
    const decision = {
      reviewer: this.reviewer().trim(),
      comment: this.commentToSend(),
      version: memo.version,
    };
    this.send(
      this.api.rejectMemo(this.case().id, memo.id, decision),
      (rejected) => this.finishAction(rejected),
      (error) => this.failAction(error),
    );
  }

  private finishAction(memo: Memo) {
    this.saving.set(false);
    this.editing.set(null);
    this.memo.set(memo);
  }

  private failAction(error: unknown) {
    this.saving.set(false);
    this.error.set(panelError(error));
  }

  // A refused approval. When the memo's values changed since it was read, the memo is
  // read again so the person sees the new text; the message stays on screen.
  private failApproval(memoId: string, error: unknown) {
    this.failAction(error);
    const shown = this.error();
    if (shown !== null && shown.message === VALUES_CHANGED) {
      this.loadMemo(memoId);
    }
  }
}
