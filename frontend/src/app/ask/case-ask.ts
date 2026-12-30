// The "Ask the documents" panel of one case (spec 06): a question box, a status line
// while the API works, and the answer with its numbered citations.
//
// Everything in an answer comes from documents or from the API, so it is shown as
// plain text ({{ }}), never as HTML.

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
import { Subscription } from 'rxjs';
import { AskAnswer, AskCitation, AskEvent, AskStage, CasesApi, CreditCase } from '../api/cases-api';
import { tryAgainMessage } from '../api/try-again';

// The API has the same limit and checks it again.
export const MOST_QUESTION_CHARACTERS = 500;
export const GENERAL_ERROR = 'Could not get an answer. Please try again.';

// Questions that show what the panel can do: one for the documents, one for a ratio,
// and one more for the documents.
const EXAMPLES = [
  'Which bank provides the working capital facility?',
  'What is the debt service coverage?',
  'What security did the company give?',
];

// The words of the status line for each stage.
export const STAGE_TEXT: Record<AskStage, string> = {
  routing: 'Reading the question…',
  searching: 'Searching the documents…',
  answering: 'Writing and checking an answer…',
};

// The message of a 422 answer. The body is text, because the request reads a stream.
// "detail" is a list of problems (each with a "msg") or one string.
// Pydantic starts the message of a custom check with "Value error, ".
// The analyst only needs the sentence after it.
export function withoutPydanticPrefix(message: string): string {
  const prefix = 'Value error, ';
  if (message.startsWith(prefix)) {
    return message.slice(prefix.length);
  }
  return message;
}

export function validationMessage(body: unknown): string {
  let parsed: unknown = body;
  if (typeof body === 'string') {
    try {
      parsed = JSON.parse(body);
    } catch {
      return GENERAL_ERROR;
    }
  }
  if (parsed === null || typeof parsed !== 'object' || !('detail' in parsed)) {
    return GENERAL_ERROR;
  }
  const detail = (parsed as { detail: unknown }).detail;
  if (typeof detail === 'string') {
    return detail;
  }
  if (Array.isArray(detail)) {
    const messages: string[] = [];
    for (const problem of detail) {
      if (problem && typeof problem.msg === 'string') {
        messages.push(withoutPydanticPrefix(problem.msg));
      }
    }
    if (messages.length > 0) {
      return messages.join(' ');
    }
  }
  return GENERAL_ERROR;
}

@Component({
  selector: 'app-case-ask',
  styleUrl: './case-ask.css',
  templateUrl: './case-ask.html',
})
export class CaseAsk {
  private readonly api = inject(CasesApi);

  // The open case, from the parent.
  readonly case = input.required<CreditCase>();

  protected readonly maxLength = MOST_QUESTION_CHARACTERS;
  protected readonly question = signal('');
  protected readonly running = signal(false);
  protected readonly stage = signal<AskStage | null>(null);
  protected readonly answer = signal<AskAnswer | null>(null);
  protected readonly error = signal('');
  // The citations whose text is shown, by number.
  protected readonly openCitations = signal<number[]>([]);
  // The request that is running, if any.
  private request: Subscription | undefined;
  // Counts the requests. Each request remembers its number, and its events count only
  // while it is still the newest one, so a late event of an old stream changes nothing
  // (changed after the second PR 8 review, 2026-12-22).
  private requestNumber = 0;

  // Ask is possible with a question that is not only spaces, not too long, and when
  // nothing is running. ask() checks the same again.
  protected readonly canAsk = computed(() => {
    const trimmed = this.question().trim();
    if (trimmed.length === 0) {
      return false;
    }
    if (trimmed.length > MOST_QUESTION_CHARACTERS) {
      return false;
    }
    return !this.running();
  });

  protected readonly examples = EXAMPLES;
  // The examples are only for an empty panel: they go away with the first letter typed.
  protected readonly showExamples = computed(() => {
    if (this.running() || this.answer() !== null || this.error() !== '') {
      return false;
    }
    return this.question() === '';
  });

  protected readonly stageText = computed(() => {
    const stage = this.stage();
    if (stage === null) {
      return '';
    }
    return STAGE_TEXT[stage];
  });

  constructor() {
    // The case was deleted: stop waiting for an answer about it (spec 19).
    inject(DestroyRef).onDestroy(() => this.stopRequest());

    // When another case opens, stop the running question and clear everything,
    // so an answer of the old case can never appear in the new one.
    effect(() => {
      this.case();
      untracked(() => this.clear());
    });
  }

  protected onInput(event: Event) {
    const box = event.target as HTMLInputElement;
    this.question.set(box.value);
  }

  // Put an example in the box. The analyst can change it before pressing Ask.
  protected useExample(example: string, box: HTMLInputElement) {
    this.question.set(example);
    box.focus();
  }

