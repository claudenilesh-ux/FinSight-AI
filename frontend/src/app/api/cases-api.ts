// This file describes the data we exchange with the API, and sends the requests.
// An "interface" lists the fields an object has and their types.
// The names match the Python models in the backend.

import { HttpClient, HttpEvent, HttpEventType } from '@angular/common/http';
import { inject, Injectable } from '@angular/core';
import { Observable, Subscriber } from 'rxjs';

// What we send to create a case.
export interface CaseCreate {
  company_name: string;
  /** A string, because a JavaScript number cannot hold every money value exactly. */
  requested_amount: string;
  currency: 'AED' | 'USD';
  loan_months: number;
  /** Percent per year, as a string for the same reason as the amount. */
  interest_rate: string;
}

// A saved case: the same fields plus the ones the server adds.
export interface CreditCase extends Omit<CaseCreate, 'loan_months' | 'interest_rate'> {
  /** null for older cases, which were saved without these two. */
  loan_months: number | null;
  interest_rate: string | null;
  id: string;
  status: 'draft';
  created_at: string;
}

// Where a PDF is in the background reading: waiting, being read, done, or failed.
export type DocumentStatus = 'queued' | 'processing' | 'ready' | 'failed';

// Details of one uploaded PDF.
export interface CaseDocument {
  id: string;
  case_id: string;
  filename: string;
  size_bytes: number;
  /** null until the background job has read the pages. */
  page_count: number | null;
  pages_without_text: number[];
  /** Pages where text a person cannot see was found and removed when the PDF was read. */
  pages_with_hidden_text: number[];
  /** Scanned pages whose text was read from the picture (OCR). A person should check their figures. */
  pages_read_by_ocr: number[];
  /** Pages that look scanned but were not read (OCR off, too many pages, too large, or out of time). */
  pages_without_ocr: number[];
  uploaded_at: string;
  status: DocumentStatus;
  /** Why it could not be read, only when status is 'failed'. */
  error: string | null;
  processed_at: string | null;
  /** How many times the background job has tried to read it. */
  tries: number;
}

// The text of one PDF page.
export interface DocumentPage {
  page_number: number;
  text: string;
}

// The financial period of a figure. Parts that could not be read are null.
export interface Period {
  /** 'point_in_time' is measured on one day (a balance sheet); 'period' adds up over time. */
  measurement: 'point_in_time' | 'period';
  frequency: 'annual' | 'half_year' | 'quarterly' | 'monthly' | null;
  financial_year: number | null;
  /** Dates as 'YYYY-MM-DD'. */
  start: string | null;
  end: string | null;
}

// What the API checked about one uploaded document before using its figures.
export interface DocumentCheck {
  document_id: string;
  filename: string;
  document_type:
    | 'financial_statement'
    | 'balance_sheet'
    | 'debt_schedule'
    | 'receivables_ageing'
    | 'credit_policy'
    | 'analyst_notes'
    | 'unknown';
  company_found: string | null;
  ownership: 'verified' | 'mismatch' | 'unverified';
  use_for_calculations: boolean;
  use_for_questions: 'yes' | 'no' | 'pending';
  problem: string | null;
}

// One number found in the PDFs, and where it was found.
export interface Figure {
  name: string;
  status: 'found' | 'missing' | 'unclear';
  amount: string | null;
  currency: string | null;
  year: number | null;
  period: Period | null;
  document_id: string | null;
  filename: string | null;
  page_number: number | null;
  problem: string | null;
  /** Set when the analyst entered this figure by hand (spec 17). It then has no document. */
  correction: FigureCorrection | null;
}

// Why a figure was entered by hand, and what the documents say about it.
export interface FigureCorrection {
  reason: string;
  created_at: string;
  /** The same figure as it was read from the documents. */
  read: Figure;
}

// What we send to enter one figure by hand.
export interface CorrectionIn {
  /** A string, because a JavaScript number cannot hold every money value exactly. */
  amount: string;
  currency: 'AED' | 'USD';
  /** 'YYYY-MM-DD': the day of a balance sheet figure, or the last day of the full year. */
  period_end: string;
  reason: string;
}

// One calculated ratio and how it compares with its limit.
export interface Ratio {
  name: string;
  question: string;
  formula: string;
  unit: 'times' | 'percent';
  value: string | null;
  problem: string | null;
  /** The sample limit, if there is one. A ratio has a minimum or a maximum, never both. */
  minimum: string | null;
  maximum: string | null;
  /** null when nothing was compared: no limit, or no value. */
  needs_review: boolean | null;
  /** The figures of this ratio that the analyst entered by hand (spec 17). */
  entered_figures: string[];
}

