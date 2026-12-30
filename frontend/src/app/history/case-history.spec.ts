// Tests for the "History" panel (spec 02b, R8). The API is a fake that the test drives.

import { HttpErrorResponse } from '@angular/common/http';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { Observable, Subject } from 'rxjs';
import { CaseHistory, EMPTY_TEXT, LOAD_ERROR, PAGE_SIZE } from './case-history';
import { AuditEvent, CasesApi, CreditCase } from '../api/cases-api';

const CASE_A: CreditCase = {
  id: 'case-a',
  company_name: 'Dubai Star Trading LLC',
  requested_amount: '250000',
  currency: 'AED',
  loan_months: 36,
  interest_rate: '8',
  status: 'draft',
  created_at: '2026-12-24T10:00:00Z',
};
const CASE_B: CreditCase = { ...CASE_A, id: 'case-b', company_name: 'Al Noor Foods LLC' };

// A made-up event. The test gives the action and the detail.
function makeEvent(seq: number, action: string, detail: string | null = null): AuditEvent {
  return {
    id: `event-${seq}`,
    seq,
    happened_at: '2026-12-24T10:42:00Z',
    actor: 'analyst',
    action,
    subject_id: null,
    detail,
  };
}

// Made-up uploads numbered from first down, newest first.
function makeEvents(count: number, first: number): AuditEvent[] {
  const events: AuditEvent[] = [];
  for (let i = 0; i < count; i++) {
    events.push(makeEvent(first - i, 'document_uploaded', `file-${first - i}.pdf`));
  }
  return events;
}

// One request the panel sent, and the answer the test gives it.
interface SentRequest {
  caseId: string;
  limit: number;
  offset: number;
  answer: Subject<AuditEvent[]>;
}

// A fake API: each listAuditEvents() gives an answer that the test sends later.
class FakeApi {
  sent: SentRequest[] = [];

  listAuditEvents(caseId: string, limit: number, offset: number): Observable<AuditEvent[]> {
    const answer = new Subject<AuditEvent[]>();
    this.sent.push({ caseId, limit, offset, answer });
    return answer;
  }

  // Answer the newest request.
  answerLast(events: AuditEvent[]) {
    const request = this.sent[this.sent.length - 1];
    request.answer.next(events);
    request.answer.complete();
  }
}

function setUp(): { fixture: ComponentFixture<CaseHistory>; api: FakeApi; panel: HTMLElement } {
  const api = new FakeApi();
  TestBed.configureTestingModule({
    imports: [CaseHistory],
    providers: [{ provide: CasesApi, useValue: api }],
  });
  const fixture = TestBed.createComponent(CaseHistory);
  fixture.componentRef.setInput('case', CASE_A);
  fixture.componentRef.setInput('active', true);
  fixture.detectChanges();
  const panel: HTMLElement = fixture.nativeElement.querySelector('section.history');
  return { fixture, api, panel };
}

// The text of each line of the list, with spaces made single.
function lines(panel: HTMLElement): string[] {
  const texts: string[] = [];
  for (const item of panel.querySelectorAll('.events li')) {
    texts.push(item.textContent!.replace(/\s+/g, ' ').trim());
  }
  return texts;
}

// The label of each line, without its time.
function labels(panel: HTMLElement): string[] {
  const texts: string[] = [];
  for (const item of panel.querySelectorAll('.events li .label')) {
    texts.push(item.textContent!.trim());
  }
  return texts;
}

function buttonNamed(panel: HTMLElement, name: string): HTMLButtonElement | null {
  for (const button of panel.querySelectorAll('button')) {
    if (button.textContent!.trim() === name) {
      return button;
    }
  }
  return null;
}

it('asks for the first 50 events of the open case', () => {
  const { api } = setUp();
  expect(api.sent.length).toBe(1);
  expect([api.sent[0].caseId, api.sent[0].limit, api.sent[0].offset]).toEqual([
    'case-a',
    PAGE_SIZE,
    0,
  ]);
});

// One test per action of R8: the action, its detail, and the label on screen.
it.each([
  ['case_created', null, 'Case created'],
  [
    'document_uploaded',
    'dubai-star-trading-2025.pdf',
    'Document uploaded: dubai-star-trading-2025.pdf',
  ],
  ['document_deleted', 'dubai-star-notes-2025.pdf', 'Document deleted: dubai-star-notes-2025.pdf'],
  ['explanation_asked', 'current_ratio: ok', 'Ratio explained: Current ratio (ok)'],
  [
    'explanation_asked',
    'debt_service_coverage: withheld',
    'Ratio explained: Debt service coverage (withheld)',
  ],
  ['question_asked', 'answered', 'Question asked (answered)'],
  ['memo_run_started', null, 'Memo run started'],
  ['review_run_started', null, 'Team review started'],
  ['memo_edited', null, 'Memo edited'],
  ['memo_approved', 'Sara', 'Memo approved by Sara'],
  ['memo_rejected', 'Omar', 'Memo rejected by Omar'],
  [
    'figure_corrected',
    'short_term_debt: AED 1,150.00',
    'Figure entered by hand: Short term debt (AED 1,150.00)',
  ],
  ['figure_corrected', null, 'Figure entered by hand'],
  [
    'correction_removed',
    'short_term_debt',
    'Figure from the documents used again: Short term debt',
  ],
  ['case_deleted', 'Dubai Star Trading LLC', 'Case deleted: Dubai Star Trading LLC'],
  ['some_new_action', '<b>raw</b>', 'Other action'],
])('shows %s (%s) as "%s"', (action, detail, label) => {
  const { fixture, api, panel } = setUp();
  api.answerLast([makeEvent(1, action, detail)]);
  fixture.detectChanges();
  expect(labels(panel)).toEqual([label]);
});

