// Tests for the "Ask the documents" panel. The API is a fake that the test drives.

import { HttpErrorResponse } from '@angular/common/http';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { Observable, Subject } from 'rxjs';
import { CaseAsk, GENERAL_ERROR } from './case-ask';
import { AskAnswer, AskEvent, CasesApi, CreditCase } from '../api/cases-api';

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

const ANSWERED: AskAnswer = {
  question: 'Which bank provides the working capital facility?',
  read_as: null,
  route: 'documents',
  status: 'answered',
  reason: null,
  message: null,
  sentences: [
    {
      text: 'The company has a revolving working capital line of AED 500,000 from Gulf Crescent Bank.',
      citations: [1],
    },
  ],
  citations: [
    {
      number: 1,
      kind: 'document',
      ratio: null,
      document_id: 'doc-1',
      filename: 'dubai-star-notes-2025.pdf',
      page_number: 3,
      section: 'Note 5. Bank facilities and covenants',
      chunk_id: 'chunk-1',
      text: 'Note 5. Bank facilities and covenants\nThe company has a revolving line.',
    },
  ],
  retrieval_mode: 'hybrid',
  documents_searched: 2,
  documents_not_searchable: 0,
  sources_given: 5,
  model: 'mock',
  prompt_version: 'answer_question v1',
  attempts: 1,
  trace_id: 'a'.repeat(32),
};

const RATIO_ANSWER: AskAnswer = {
  ...ANSWERED,
  question: 'What is the DSCR?',
  route: 'ratio',
  sentences: [
    { text: 'Debt service coverage is 1.89 times.', citations: [1, 2] },
    {
      text: 'The sample limit is at least 1.25 times, and the result is: within the limit.',
      citations: [1],
    },
  ],
  citations: [
    {
      number: 1,
      kind: 'ratio',
      ratio: 'debt_service_coverage',
      document_id: null,
      filename: null,
      page_number: null,
      section: null,
      chunk_id: null,
      text: null,
    },
    {
      number: 2,
      kind: 'document',
      ratio: null,
      document_id: 'doc-2',
      filename: 'dubai-star-trading-2025.pdf',
      page_number: 3,
      section: null,
      chunk_id: null,
      text: null,
    },
  ],
  retrieval_mode: null,
  documents_searched: null,
  documents_not_searchable: null,
  sources_given: 0,
  model: null,
  prompt_version: null,
  attempts: 0,
};

// A fake API: each ask() gives a stream the test pushes events into, and records
// the questions and whether the panel unsubscribed.
class FakeApi {
  questions: string[] = [];
  streams: Subject<AskEvent>[] = [];
  unsubscribed = 0;

  ask(caseId: string, question: string): Observable<AskEvent> {
    this.questions.push(`${caseId}: ${question}`);
    const stream = new Subject<AskEvent>();
    this.streams.push(stream);
    return new Observable<AskEvent>((subscriber) => {
      const inner = stream.subscribe(subscriber);
      return () => {
        this.unsubscribed = this.unsubscribed + 1;
        inner.unsubscribe();
      };
    });
  }
}

function setUp(): { fixture: ComponentFixture<CaseAsk>; api: FakeApi; panel: HTMLElement } {
  const api = new FakeApi();
  TestBed.configureTestingModule({
    imports: [CaseAsk],
    providers: [{ provide: CasesApi, useValue: api }],
  });
  const fixture = TestBed.createComponent(CaseAsk);
  fixture.componentRef.setInput('case', CASE_A);
  fixture.detectChanges();
  const panel: HTMLElement = fixture.nativeElement.querySelector('section.ask');
  return { fixture, api, panel };
}

// The question box and the Ask button, found inside the panel.
function questionBox(panel: HTMLElement): HTMLInputElement {
  return panel.querySelector<HTMLInputElement>('#ask-question')!;
}

function buttonNamed(panel: HTMLElement, name: string): HTMLButtonElement {
  for (const button of panel.querySelectorAll('button')) {
    if (button.textContent!.trim() === name) {
      return button;
    }
  }
  throw new Error(`No button named ${name}`);
}

function type(fixture: ComponentFixture<CaseAsk>, panel: HTMLElement, text: string) {
  const box = questionBox(panel);
  box.value = text;
  box.dispatchEvent(new Event('input'));
  fixture.detectChanges();
}

function askQuestion(fixture: ComponentFixture<CaseAsk>, panel: HTMLElement, text: string) {
  type(fixture, panel, text);
  buttonNamed(panel, 'Ask').click();
  fixture.detectChanges();
}

function push(fixture: ComponentFixture<CaseAsk>, api: FakeApi, event: AskEvent) {
  api.streams[api.streams.length - 1].next(event);
  fixture.detectChanges();
}