// One piece of a bar, such as the interest inside all loan payments.
export interface ChartPart {
  name: string;
  amount: string;
}

// One bar of a chart. The total is the sum of its parts.
export interface ChartBar {
  name: string;
  total: string;
  parts: ChartPart[];
}

// The amounts of one chart. The API works out all of them.
export interface Chart {
  name: string;
  question: string;
  /** The names of the ratios this chart belongs to. */
  ratios: string[];
  currency: string | null;
  /** In words, such as 'Year ended 31 December 2025'. */
  period: string | null;
  bars: ChartBar[];
  /** Why there are no bars. null when there are bars. */
  problem: string | null;
  /** What is left out of a chart that does have bars, and why. */
  note: string | null;
}

// The full result for one case.
export interface Analysis {
  documents: DocumentCheck[];
  figures: Figure[];
  ratios: Ratio[];
  warnings: string[];
  charts: Chart[];
  /** Documents still waiting or being read. Their figures are not included yet. */
  documents_processing: number;
  /** Documents that failed. They are left out of the results. */
  documents_failed: number;
}

// ---------- Figures over the years (spec 13a) ----------

// The amount of one figure in one year, and the page it was read from.
export interface TrendPoint {
  year: number;
  amount: string;
  document_id: string;
  filename: string;
  page_number: number;
}

// How a figure moved from its oldest to its latest year. The API works it out.
export interface TrendChange {
  from_year: number;
  to_year: number;
  /** Such as '31.3' or '-23.8'. null when the oldest amount is 0. */
  percent: string | null;
  direction: 'up' | 'down' | 'flat';
}

// A year that is not drawn, and why. year is null when the problem is about all years.
export interface SkippedYear {
  year: number | null;
  problem: string;
}

// One figure with at least two years, oldest year first.
export interface FigureTrend {
  name: string;
  currency: string | null;
  points: TrendPoint[];
  change: TrendChange;
  skipped: SkippedYear[];
}

// A figure that has years in the documents, but fewer than two that could be drawn.
export interface SkippedFigure {
  name: string;
  skipped: SkippedYear[];
}

// All figures of one case over the years.
export interface CaseTrends {
  figures: FigureTrend[];
  skipped_figures: SkippedFigure[];
  /** Documents still waiting or being read. Their years are not included yet. */
  documents_processing: number;
  /** Documents that failed. They are left out. */
  documents_failed: number;
}

// ---------- The knowledge graph of a case (spec 13b) ----------

// The case itself: the source of the new loan's payments.
export interface CaseNode {
  id: string;
  kind: 'case';
  case_id: string;
}

// One checked document.
export interface DocumentNode {
  id: string;
  kind: 'document';
  document_id: string;
  filename: string;
  document_type: DocumentCheck['document_type'];
  use_for_calculations: boolean;
}

// One page that a figure was read from.
export interface PageNode {
  id: string;
  kind: 'page';
  document_id: string;
  filename: string;
  page_number: number;
}

// One figure of the analysis, the new loan's payments included.
export interface FigureNode {
  id: string;
  kind: 'figure';
  name: string;
  status: Figure['status'];
  amount: string | null;
  currency: string | null;
  year: number | null;
  problem: string | null;
  /** True when the analyst entered it by hand (spec 17). It then has no page. */
  entered_by_analyst: boolean;
}

// One ratio of the analysis.
export interface RatioNode {
  id: string;
  kind: 'ratio';
  name: string;
  value: string | null;
  unit: Ratio['unit'];
  minimum: string | null;
  maximum: string | null;
  needs_review: boolean | null;
  problem: string | null;
}

// Any node. "kind" says which of the five it is.
export type GraphNode = CaseNode | DocumentNode | PageNode | FigureNode | RatioNode;

// One link between two nodes, by their ids.
export interface GraphEdge {
  source: string;
  target: string;
  kind: 'has_document' | 'has_page' | 'found_on' | 'uses' | 'from_loan_request';
}

// The whole graph of one case.
export interface CaseGraph {
  case_id: string;
  nodes: GraphNode[];
  edges: GraphEdge[];
  /** Documents still waiting or being read. They are not in the graph yet. */
  documents_processing: number;
  /** Documents that failed. They are left out. */
  documents_failed: number;
}

