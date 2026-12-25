// The API answers 503 ("not available now") when something it needs is down, such as the
// database, and 429 ("too many requests") when this visitor sent too many (spec 14a).
// "detail" then holds a sentence for the user: "... Please try again in a minute."

import { HttpErrorResponse } from '@angular/common/http';

// The error body as an object. The question's request asks for plain text (its answer is a
// stream), so there Angular gives the body as a string that still has to be read as JSON.
function readBody(body: unknown): { detail?: unknown } | null {
  if (typeof body !== 'string') {
    return body as { detail?: unknown } | null;
  }
  try {
    return JSON.parse(body);
  } catch {
    // Not JSON, for example an error page of a server in between.
    return null;
  }
}

// The sentence of a 503 or 429 answer, or null for every other error.
export function tryAgainMessage(error: unknown): string | null {
  if (!(error instanceof HttpErrorResponse)) {
    return null;
  }
  if (error.status !== 503 && error.status !== 429) {
    return null;
  }
  // ?. is safe when there is no error body.
  const detail = readBody(error.error)?.detail;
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