it('stops waiting for the answer when the panel goes away, as after the case was deleted', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Which bank provides the working capital facility?');
  expect(api.unsubscribed).toBe(0);
  fixture.destroy();
  expect(api.unsubscribed).toBe(1);
});

it('keeps Ask disabled for a question of only spaces and sends nothing', () => {
  const { fixture, api, panel } = setUp();
  expect(buttonNamed(panel, 'Ask').disabled).toBe(true);
  type(fixture, panel, '    ');
  expect(buttonNamed(panel, 'Ask').disabled).toBe(true);
  panel.querySelector('form')!.dispatchEvent(new Event('submit'));
  expect(api.questions).toEqual([]);
  expect(questionBox(panel).getAttribute('maxlength')).toBe('500');
});

it('shows the stages, then the answer with its citations', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, '  Which bank provides the working capital facility?  ');
  expect(api.questions).toEqual(['case-a: Which bank provides the working capital facility?']);
  expect(buttonNamed(panel, 'Ask').disabled).toBe(true);

  const stage = panel.querySelector('[aria-live=polite]')!;
  push(fixture, api, { event: 'status', data: { stage: 'routing' } });
  expect(stage.textContent).toContain('Reading the question…');
  push(fixture, api, { event: 'status', data: { stage: 'searching' } });
  expect(stage.textContent).toContain('Searching the documents…');
  push(fixture, api, { event: 'status', data: { stage: 'answering' } });
  expect(stage.textContent).toContain('Writing and checking an answer…');

  push(fixture, api, { event: 'answer', data: ANSWERED });
  expect(stage.textContent!.trim()).toBe('');
  expect(panel.querySelector('.sentences')!.textContent).toContain(
    'AED 500,000 from Gulf Crescent',
  );
  const item = panel.querySelector('.citations li')!;
  expect(item.textContent!.replace(/\s+/g, ' ').trim()).toBe(
    '[1] dubai-star-notes-2025.pdf, page 3, Note 5. Bank facilities and covenants',
  );
  expect(panel.querySelector('.footnote')!.textContent).toBe(
    'AI draft. Needs review. Every citation and number was checked against the sources. ' +
      'Model: mock · prompt answer_question v1',
  );
  expect(buttonNamed(panel, 'Ask').disabled).toBe(false);

  // Clicking the citation in the sentence shows its text; clicking again hides it.
  expect(panel.querySelector('.source-text')).toBeNull();
  panel.querySelector<HTMLButtonElement>('.sentences button.cite')!.click();
  fixture.detectChanges();
  expect(panel.querySelector('.source-text')!.textContent).toBe(ANSWERED.citations[0].text);
  panel.querySelector<HTMLButtonElement>('.citations button.cite')!.click();
  fixture.detectChanges();
  expect(panel.querySelector('.source-text')).toBeNull();
});

it('says when the search used keywords only', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Which bank?');
  push(fixture, api, { event: 'answer', data: { ...ANSWERED, retrieval_mode: 'keyword' } });
  expect(panel.querySelector('.footnote')!.textContent).toContain(
    ' Searched by keywords only: the embedding model was not available.',
  );
});

// Changed after the PR 8 review (2026-12-22): an answer from part of the documents says so.
it('notes the documents that were not searched under an answer', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Which bank?');
  push(fixture, api, { event: 'answer', data: { ...ANSWERED, documents_not_searchable: 1 } });
  expect(panel.querySelector('.answer .not-searched')!.textContent).toBe(
    '1 document of this case was not searched; the documents panel shows why.',
  );
});

it('notes two documents that were not searched in the plural', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Which bank?');
  push(fixture, api, { event: 'answer', data: { ...ANSWERED, documents_not_searchable: 2 } });
  expect(panel.querySelector('.answer .not-searched')!.textContent).toBe(
    '2 documents of this case were not searched; the documents panel shows why.',
  );
});

it('has no not-searched note when every document was searched', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Which bank?');
  push(fixture, api, { event: 'answer', data: ANSWERED });
  expect(panel.querySelector('.answer')).not.toBeNull();
  expect(panel.querySelector('.not-searched')).toBeNull();
});

it('has no not-searched note on a ratio answer, which searches nothing', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'What is the DSCR?');
  push(fixture, api, {
    event: 'answer',
    data: { ...RATIO_ANSWER, documents_searched: null, documents_not_searchable: null },
  });
  expect(panel.querySelector('.answer')).not.toBeNull();
  expect(panel.querySelector('.not-searched')).toBeNull();
});

it('shows the not_in_searched_documents message as it comes', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Who is the external auditor?');
  const message =
    'The searched documents do not answer this question. 1 document of this case was not ' +
    'searched; the documents panel shows why.';
  push(fixture, api, {
    event: 'answer',
    data: {
      ...ANSWERED,
      status: 'abstained',
      reason: 'not_in_searched_documents',
      message,
      sentences: [],
      citations: [],
      documents_not_searchable: 1,
    },
  });
  expect(panel.querySelector('.message')!.textContent).toBe(message);
  expect(panel.querySelector('.not-searched')).toBeNull();
});