// One source of an explanation: a PDF page that holds a figure the ratio uses.
export interface ExplanationSource {
  document_id: string;
  filename: string;
  page_number: number;
}

// A short explanation of one ratio, written by a language model.
// The numbers in it were checked by the API against the results.
export interface Explanation {
  ratio: string;
  /**
   * 'withheld': it broke a check (a number not in the results, or a safety rule); `reason` says which.
   * 'unavailable': no usable answer.
   */
  status: 'ok' | 'withheld' | 'unavailable';
  /** The text, only when status is 'ok'. */
  explanation: string | null;
  /** Why there is no text, or null when status is 'ok'. */
  reason: string | null;
  sources: ExplanationSource[];
  model: string;
  prompt_version: string;
}

// ---------- Asking the documents (spec 06) ----------

// What the API is doing while it answers.
export type AskStage = 'routing' | 'searching' | 'answering';

// One source of an answer: a page of a document, a ratio of the engine, or the loan
// request saved on the case. For a ratio or the case, every document field is null. A ratio's figure page has no section,
// chunk_id or text.
export interface AskCitation {
  number: number;
  kind: 'document' | 'ratio' | 'case';
  ratio: string | null;
  document_id: string | null;
  filename: string | null;
  page_number: number | null;
  section: string | null;
  chunk_id: string | null;
  text: string | null;
}

// One sentence of an answer, with the numbers of its citations.
export interface AskSentence {
  text: string;
  citations: number[];
}

// The whole answer. Only an 'answered' answer has sentences and citations.
export interface AskAnswer {
  question: string;
  /** The question with its spelling repaired, or null when it was read as written. */
  read_as: string | null;
  route: 'documents' | 'ratio' | 'decision' | 'case';
  status: 'answered' | 'abstained' | 'unavailable';
  reason: string | null;
  /** Why there is no answer, in a sentence. null when answered. */
  message: string | null;
  sentences: AskSentence[];
  citations: AskCitation[];
  retrieval_mode: 'hybrid' | 'keyword' | null;
  documents_searched: number | null;
  documents_not_searchable: number | null;
  sources_given: number;
  model: string | null;
  prompt_version: string | null;
  attempts: number;
  trace_id: string;
}

// One event of the answer stream.
export type AskEvent =
  | { event: 'status'; data: { stage: AskStage } }
  | { event: 'answer'; data: AskAnswer }
  | { event: 'error'; data: { detail: string } };

// Reads the events in a text/event-stream body (server-sent events).
// Events are separated by a blank line. In each one, "event:" gives its name and
// "data:" its JSON (several data lines are joined with a new line). Lines that start
// with ":" are comments, such as the API's ": ping", and are skipped.
// The last block is still arriving unless the text ends with a blank line, so it is
// left out until it is complete.
export function parseServerSentEvents(text: string): AskEvent[] {
  const blocks = text.replaceAll('\r\n', '\n').split('\n\n');
  // The last part is empty (the text ended with a blank line) or not finished yet.
  blocks.pop();
  const events: AskEvent[] = [];
  for (const block of blocks) {
    let name = '';
    const dataLines: string[] = [];
    for (const line of block.split('\n')) {
      if (line.startsWith(':')) {
        continue;
      }
      if (line.startsWith('event:')) {
        name = line.slice('event:'.length).trim();
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice('data:'.length).trim());
      }
    }
    // A block of comments only.
    if (name === '' && dataLines.length === 0) {
      continue;
    }
    const data = JSON.parse(dataLines.join('\n'));
    events.push({ event: name, data } as AskEvent);
  }
  return events;
}

// ---------- The agent and the credit memo (spec 07) ----------

// Where an agent run is: waiting for the worker, working, or ended.
export type AgentRunStatus = 'queued' | 'running' | 'completed' | 'stopped';

// What kind of run: one agent (spec 07) or a multi-agent review (spec 08a).
export type AgentRunKind = 'single' | 'review';

