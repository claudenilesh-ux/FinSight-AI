// Tests for the API service: the ask() stream and its event reader (spec 06, R26), the memo
// requests, and the early case list.

import { HttpEventType, provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { firstValueFrom } from 'rxjs';
import {
  AskEvent,
  CasesApi,
  CreditCase,
  MemoDecision,
  MemoEdit,
  parseServerSentEvents,
} from './cases-api';

const ROUTING = 'event: status\ndata: {"stage": "routing"}\n\n';
const SEARCHING = 'event: status\ndata: {"stage": "searching"}\n\n';
const ERROR = 'event: error\ndata: {"detail": "Something went wrong while answering."}\n\n';

function setUp() {
  TestBed.configureTestingModule({
    providers: [provideHttpClient(), provideHttpClientTesting()],
  });
  return { api: TestBed.inject(CasesApi), http: TestBed.inject(HttpTestingController) };
}

function progress(partialText: string) {
  return { type: HttpEventType.DownloadProgress, loaded: partialText.length, partialText } as const;
}

// ---------- parseServerSentEvents ----------

it('reads named events with JSON data', () => {
  expect(parseServerSentEvents(ROUTING + SEARCHING)).toEqual([
    { event: 'status', data: { stage: 'routing' } },
    { event: 'status', data: { stage: 'searching' } },
  ]);
});

it('leaves out an unfinished last event', () => {
  expect(parseServerSentEvents(ROUTING + 'event: status\ndata: {"sta')).toEqual([
    { event: 'status', data: { stage: 'routing' } },
  ]);
});

it('skips comment lines such as the keep-alive ping', () => {
  expect(parseServerSentEvents(': ping\n\n' + ROUTING + ': ping\n\n')).toEqual([
    { event: 'status', data: { stage: 'routing' } },
  ]);
});

it('reads \\r\\n line ends', () => {
  const text = 'event: status\r\ndata: {"stage": "routing"}\r\n\r\n';
  expect(parseServerSentEvents(text)).toEqual([{ event: 'status', data: { stage: 'routing' } }]);
});

it('joins several data lines with a new line', () => {
  const text = 'event: error\ndata: {"detail":\ndata: "x"}\n\n';
  expect(parseServerSentEvents(text)).toEqual([{ event: 'error', data: { detail: 'x' } }]);
});

// ---------- ask() ----------

it('posts the question and sends each event once, in order', () => {
  const { api, http } = setUp();
  const received: AskEvent[] = [];
  let completed = false;
  api.ask('case-1', 'Which bank?').subscribe({
    next: (event) => received.push(event),
    complete: () => (completed = true),
  });
  const request = http.expectOne('/api/cases/case-1/ask');
  expect(request.request.method).toBe('POST');
  expect(request.request.body).toEqual({ question: 'Which bank?' });

  // The progress text is cumulative: each one holds everything so far.
  const all = ROUTING + SEARCHING + ERROR;
  const firstCut = ROUTING.length + 10; // in the middle of the second event
  request.event(progress(all.slice(0, firstCut)));
  expect(received.length).toBe(1);
  request.event(progress(all.slice(0, ROUTING.length + SEARCHING.length)));
  request.event(progress(all));
  request.flush(all);

  expect(received).toEqual([
    { event: 'status', data: { stage: 'routing' } },
    { event: 'status', data: { stage: 'searching' } },
    { event: 'error', data: { detail: 'Something went wrong while answering.' } },
  ]);
  expect(completed).toBe(true);
  http.verify();
});

it('never sends an event twice when the same text arrives again', () => {
  const { api, http } = setUp();
  const received: AskEvent[] = [];
  api.ask('case-1', 'Which bank?').subscribe((event) => received.push(event));
  const request = http.expectOne('/api/cases/case-1/ask');
  request.event(progress(ROUTING));
  request.event(progress(ROUTING));
  request.event(progress(ROUTING + ': ping\n\n'));
  request.flush(ROUTING + ': ping\n\n' + SEARCHING);
  expect(received).toEqual([
    { event: 'status', data: { stage: 'routing' } },
    { event: 'status', data: { stage: 'searching' } },
  ]);
});

it('gives an error for an HTTP 404', () => {
  const { api, http } = setUp();
  let status = 0;
  api.ask('case-1', 'Which bank?').subscribe({
    error: (error) => (status = error.status),
  });
  http
    .expectOne('/api/cases/case-1/ask')
    .flush('{"detail": "Case not found"}', { status: 404, statusText: 'Not Found' });
  expect(status).toBe(404);
});

it('cancels the request when the subscriber unsubscribes', () => {
  const { api, http } = setUp();
  const subscription = api.ask('case-1', 'Which bank?').subscribe();
  const request = http.expectOne('/api/cases/case-1/ask');
  subscription.unsubscribe();
  expect(request.cancelled).toBe(true);
});

// ---------- Agent runs and memos (spec 07, R24) ----------

const EDIT: MemoEdit = {
  reviewer: 'Layla',
  comment: null,
  version: 1,
  sections: [
    {
      section: 'ratios',
      claims: [
        {
          template: 'Debt service coverage is {ratio:debt_service_coverage}.',
          citations: [{ ratio: 'debt_service_coverage' }],
        },
      ],
    },
  ],
};
const DECISION: MemoDecision = {
  reviewer: 'Layla',
  comment: 'Not enough detail.',
  version: 2,
  rendered_hash: 'c'.repeat(64),
};

// Each row: what the test calls, then the method, URL and body the API should get.
const CALLS: [string, (api: CasesApi) => unknown, string, string, unknown][] = [
  ['startAgentRun', (api) => api.startAgentRun('c1'), 'POST', '/api/cases/c1/agent-runs', null],
  // Spec 08a, R22: a multi-agent review, also with no body.
  ['startReviewRun', (api) => api.startReviewRun('c1'), 'POST', '/api/cases/c1/review-runs', null],
  ['listAgentRuns', (api) => api.listAgentRuns('c1'), 'GET', '/api/cases/c1/agent-runs', null],
  ['getAgentRun', (api) => api.getAgentRun('c1', 'r1'), 'GET', '/api/cases/c1/agent-runs/r1', null],
  ['listMemos', (api) => api.listMemos('c1'), 'GET', '/api/cases/c1/memos', null],
  ['getMemo', (api) => api.getMemo('c1', 'm1'), 'GET', '/api/cases/c1/memos/m1', null],
  ['editMemo', (api) => api.editMemo('c1', 'm1', EDIT), 'PUT', '/api/cases/c1/memos/m1', EDIT],
  [
    'approveMemo',
    (api) => api.approveMemo('c1', 'm1', DECISION),
    'POST',
    '/api/cases/c1/memos/m1/approve',
    DECISION,
  ],
  [
    'rejectMemo',
    (api) => api.rejectMemo('c1', 'm1', DECISION),
    'POST',
    '/api/cases/c1/memos/m1/reject',
    DECISION,
  ],
];

it.each(CALLS)('%s sends the right method, URL and body', (_name, call, method, url, body) => {
  const { api, http } = setUp();
  const answer = call(api) as { subscribe: () => void };
  answer.subscribe();
  const request = http.expectOne(url);
  expect(request.request.method).toBe(method);
  expect(request.request.body).toEqual(body);
  request.flush({});
  http.verify();
});

// ---------- list: the early answer from index.html ----------

const EARLY_ADDRESS = '/api/cases?limit=21&offset=0';

// Put an early answer in place, like the script in index.html does.
function setEarlyCases(answer: Promise<CreditCase[]>) {
  window.earlyCases = { address: EARLY_ADDRESS, answer };
}

it('uses the early list once, then asks the API again', async () => {
  const { api, http } = setUp();
  setEarlyCases(Promise.resolve([]));
  expect(await firstValueFrom(api.list(21, 0))).toEqual([]);
  http.expectNone(EARLY_ADDRESS);

  api.list(21, 0).subscribe();
  http.expectOne(EARLY_ADDRESS).flush([]);
  http.verify();
});

it('asks the API itself when the early request failed', async () => {
  const { api, http } = setUp();
  setEarlyCases(Promise.reject(new Error('The cases could not be loaded early.')));
  const answer = firstValueFrom(api.list(21, 0));
  await new Promise((done) => setTimeout(done)); // Let the failed answer arrive.
  http.expectOne(EARLY_ADDRESS).flush([]);
  expect(await answer).toEqual([]);
});

it('does not use the early list for another page', () => {
  const { api, http } = setUp();
  setEarlyCases(Promise.resolve([]));
  api.list(21, 20).subscribe();
  http.expectOne('/api/cases?limit=21&offset=20').flush([]);
  http.verify();
});
