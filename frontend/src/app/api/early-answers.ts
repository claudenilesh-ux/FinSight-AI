// index.html asks for the first data before this code has arrived. This file hands those
// answers to the app, so the app does not ask for the same thing again.

import { HttpInterceptorFn, HttpResponse } from '@angular/common/http';
import { catchError, from, map } from 'rxjs';

declare global {
  interface Window {
    /** The answers index.html is waiting for, by address. */
    earlyAnswers?: Record<string, Promise<unknown>>;
  }
}

// The early answers are only for the start of the page. After this many milliseconds they
// may be out of date, so they are not used any more.
const USE_UNTIL = 10_000;

// Wait for the answer, then give the browser a moment to draw. Without it, the company name
// would have to wait until the ratios are drawn too.
async function afterDrawing(answer: Promise<unknown>) {
  const body = await answer;
  await new Promise((done) => setTimeout(done));
  return body;
}

// An "interceptor" sees every request before it is sent. This one answers a request from the
// early answers if there is one, and sends all others on.
export const useEarlyAnswer: HttpInterceptorFn = (request, next) => {
  const answers = window.earlyAnswers;
  if (request.method !== 'GET' || answers === undefined) {
    return next(request);
  }

  // performance.now() is the time since the page was opened.
  if (performance.now() > USE_UNTIL) {
    window.earlyAnswers = undefined;
    return next(request);
  }

  const answer = answers[request.urlWithParams];
  if (answer === undefined) {
    return next(request);
  }

  // Take the answer out: the next request for the same address must get the newest data.
  delete answers[request.urlWithParams];
  return from(afterDrawing(answer)).pipe(
    map((body) => new HttpResponse({ status: 200, url: request.urlWithParams, body })),
    // If the early request failed, send the normal one.
    catchError(() => next(request)),
  );
};