// One run of the agent that drafts a credit memo. A run that is 'queued' or 'running'
// has no stop reason yet.
export interface AgentRun {
  id: string;
  case_id: string;
  kind: AgentRunKind;
  status: AgentRunStatus;
  stop_reason: string | null;
  /** The stop reason in plain words. */
  stop_message: string | null;
  /** The review agent that stopped, set only when stop_reason is 'agent_stopped'. */
  stopped_agent: string | null;
  trace_id: string;
  model: string | null;
  prompt_version: string | null;
  steps_used: number;
  /** How many steps the agent may take now. It grows with progress, up to most_steps. */
  step_budget: number;
  most_steps: number;
  tokens_in: number;
  tokens_out: number;
  token_budget: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  /** The memo the run drafted, only when it completed. */
  memo_id: string | null;
  /** How many times a review was resumed after its worker stopped (0, 1 or 2); 0 for a single run. */
  resumes: number;
}

// One step of a run: one model call and the tool it chose.
export interface AgentStep {
  step_number: number;
  /** null when the model call itself failed. */
  tool: string | null;
  /** The model's own words. They may copy document text, so show them only as plain text. */
  arguments: Record<string, unknown> | null;
  outcome: 'ok' | 'tool_error' | 'refused' | 'repeated' | 'stopped' | 'model_error';
  /** True when the step found new information. */
  progress: boolean;
  /** A short result: counts, file names and pages, problems. Never page text. */
  summary: Record<string, unknown>;
  tokens_in: number;
  tokens_out: number;
  attempts: number;
  latency_ms: number;
  created_at: string;
  /** The agent that took the step: 'memo_agent' for a single run. */
  agent: string;
  /** The agent's name on screen, from the API (the web app keeps no list of labels). */
  agent_label: string;
  /** Which execution of the agent: 2 and 3 are the writer's and critic's later rounds. */
  execution: number;
}

// Where one agent of a review is.
export type AgentTaskStatus = 'running' | 'completed' | 'stopped' | 'skipped';

// One execution of one agent of a multi-agent review (spec 08a).
export interface AgentTask {
  agent: string;
  /** The agent's name on screen, from the API. */
  label: string;
  execution: number;
  status: AgentTaskStatus;
  stop_reason: string | null;
  /** The stop reason in plain words. */
  stop_message: string | null;
  steps_used: number;
  step_budget: number;
  tokens_in: number;
  tokens_out: number;
  model: string | null;
  prompt_version: string | null;
  started_at: string;
  finished_at: string | null;
}

// A run with every step, in order, and (for a review) every agent execution.
export interface AgentRunDetail extends AgentRun {
  steps: AgentStep[];
  /** One row per agent execution of a review; empty for a single run. */
  agents: AgentTask[];
}

// The three sections of a memo, in their fixed order.
export type MemoSectionName = 'overview' | 'ratios' | 'document_findings';

// A citation we send when editing: a page, a ratio, or the case's loan request.
export type MemoCitationIn =
  { document_id: string; page: number } | { ratio: string } | { case: 'loan_request' };

// One claim we send: a template with placeholders such as {ratio:current_ratio}.
export interface MemoClaimIn {
  template: string;
  citations: MemoCitationIn[];
}

export interface MemoSectionIn {
  section: MemoSectionName;
  claims: MemoClaimIn[];
}

// What we send to save an edited memo. "version" is the version we edited.
export interface MemoEdit {
  reviewer: string;
  comment: string | null;
  version: number;
  sections: MemoSectionIn[];
}

// What we send to approve or reject a memo. Reject needs a comment.
// Approve needs rendered_hash: the Memo.rendered_hash of the text the person read, so
// the API never freezes a text that changed since (PR 9 review, 2026-12-22).
export interface MemoDecision {
  reviewer: string;
  comment: string | null;
  version: number;
  rendered_hash?: string;
}

// One citation of a memo, numbered from 1 for the whole memo.
export interface MemoCitation {
  number: number;
  /** 'figure': a figure the analyst entered by hand. The API adds it by itself (spec 17). */
  kind: 'document' | 'ratio' | 'case' | 'figure';
  /** "Ratio: debt service coverage", "Case: loan request" or "<filename>, page <n>". */
  label: string;
  document_id: string | null;
  filename: string | null;
  page: number | null;
  ratio: string | null;
}

// One sentence of a memo: its template, the text Python filled in, and its citation numbers.
export interface MemoClaim {
  template: string;
  text: string;
  citations: number[];
}

export interface MemoSection {
  section: string;
  title: string;
  claims: MemoClaim[];
}

// One thing a person did with the memo.
export interface MemoAction {
  action: 'edited' | 'approved' | 'rejected';
  reviewer: string;
  comment: string | null;
  memo_version: number;
  created_at: string;
}