it('shows ratio and figure-page citations as plain text, with no button', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'What is the DSCR?');
  push(fixture, api, { event: 'answer', data: RATIO_ANSWER });
  expect(panel.querySelectorAll('button.cite').length).toBe(0);
  const texts: string[] = [];
  for (const item of panel.querySelectorAll('.citations li')) {
    texts.push(item.textContent!.replace(/\s+/g, ' ').trim());
  }
  expect(texts).toEqual([
    '[1] Ratio: debt service coverage',
    '[2] dubai-star-trading-2025.pdf, page 3',
  ]);
  const sentences = panel.querySelector('.sentences')!.textContent!.replace(/\s+/g, ' ');
  expect(sentences).toContain('Debt service coverage is 1.89 times. [1] [2] The sample limit');
  expect(panel.querySelector('.footnote')!.textContent).toBe(
    'Calculated by the FinSight engine, not by a language model.',
  );
});

it('shows the message of an answer that is not answered', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Who is the external auditor?');
  const message = 'The documents of this case do not answer this question.';
  push(fixture, api, {
    event: 'answer',
    data: {
      ...ANSWERED,
      status: 'abstained',
      reason: 'not_in_documents',
      message,
      sentences: [],
      citations: [],
    },
  });
  expect(panel.querySelector('.message')!.textContent).toBe(message);
  expect(panel.querySelector('.sentences')).toBeNull();
});

it('shows document text as text, never as HTML', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Which bank?');
  const bold = '<b>bold</b>';
  const answer: AskAnswer = {
    ...ANSWERED,
    sentences: [{ text: `A sentence with ${bold}`, citations: [1] }],
    citations: [{ ...ANSWERED.citations[0], text: `Source with ${bold}`, section: `Note ${bold}` }],
  };
  push(fixture, api, { event: 'answer', data: answer });
  panel.querySelector<HTMLButtonElement>('.sentences button.cite')!.click();
  fixture.detectChanges();
  expect(panel.querySelector('.sentences')!.textContent).toContain(bold);
  expect(panel.querySelector('.source-text')!.textContent).toContain(bold);
  expect(panel.querySelector('.citations')!.textContent).toContain(`Note ${bold}`);
  expect(panel.querySelector('b')).toBeNull();
});

it('shows the API message of a 422 with a list of problems', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Which bank?');
  const body = JSON.stringify({
    detail: [{ msg: 'Value error, The question must contain a letter or a digit.' }],
  });
  api.streams[0].error(new HttpErrorResponse({ status: 422, error: body }));
  fixture.detectChanges();
  expect(panel.querySelector('[role=alert]')!.textContent).toBe(
    'The question must contain a letter or a digit.',
  );
  expect(buttonNamed(panel, 'Ask').disabled).toBe(false);
});

it('shows the API message of a 422 with a string detail', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Which bank?');
  const body = JSON.stringify({ detail: 'This question is not allowed.' });
  api.streams[0].error(new HttpErrorResponse({ status: 422, error: body }));
  fixture.detectChanges();
  expect(panel.querySelector('[role=alert]')!.textContent).toBe('This question is not allowed.');
});

it('shows the general text for a 422 whose body cannot be read', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Which bank?');
  api.streams[0].error(new HttpErrorResponse({ status: 422, error: 'not json' }));
  fixture.detectChanges();
  expect(panel.querySelector('[role=alert]')!.textContent).toBe(GENERAL_ERROR);
});

it('shows the general text for a 404 and a 500, and the API sentence of an error event', () => {
  const { fixture, api, panel } = setUp();
  for (const status of [404, 500]) {
    askQuestion(fixture, panel, 'Which bank?');
    api.streams[api.streams.length - 1].error(
      new HttpErrorResponse({ status, error: '{"detail": "Case not found"}' }),
    );
    fixture.detectChanges();
    expect(panel.querySelector('[role=alert]')!.textContent).toBe(GENERAL_ERROR);
  }
  askQuestion(fixture, panel, 'Which bank?');
  // The old error is cleared when a new question starts.
  expect(panel.querySelector('[role=alert]')).toBeNull();
  push(fixture, api, { event: 'error', data: { detail: 'Something went wrong.' } });
  expect(panel.querySelector('[role=alert]')!.textContent).toBe('Something went wrong.');
});

it('says to try again in a minute when the database is down', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Which bank?');
  // The question's request asks for plain text, so Angular gives the body as a string.
  const detail = 'The database is not available right now. Please try again in a minute.';
  api.streams[0].error(new HttpErrorResponse({ status: 503, error: JSON.stringify({ detail }) }));
  fixture.detectChanges();
  expect(panel.querySelector('[role=alert]')!.textContent).toBe(detail);
});