  // Runs when the analyst presses Ask (or Enter in the box).
  protected ask(event: Event) {
    event.preventDefault();
    // The same guard as the button: nothing while running, nothing empty or too long.
    if (!this.canAsk()) {
      return;
    }
    // Old results go away at the start of every attempt.
    this.answer.set(null);
    this.error.set('');
    this.openCitations.set([]);
    this.running.set(true);
    this.stage.set(null);

    // Stop the previous request: its stream may still be open after its answer.
    this.stopRequest();
    const number = this.requestNumber;
    const caseId = this.case().id;
    this.request = this.api.ask(caseId, this.question().trim()).subscribe({
      next: (askEvent) => this.receive(askEvent, number),
      error: (error: unknown) => this.fail(error, number),
      complete: () => this.finish(number),
    });
  }

  // True when the request with this number is still the newest one. Another question or
  // another case starts a new number, so events of older requests are ignored.
  private isCurrent(number: number): boolean {
    return number === this.requestNumber;
  }

  // Unsubscribe from the running request, and give the next one a new number.
  private stopRequest() {
    this.request?.unsubscribe();
    this.request = undefined;
    this.requestNumber = this.requestNumber + 1;
  }

  // One event of the stream. Events of an older request are ignored.
  private receive(askEvent: AskEvent, number: number) {
    if (!this.isCurrent(number)) {
      return;
    }
    if (askEvent.event === 'status') {
      this.stage.set(askEvent.data.stage);
    } else if (askEvent.event === 'answer') {
      this.answer.set(askEvent.data);
      this.running.set(false);
      this.stage.set(null);
    } else if (askEvent.event === 'error') {
      // One of the API's own fixed sentences, such as "... Please try again in a minute."
      this.error.set(askEvent.data.detail);
      this.running.set(false);
      this.stage.set(null);
    }
  }

  private fail(error: unknown, number: number) {
    if (!this.isCurrent(number)) {
      return;
    }
    this.running.set(false);
    this.stage.set(null);
    if (error instanceof HttpErrorResponse && error.status === 422) {
      this.error.set(validationMessage(error.error));
    } else {
      this.error.set(tryAgainMessage(error) ?? GENERAL_ERROR);
    }
  }

  // The stream ended. Without an answer or an error event, something went wrong.
  private finish(number: number) {
    if (!this.isCurrent(number)) {
      return;
    }
    if (this.running()) {
      this.running.set(false);
      this.stage.set(null);
      this.error.set(GENERAL_ERROR);
    }
  }

  // Stop the running request and empty the panel.
  private clear() {
    this.stopRequest();
    this.running.set(false);
    this.question.set('');
    this.answer.set(null);
    this.error.set('');
    this.stage.set(null);
    this.openCitations.set([]);
  }

  // Show or hide the text of one citation.
  protected toggle(number: number) {
    const open = this.openCitations();
    if (!open.includes(number)) {
      this.openCitations.set([...open, number]);
      return;
    }
    const stillOpen: number[] = [];
    for (const item of open) {
      if (item !== number) {
        stillOpen.push(item);
      }
    }
    this.openCitations.set(stillOpen);
  }

  protected isOpen(number: number): boolean {
    return this.openCitations().includes(number);
  }

  // The citation with this number, if the answer lists it.
  protected citation(answer: AskAnswer, number: number): AskCitation | undefined {
    for (const citation of answer.citations) {
      if (citation.number === number) {
        return citation;
      }
    }
    return undefined;
  }

  // Only a citation with text can be opened.
  protected hasText(answer: AskAnswer, number: number): boolean {
    const found = this.citation(answer, number);
    return found !== undefined && found.text !== null;
  }

  // "notes.pdf, page 3, Note 5. Bank facilities" or "Ratio: current ratio".
  protected citationLabel(citation: AskCitation): string {
    if (citation.kind === 'ratio') {
      return `Ratio: ${(citation.ratio ?? '').replaceAll('_', ' ')}`;
    }
    if (citation.kind === 'case') {
      return 'Loan request of this case';
    }
    let label = `${citation.filename}, page ${citation.page_number}`;
    if (citation.section !== null) {
      label = `${label}, ${citation.section}`;
    }
    return label;
  }

  // A note under an answer when some documents of the case were not searched, so the
  // answer may be incomplete (changed after the PR 8 review, 2026-12-22).
  // Null when every document was searched, or when no search ran (ratio answers).
  protected notSearchedNote(answer: AskAnswer): string | null {
    const count = answer.documents_not_searchable;
    if (count === null || count === 0) {
      return null;
    }
    if (count === 1) {
      return '1 document of this case was not searched; the documents panel shows why.';
    }
    return `${count} documents of this case were not searched; the documents panel shows why.`;
  }

  // The line under an answer: who wrote it and how it was checked.
  protected footnote(answer: AskAnswer): string {
    if (answer.route === 'ratio') {
      return 'Calculated by the FinSight engine, not by a language model.';
    }
    if (answer.route === 'case') {
      return 'Taken from the details of this case, not from a language model.';
    }
    let text =
      'AI draft. Needs review. Every citation and number was checked against the sources. ' +
      `Model: ${answer.model} · prompt ${answer.prompt_version}`;
    if (answer.retrieval_mode === 'keyword') {
      text = `${text} Searched by keywords only: the embedding model was not available.`;
    }
    return text;
  }
}
