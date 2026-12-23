// The API answers 503 ("not available now") when something it needs is down, such as the
// database. "detail" then holds a sentence for the user: "... Please try again in a minute."

import { HttpErrorResponse } from '@angular/common/http';

// The sentence of a 503 answer, or null for every other error.
export function tryAgainMessage(error: unknown): string | null {
  if (!(error instanceof HttpErrorResponse) || error.status !== 503) {
    return null;
  }
  // ?. is safe when there is no error body.
  const detail = error.error?.detail;
  if (typeof detail !== 'string') {
    return null;
  }
  return detail;
}

// What to show when something failed: what went wrong, then the API's own sentence if it
// sent one, or else the given advice.
export function failedMessage(what: string, error: unknown, advice: string): string {
  return `${what} ${tryAgainMessage(error) ?? advice}`.trim();
}