// A credit memo drafted by the agent. Only a person approves or rejects it.
export interface Memo {
  id: string;
  case_id: string;
  run_id: string;
  status: 'draft' | 'approved' | 'rejected';
  version: number;
  sections: MemoSection[];
  citations: MemoCitation[];
  notes: string[];
  /** What the checks found in the current text. A memo with problems cannot be approved. */
  problems: string[];
  can_approve: boolean;
  /** A fingerprint (sha256) of the text as shown. Sent back to approve this exact text. */
  rendered_hash: string;
  decided_by: string | null;
  decision_comment: string | null;
  decided_at: string | null;
  created_at: string;
  updated_at: string;
  history: MemoAction[];
}

// ---------- The audit log of a case (spec 02b) ----------

// The fixed words of the things that are recorded in a case's history.
export type AuditAction =
  | 'case_created'
  | 'document_uploaded'
  | 'document_deleted'
  | 'explanation_asked'
  | 'question_asked'
  | 'memo_run_started'
  | 'review_run_started'
  | 'memo_edited'
  | 'memo_approved'
  | 'memo_rejected'
  | 'figure_corrected'
  | 'correction_removed'
  | 'case_deleted';

// One line of a case's history. The API never changes or deletes a line.
export interface AuditEvent {
  id: string;
  /** The order the events happened in: a higher number is newer. */
  seq: number;
  happened_at: string;
  /** Always 'analyst': the app has no login. */
  actor: 'analyst';
  /** One of AuditAction. A string, so a word added later by the API does not break the screen. */
  action: string;
  /** The id of the document, run or memo the event is about, or null. */
  subject_id: string | null;
  /** A file name, '<ratio name>: <status>', an answer status or a reviewer name, or null. */
  detail: string | null;
}

// A service: one shared object that any component can ask for.
@Injectable({ providedIn: 'root' })
export class CasesApi {
  private readonly http = inject(HttpClient);

  // The dev server forwards /api to FastAPI (see proxy.conf.json), so no CORS setup is needed.
  // Get one page of cases, newest first. "offset" is how many cases to skip,
  // "limit" is how many to send at most.
  list(limit: number, offset: number) {
    return this.http.get<CreditCase[]>(`/api/cases?limit=${limit}&offset=${offset}`);
  }

  // Save a new case.
  create(payload: CaseCreate) {
    return this.http.post<CreditCase>('/api/cases', payload);
  }

  // Delete a case with everything in it (spec 19).
  deleteCase(caseId: string) {
    return this.http.delete<void>(`/api/cases/${caseId}`);
  }

  // Send one PDF. FormData is the standard way to send a file.
  // The API answers 202 at once with the document as "queued": the pages are read later,
  // in a background job.
  upload(caseId: string, file: File) {
    const body = new FormData();
    body.append('file', file);
    return this.http.post<CaseDocument>(`/api/cases/${caseId}/documents`, body);
  }

  // Delete one PDF from a case. The API answers 204 with no body.
  deleteDocument(caseId: string, documentId: string) {
    return this.http.delete<void>(`/api/cases/${caseId}/documents/${documentId}`);
  }

  // Ask a question about the case's documents (spec 06). The answer comes as a stream:
  // "status" events while the API works, then one "answer" (or "error") event.
  // HttpClient gives the text received so far in each progress event ("partialText").
  // That text is the WHOLE text so far, not only the new part, so every time we read
  // all of it again and send on only the events we have not sent yet.
  // Unsubscribing cancels the request.
  ask(caseId: string, question: string): Observable<AskEvent> {
    return new Observable<AskEvent>((subscriber) => {
      // How many events were already sent on.
      let emitted = 0;
      const request = this.http
        .post(
          `/api/cases/${caseId}/ask`,
          { question },
          { observe: 'events', reportProgress: true, responseType: 'text' },
        )
        .subscribe({
          next: (event: HttpEvent<string>) => {
            if (event.type === HttpEventType.DownloadProgress) {
              emitted = sendNewEvents(event.partialText ?? '', emitted, subscriber);
            } else if (event.type === HttpEventType.Response) {
              emitted = sendNewEvents(event.body ?? '', emitted, subscriber);
              subscriber.complete();
            }
          },
          error: (error) => subscriber.error(error),
        });
      // Runs when the subscriber unsubscribes: stop the request.
      return () => request.unsubscribe();
    });
  }

