// Tests for the ask() stream of the API service and its event reader (spec 06, R26).

import { HttpEventType, provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { AskEvent, CasesApi, parseServerSentEvents } from './cases-api';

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