it('shows the local date and time of each event', () => {
  const { fixture, api, panel } = setUp();
  const event = makeEvent(1, 'memo_approved', 'Sara');
  api.answerLast([event]);
  fixture.detectChanges();
  const time = panel.querySelector('.events time')!;
  expect(time.getAttribute('datetime')).toBe(event.happened_at);
  // The same moment written in the browser's own time zone.
  const local = new Date(event.happened_at);
  const months = [
    'Jan',
    'Feb',
    'Mar',
    'Apr',
    'May',
    'Jun',
    'Jul',
    'Aug',
    'Sep',
    'Oct',
    'Nov',
    'Dec',
  ];
  const hours = String(local.getHours()).padStart(2, '0');
  const minutes = String(local.getMinutes()).padStart(2, '0');
  const expected = `${local.getDate()} ${months[local.getMonth()]} ${local.getFullYear()}, ${hours}:${minutes}`;
  expect(time.textContent!.trim()).toBe(expected);
  expect(lines(panel)).toEqual([`Memo approved by Sara · ${expected}`]);
});

it('says so when nothing has happened yet', () => {
  const { fixture, api, panel } = setUp();
  api.answerLast([]);
  fixture.detectChanges();
  expect(panel.querySelector('.empty')!.textContent!.trim()).toBe(EMPTY_TEXT);
  expect(panel.querySelector('.events')).toBeNull();
  expect(buttonNamed(panel, 'Show older')).toBeNull();
});

it('says so when the history could not be loaded, and "Try again" loads it again', () => {
  const { fixture, api, panel } = setUp();
  const request = api.sent[0];
  request.answer.error(new HttpErrorResponse({ status: 500, statusText: 'Server Error' }));
  fixture.detectChanges();
  expect(panel.querySelector('[role=alert]')!.textContent!.trim()).toBe(LOAD_ERROR);
  expect(panel.querySelector('.events')).toBeNull();

  buttonNamed(panel, 'Try again')!.click();
  fixture.detectChanges();
  expect(api.sent.length).toBe(2);
  api.answerLast([makeEvent(1, 'case_created')]);
  fixture.detectChanges();
  expect(labels(panel)).toEqual(['Case created']);
  expect(panel.querySelector('.error')).toBeNull();
});

it('"Show older" loads the next 50 and skips events already shown', () => {
  const { fixture, api, panel } = setUp();
  // A full page: events 60 down to 11.
  api.answerLast(makeEvents(PAGE_SIZE, 60));
  fixture.detectChanges();
  expect(lines(panel).length).toBe(PAGE_SIZE);

  buttonNamed(panel, 'Show older')!.click();
  fixture.detectChanges();
  expect(buttonNamed(panel, 'Show older')!.disabled).toBe(true);
  expect([api.sent[1].caseId, api.sent[1].limit, api.sent[1].offset]).toEqual([
    'case-a',
    PAGE_SIZE,
    PAGE_SIZE,
  ]);
  // Two new events happened meanwhile, so the next page starts with 12 and 11 again.
  api.answerLast(makeEvents(12, 12));
  fixture.detectChanges();

  const shown = labels(panel);
  expect(shown.length).toBe(60);
  expect(new Set(shown).size).toBe(60);
  expect(shown[0]).toBe('Document uploaded: file-60.pdf');
  expect(shown[59]).toBe('Document uploaded: file-1.pdf');
  // The last page was not full, so there is nothing older.
  expect(buttonNamed(panel, 'Show older')).toBeNull();
});

it('keeps the list when "Show older" fails', () => {
  const { fixture, api, panel } = setUp();
  api.answerLast(makeEvents(PAGE_SIZE, 60));
  fixture.detectChanges();
  buttonNamed(panel, 'Show older')!.click();
  api.sent[1].answer.error(new HttpErrorResponse({ status: 500, statusText: 'Server Error' }));
  fixture.detectChanges();
  expect(labels(panel).length).toBe(PAGE_SIZE);
  expect(panel.querySelector('.older-error')!.textContent!.trim()).toBe(LOAD_ERROR);
  expect(buttonNamed(panel, 'Show older')!.disabled).toBe(false);
});

it('shows only case B after a switch from A, even when A answers late', () => {
  const { fixture, api, panel } = setUp();
  const slowA = api.sent[0];

  fixture.componentRef.setInput('case', CASE_B);
  fixture.detectChanges();
  expect(api.sent.length).toBe(2);
  expect(api.sent[1].caseId).toBe('case-b');

  // B answers first, then the slow answer for A arrives.
  api.answerLast([makeEvent(2, 'document_uploaded', 'b.pdf'), makeEvent(1, 'case_created')]);
  slowA.answer.next([makeEvent(9, 'document_deleted', 'a.pdf')]);
  fixture.detectChanges();
  expect(labels(panel)).toEqual(['Document uploaded: b.pdf', 'Case created']);
});

it('loads the list again each time the tab opens, and not while it is closed', () => {
  const { fixture, api, panel } = setUp();
  api.answerLast([makeEvent(1, 'case_created')]);
  fixture.detectChanges();

  fixture.componentRef.setInput('active', false);
  fixture.componentRef.setInput('case', CASE_B);
  fixture.detectChanges();
  expect(api.sent.length).toBe(1);

  fixture.componentRef.setInput('active', true);
  fixture.detectChanges();
  expect(api.sent.length).toBe(2);
  expect(api.sent[1].caseId).toBe('case-b');
  api.answerLast([makeEvent(5, 'memo_edited')]);
  fixture.detectChanges();
  expect(labels(panel)).toEqual(['Memo edited']);
});
