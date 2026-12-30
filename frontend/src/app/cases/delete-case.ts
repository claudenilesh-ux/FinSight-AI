// The window that asks before a whole case is deleted (spec 19).
// It opens when it is created, and the main screen removes it when it has closed.

import { DecimalPipe } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import {
  afterNextRender,
  Component,
  ElementRef,
  inject,
  input,
  output,
  signal,
  viewChild,
} from '@angular/core';
import { CasesApi, CreditCase } from '../api/cases-api';
import { failedMessage } from '../api/try-again';

@Component({
  imports: [DecimalPipe],
  selector: 'app-delete-case',
  // The same window as "New case", with a few additions.
  styleUrls: ['./new-case.css', './delete-case.css'],
  templateUrl: './delete-case.html',
})
export class DeleteCase {
  private readonly api = inject(CasesApi);

  readonly case = input.required<CreditCase>();
  // Tells the main screen that the case is gone, with the message to show. The message is
  // empty when no clear answer came: the case may be gone, so the list must load again.
  readonly gone = output<string>();
  readonly closed = output<void>();

  protected readonly deleting = signal(false);
  protected readonly error = signal('');
  // What to send with "gone" once the window has closed. undefined: the case is still there.
  private message: string | undefined;
  private readonly dialog = viewChild.required<ElementRef<HTMLDialogElement>>('dialog');

  constructor() {
    afterNextRender(() => this.dialog().nativeElement.showModal());
  }

  // Escape closes the window, but not while the delete runs: its answer must arrive.
  protected keepOpenWhileDeleting(event: Event) {
    if (this.deleting()) {
      event.preventDefault();
    }
  }

  // A browser lets a page stop Escape only once: a second Escape closes the window while the
  // delete still runs. It is opened again then, so the answer or error is not lost.
  protected windowClosed() {
    if (this.deleting()) {
      this.dialog().nativeElement.showModal();
      return;
    }
    if (this.message !== undefined) {
      this.gone.emit(this.message);
    }
    this.closed.emit();
  }

  protected deleteCase() {
    if (this.deleting()) {
      return;
    }
    this.error.set('');
    this.deleting.set(true);
    this.api.deleteCase(this.case().id).subscribe({
      next: () => this.finish(`Case deleted: ${this.case().company_name}.`),
      error: (error: HttpErrorResponse) => this.fail(error),
    });
  }

  private finish(message: string) {
    this.deleting.set(false);
    this.message = message;
    this.dialog().nativeElement.close();
  }

  private fail(error: HttpErrorResponse) {
    // Someone deleted it first, or an earlier try without an answer did work.
    if (error.status === 404) {
      this.finish('This case was already deleted.');
      return;
    }
    this.deleting.set(false);
    // Agents are working on the case. The API says so in its own sentence.
    if (error.status === 409) {
      // A clear answer: the case is still there, whatever an earlier try left open.
      this.message = undefined;
      this.error.set(error.error.detail);
      return;
    }
    let what = 'The case was not deleted.';
    if (error.status === 0 || error.status >= 500) {
      this.message = '';
      what = 'The case may not have been deleted.';
    }
    this.error.set(failedMessage(what, error, 'Check that the API is running, then try again.'));
  }
}
