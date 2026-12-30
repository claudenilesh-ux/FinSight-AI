// The "History" panel of one case (spec 02b, R8): every recorded action on the case,
// newest first, with "Show older" for the next page.
//
// The API keeps the log; this panel only reads it. File names and reviewer names in it
// were typed by people, so everything is shown as plain text ({{ }}), never as HTML.

import { DatePipe } from '@angular/common';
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
import { AuditEvent, CasesApi, CreditCase } from '../api/cases-api';
import { failedMessage } from '../api/try-again';
import { titleOf } from '../results/ratio-text';

// How many events one page holds.
export const PAGE_SIZE = 50;
export const EMPTY_TEXT = 'Nothing has happened in this case yet.';
export const LOAD_ERROR = 'The history could not be loaded.';

// One line of the list, ready to show.
interface HistoryRow {
  id: string;
  label: string;
  happenedAt: string;
}

// "A label" or "A label: detail" when there is a detail.
function withDetail(label: string, detail: string): string {
  if (detail === '') {
    return label;
  }
  return `${label}: ${detail}`;
}

// "A label" or "A label (detail)" when there is a detail.
function withBrackets(label: string, detail: string): string {
  if (detail === '') {
    return label;
  }
  return `${label} (${detail})`;
}

// "A label" or "A label by name" when there is a name.
function withReviewer(label: string, reviewer: string): string {
  if (reviewer === '') {
    return label;
  }
  return `${label} by ${reviewer}`;
}

// The detail of an explanation is '<ratio name>: <status>', such as 'current_ratio: ok'.
// It becomes 'Ratio explained: Current ratio (ok)'.
function explanationLabel(detail: string): string {
  const parts = detail.split(': ');
  if (parts.length !== 2 || parts[0] === '') {
    return 'Ratio explained';
  }
  const ratioName = titleOf(parts[0]);
  return withBrackets(`Ratio explained: ${ratioName}`, parts[1]);
}

// The detail of an entered figure is '<figure name>: <amount>', such as
// 'short_term_debt: AED 150.00'. It becomes 'Figure entered: Short term debt (AED 150.00)'.
function enteredLabel(detail: string): string {
  const parts = detail.split(': ');
  if (parts.length !== 2 || parts[0] === '') {
    return 'Figure entered by hand';
  }
  return withBrackets(`Figure entered by hand: ${titleOf(parts[0])}`, parts[1]);
}

// The words shown for one event. Each action has a fixed label.
export function labelOf(event: AuditEvent): string {
  let detail = '';
  if (event.detail !== null) {
    detail = event.detail;
  }
  switch (event.action) {
    case 'case_created':
      return 'Case created';
    case 'document_uploaded':
      return withDetail('Document uploaded', detail);
    case 'document_deleted':
      return withDetail('Document deleted', detail);
    case 'explanation_asked':
      return explanationLabel(detail);
    case 'question_asked':
      return withBrackets('Question asked', detail);
    case 'memo_run_started':
      return 'Memo run started';
    case 'review_run_started':
      return 'Team review started';
    case 'memo_edited':
      return 'Memo edited';
    case 'memo_approved':
      return withReviewer('Memo approved', detail);
    case 'memo_rejected':
      return withReviewer('Memo rejected', detail);
    case 'figure_corrected':
      return enteredLabel(detail);
    case 'case_deleted':
      return withDetail('Case deleted', detail);
    case 'correction_removed':
      return withDetail('Figure from the documents used again', titleOf(detail));
  }
  // A word this screen does not know yet gets a fixed wording, never the raw word.
  return 'Other action';
}

@Component({
  imports: [DatePipe],
  selector: 'app-case-history',
  styleUrl: './case-history.css',
  templateUrl: './case-history.html',
})
export class CaseHistory {
  private readonly api = inject(CasesApi);

  // The open case, from the parent.
  readonly case = input.required<CreditCase>();
  // True while the "History" tab is open. The list loads each time it opens.
  readonly active = input(false);

  // 'idle' until the tab is first opened.
  protected readonly state = signal<'idle' | 'loading' | 'ready' | 'failed'>('idle');
  protected readonly events = signal<AuditEvent[]>([]);
  protected readonly error = signal('');
  // True when the last page was full, so there may be older events.
  protected readonly hasOlder = signal(false);
  protected readonly loadingOlder = signal(false);
  protected readonly olderError = signal('');
  protected readonly emptyText = EMPTY_TEXT;

  // How many events the API has sent so far: the offset of the next page.
  private nextOffset = 0;
  // The request that is running, if any.
  private request: Subscription | undefined;

  // The lines of the list, with their labels.
  protected readonly rows = computed(() => {
    const rows: HistoryRow[] = [];
    for (const event of this.events()) {
      rows.push({ id: event.id, label: labelOf(event), happenedAt: event.happened_at });
    }
    return rows;
  });

  constructor() {
    // The case was deleted: stop waiting for an answer about it (spec 19).
    inject(DestroyRef).onDestroy(() => this.stopRequest());

    // Load the list again when the tab opens, and when another case is chosen while it is
    // open. When the tab is closed, stop waiting for an answer.
    effect(() => {
      this.case();
      const open = this.active();
      untracked(() => {
        if (open) {
          this.reload();
        } else {
          this.stopRequest();
        }
      });
    });
  }

  // Load the first page again, and forget the old list. "Try again" also calls this.
  protected reload() {
    this.stopRequest();
    this.events.set([]);
    this.error.set('');
    this.olderError.set('');
    this.hasOlder.set(false);
    this.loadingOlder.set(false);
    this.nextOffset = 0;
    this.state.set('loading');
    this.fetchPage();
  }

  // "Show older": load the next page under the shown one.
  protected showOlder() {
    if (this.loadingOlder() || this.state() !== 'ready') {
      return;
    }
    this.olderError.set('');
    this.loadingOlder.set(true);
    this.fetchPage();
  }

  // Only the newest request counts: stop waiting for an older one that is still running.
  private stopRequest() {
    this.request?.unsubscribe();
    this.request = undefined;
  }

  // Ask the API for the page at nextOffset, for the case that is open now.
  private fetchPage() {
    const caseId = this.case().id;
    this.stopRequest();
    this.request = this.api.listAuditEvents(caseId, PAGE_SIZE, this.nextOffset).subscribe({
      next: (page) => this.receivePage(caseId, page),
      error: (error: unknown) => this.receiveError(caseId, error),
    });
  }

  // Add a page to the list. An event already shown is skipped: new events move the
  // older ones down, so the next page can repeat the last ones of the page before.
  private receivePage(caseId: string, page: AuditEvent[]) {
    // A late answer for a case that is no longer open changes nothing.
    if (caseId !== this.case().id) {
      return;
    }
    const shown = new Set<string>();
    for (const event of this.events()) {
      shown.add(event.id);
    }
    const list = [...this.events()];
    for (const event of page) {
      if (!shown.has(event.id)) {
        list.push(event);
        shown.add(event.id);
      }
    }
    this.events.set(list);
    this.nextOffset = this.nextOffset + page.length;
    this.hasOlder.set(page.length === PAGE_SIZE);
    this.loadingOlder.set(false);
    this.state.set('ready');
  }

  // Show why a page could not be loaded. The shown list stays when only "Show older" failed.
  private receiveError(caseId: string, error: unknown) {
    if (caseId !== this.case().id) {
      return;
    }
    const message = failedMessage(LOAD_ERROR, error, '');
    if (this.loadingOlder()) {
      this.olderError.set(message);
      this.loadingOlder.set(false);
      return;
    }
    this.error.set(message);
    this.state.set('failed');
  }
}