it('says to try again in a minute after too many questions (429)', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Which bank?');
  const detail = 'Too many requests. Please try again in a minute.';
  api.streams[0].error(new HttpErrorResponse({ status: 429, error: JSON.stringify({ detail }) }));
  fixture.detectChanges();
  expect(panel.querySelector('[role=alert]')!.textContent).toBe(detail);
});

it('clears the old answer at the start of every question', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Which bank?');
  push(fixture, api, { event: 'answer', data: ANSWERED });
  expect(panel.querySelector('.answer')).not.toBeNull();
  askQuestion(fixture, panel, 'Which bank again?');
  expect(panel.querySelector('.answer')).toBeNull();
});

it('cancels a running question when another case opens', async () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Which bank?');
  push(fixture, api, { event: 'status', data: { stage: 'searching' } });
  const oldStream = api.streams[0];

  fixture.componentRef.setInput('case', CASE_B);
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();

  expect(api.unsubscribed).toBe(1);
  expect(questionBox(panel).value).toBe('');
  expect(panel.querySelector('[aria-live=polite]')!.textContent!.trim()).toBe('');
  // An answer of the old case that still arrives is never shown.
  oldStream.next({ event: 'answer', data: ANSWERED });
  fixture.detectChanges();
  expect(panel.querySelector('.answer')).toBeNull();
  // Ask works again in the new case.
  type(fixture, panel, 'Which bank?');
  expect(buttonNamed(panel, 'Ask').disabled).toBe(false);
});

// Second PR 8 review (2026-12-22): the old stream ends after its answer, while a new
// question already runs. Its late end must not show an error or enable Ask.
it('ignores the late end of an old stream after a new question', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Which bank?');
  push(fixture, api, { event: 'answer', data: ANSWERED });
  const oldStream = api.streams[0];

  askQuestion(fixture, panel, 'Which bank again?');
  expect(api.questions.length).toBe(2);
  // The old request is stopped when the new one starts.
  expect(api.unsubscribed).toBe(1);
  oldStream.complete();
  fixture.detectChanges();

  expect(panel.querySelector('[role=alert]')).toBeNull();
  expect(buttonNamed(panel, 'Ask').disabled).toBe(true);
  // The new question still gets its answer.
  push(fixture, api, { event: 'answer', data: ANSWERED });
  expect(panel.querySelector('.answer')).not.toBeNull();
  expect(panel.querySelector('[role=alert]')).toBeNull();
});

it('ignores an old stream that keeps sending after a new question', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'Which bank?');
  push(fixture, api, { event: 'answer', data: ANSWERED });
  const oldStream = api.streams[0];
  askQuestion(fixture, panel, 'Which bank again?');

  oldStream.next({ event: 'error', data: { detail: 'late' } });
  oldStream.error(new Error('late'));
  fixture.detectChanges();

  expect(panel.querySelector('[role=alert]')).toBeNull();
  expect(buttonNamed(panel, 'Ask').disabled).toBe(true);
});

it('puts an example in the box without asking it, and hides the examples', () => {
  const { fixture, api, panel } = setUp();
  const example = 'What is the debt service coverage?';
  buttonNamed(panel, example).click();
  fixture.detectChanges();
  expect(questionBox(panel).value).toBe(example);
  expect(api.streams.length).toBe(0);
  expect(buttonNamed(panel, 'Ask').disabled).toBe(false);
  expect(panel.querySelector('.examples')).toBeNull();
});

const CASE_ANSWER: AskAnswer = {
  ...RATIO_ANSWER,
  question: 'when this load request came?',
  read_as: 'when this loan request came?',
  route: 'case',
  sentences: [
    { text: 'This case was created in FinSight on 26 December 2026 (UTC).', citations: [1] },
  ],
  citations: [{ ...RATIO_ANSWER.citations[0], number: 1, kind: 'case', ratio: null }],
};

it('shows how a mistyped question was read, and the loan request as the source', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'when this load request came?');
  push(fixture, api, { event: 'answer', data: CASE_ANSWER });
  expect(panel.querySelector('.read-as')!.textContent).toContain(
    'Read as: “when this loan request came?”',
  );
  expect(panel.querySelector('.citations')!.textContent).toContain('Loan request of this case');
  expect(panel.querySelector('.footnote')!.textContent).toContain(
    'Taken from the details of this case, not from a language model.',
  );
});

it('says nothing about the spelling when the question was read as written', () => {
  const { fixture, api, panel } = setUp();
  askQuestion(fixture, panel, 'What is the DSCR?');
  push(fixture, api, { event: 'answer', data: RATIO_ANSWER });
  expect(panel.querySelector('.read-as')).toBeNull();
});