  // Ask for a plain-language explanation of one ratio. The request has no body.
  // It can take up to a minute, because a language model writes the answer.
  explain(caseId: string, ratioName: string): Observable<Explanation> {
    return this.http.post<Explanation>(
      `/api/cases/${caseId}/ratios/${ratioName}/explanation`,
      null,
    );
  }

  // Enter one figure by hand, or change an earlier entry (spec 17).
  saveCorrection(caseId: string, figureName: string, correction: CorrectionIn) {
    return this.http.put<unknown>(`/api/cases/${caseId}/corrections/${figureName}`, correction);
  }

  // Use the figure from the documents again.
  removeCorrection(caseId: string, figureName: string) {
    return this.http.delete<void>(`/api/cases/${caseId}/corrections/${figureName}`);
  }

  // How each figure moved over the years of the statements (spec 13a).
  getCaseTrends(caseId: string): Observable<CaseTrends> {
    return this.http.get<CaseTrends>(`/api/cases/${caseId}/trends`);
  }

  // Which figures, pages and files each ratio comes from (spec 13b).
  getCaseGraph(caseId: string): Observable<CaseGraph> {
    return this.http.get<CaseGraph>(`/api/cases/${caseId}/graph`);
  }

  // ---------- The agent and the credit memo (spec 07) ----------

  // Start an agent run that drafts a credit memo. The request has no body.
  // The API answers 202 at once: the run works in the background.
  startAgentRun(caseId: string): Observable<AgentRun> {
    return this.http.post<AgentRun>(`/api/cases/${caseId}/agent-runs`, null);
  }

  // Start a multi-agent review (spec 08a). The request has no body; the API answers 202
  // at once and the agents work in the background.
  startReviewRun(caseId: string): Observable<AgentRun> {
    return this.http.post<AgentRun>(`/api/cases/${caseId}/review-runs`, null);
  }

  // The newest runs of a case (at most 20, both kinds), newest first, without their steps.
  listAgentRuns(caseId: string): Observable<AgentRun[]> {
    return this.http.get<AgentRun[]>(`/api/cases/${caseId}/agent-runs`);
  }

  // One run with all its steps.
  getAgentRun(caseId: string, runId: string): Observable<AgentRunDetail> {
    return this.http.get<AgentRunDetail>(`/api/cases/${caseId}/agent-runs/${runId}`);
  }

  // The memos of a case, newest first.
  listMemos(caseId: string): Observable<Memo[]> {
    return this.http.get<Memo[]>(`/api/cases/${caseId}/memos`);
  }

  // One memo with its history.
  getMemo(caseId: string, memoId: string): Observable<Memo> {
    return this.http.get<Memo>(`/api/cases/${caseId}/memos/${memoId}`);
  }

  // Save a person's edit. The API checks it again and answers 422 with the problems.
  editMemo(caseId: string, memoId: string, edit: MemoEdit): Observable<Memo> {
    return this.http.put<Memo>(`/api/cases/${caseId}/memos/${memoId}`, edit);
  }

  // Approve the memo's text. This is not a credit decision.
  approveMemo(caseId: string, memoId: string, decision: MemoDecision): Observable<Memo> {
    return this.http.post<Memo>(`/api/cases/${caseId}/memos/${memoId}/approve`, decision);
  }

  // Reject the memo. The decision needs a comment.
  rejectMemo(caseId: string, memoId: string, decision: MemoDecision): Observable<Memo> {
    return this.http.post<Memo>(`/api/cases/${caseId}/memos/${memoId}/reject`, decision);
  }
  // ---------- The audit log of a case (spec 02b) ----------

  // One page of a case's history, newest first. "offset" is how many events to skip,
  // "limit" is how many to send at most.
  listAuditEvents(caseId: string, limit: number, offset: number): Observable<AuditEvent[]> {
    return this.http.get<AuditEvent[]>(
      `/api/cases/${caseId}/audit-events?limit=${limit}&offset=${offset}`,
    );
  }
}

// Sends on the events of the text that were not sent yet, and returns how many
// events have now been sent. A body that is not valid JSON ends the stream with an error.
function sendNewEvents(text: string, emitted: number, subscriber: Subscriber<AskEvent>): number {
  let events: AskEvent[];
  try {
    events = parseServerSentEvents(text);
  } catch (error) {
    subscriber.error(error);
    return emitted;
  }
  for (let index = emitted; index < events.length; index++) {
    subscriber.next(events[index]);
  }
  return Math.max(emitted, events.length);
}
