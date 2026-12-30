// The main screen: the list of cases on the left and the open case on the right.
// The HTML for it is in app.html. The "New case" window is in cases/new-case.ts.

import { DatePipe, DecimalPipe, NgTemplateOutlet, TitleCasePipe } from '@angular/common';
import {
  afterNextRender,
  Component,
  computed,
  ElementRef,
  inject,
  Injector,
  signal,
  viewChild,
} from '@angular/core';
import { Subscription } from 'rxjs';
import { CaseAsk } from './ask/case-ask';
import { DeleteCase } from './cases/delete-case';
import { NewCase } from './cases/new-case';
import { CaseDocuments } from './documents/case-documents';
import { CaseGraphPanel } from './graph/case-graph';
// Only the type, in its own line: otherwise the panel's code would load with the first screen.
import type { PageChoice } from './graph/case-graph';
import { CaseHistory } from './history/case-history';
import { CaseMemo } from './memo/case-memo';
import { CasesApi, CreditCase } from './api/cases-api';
import { failedMessage } from './api/try-again';
import { ThemeSwitch } from './theme/theme-switch';

// How many cases the list shows at a time.
const PAGE_SIZE = 20;

// The five parts of an open case. Only one is on the screen at a time.
type TabId = 'analysis' | 'ask' | 'memo' | 'graph' | 'history';

@Component({
  imports: [
    CaseAsk,
    CaseDocuments,
    CaseGraphPanel,
    CaseHistory,
    CaseMemo,
    DatePipe,
    DecimalPipe,
    DeleteCase,
    NewCase,
    NgTemplateOutlet,
    ThemeSwitch,
    TitleCasePipe,
  ],
  selector: 'app-root',
  styleUrl: './app.css',
  templateUrl: './app.html',
})
export class App {
  // Ask Angular for the shared CasesApi object.
  private readonly api = inject(CasesApi);
  private readonly injector = inject(Injector);

  // A signal is a value that the screen watches.
  // When we change it with set(), Angular updates the screen by itself.
  protected readonly cases = signal<CreditCase[]>([]);
  protected readonly listState = signal<'loading' | 'ready' | 'failed'>('loading');
  // What to show when listState is 'failed'.
  protected readonly listError = signal('');
  // How many newer cases come before the shown page. 0 is the first page.
  protected readonly offset = signal(0);
  // True when there is at least one case after the shown page.
  protected readonly hasOlder = signal(false);
  // The request for the list that is still running, if any.
  private listRequest: Subscription | undefined;
  protected readonly selected = signal<CreditCase | undefined>(undefined);
  protected readonly savedMessage = signal('');
  // True while the "New case" window is open.
  protected readonly newCaseOpen = signal(false);
  // The case the window asks about before it is deleted. undefined: the window is closed.
  protected readonly caseToDelete = signal<CreditCase | undefined>(undefined);
  // The line with "Case created" or "Case deleted".
  private readonly statusLine = viewChild.required<ElementRef<HTMLElement>>('status');
  // On a phone the case list is folded away. This opens it.
  protected readonly listOpen = signal(false);

  // "short" is the name on a phone, where the full names do not fit next to each other.
  protected readonly tabs: { id: TabId; name: string; short: string }[] = [
    { id: 'analysis', name: 'Analysis', short: 'Analysis' },
    { id: 'ask', name: 'Ask the documents', short: 'Ask' },
    { id: 'memo', name: 'Credit memo', short: 'Memo' },
    { id: 'graph', name: 'Knowledge graph', short: 'Graph' },
    { id: 'history', name: 'History', short: 'History' },
  ];
  protected readonly tab = signal<TabId>('analysis');
  // The row of tabs, to move the focus with the arrow keys.
  private readonly tabRow = viewChild<ElementRef<HTMLElement>>('tabRow');

  // The documents panel, to open a page from the knowledge graph.
  private readonly documentsPanel = viewChild(CaseDocuments);

  // The memo panel. Its code is loaded a moment later, so it is undefined at first.
  private readonly memoPanel = viewChild<CaseMemo>('memoPanel');
  // True while agents work, so the "Credit memo" tab can show it from the other tabs.
  protected readonly memoWorking = computed(() => {
    const panel = this.memoPanel();
    if (panel === undefined) {
      return false;
    }
    return panel.working();
  });

  // Runs once, when the screen opens.
  constructor() {
    this.loadCases();
  }

  // Get one page of cases from the API and show it. "Try again" also calls this,
  // so it loads the same page again.
  // subscribe() waits for the answer: next runs if it worked, error runs if it failed.
  protected loadCases() {
    this.listState.set('loading');
    // Only the newest request counts: stop waiting for an older one that is still running.
    this.listRequest?.unsubscribe();
    // Ask for one case more than we show. If it comes back, there is an older page.
    this.listRequest = this.api.list(PAGE_SIZE + 1, this.offset()).subscribe({
      next: (cases) => {
        this.hasOlder.set(cases.length > PAGE_SIZE);
        this.cases.set(cases.slice(0, PAGE_SIZE));
        this.listState.set('ready');
        // Open the newest case, so the first screen shows results and not an empty page.
        if (this.selected() === undefined) {
          this.selected.set(cases[0]);
          // After "Try again" on a phone: fold the list away, so the case can be seen.
          this.listOpen.set(false);
        }
      },
      error: (error: unknown) => {
        this.listError.set(
          failedMessage('Cases could not be loaded.', error, 'Check that the API is running.'),
        );
        // We do not know what comes next, so "Older" must not skip ahead.
        this.hasOlder.set(false);
        this.listState.set('failed');
        // The error and "Try again" are in the list, which is folded away on a phone.
        this.listOpen.set(true);
      },
    });
  }

  // "Older": show the next page of cases.
  protected showOlder() {
    this.offset.set(this.offset() + PAGE_SIZE);
    this.loadCases();
  }

  // "Newer": go back one page, but never before the first one.
  protected showNewer() {
    // The page we leave is an older one. This keeps the buttons on the screen while it loads.
    this.hasOlder.set(true);
    const offset = this.offset() - PAGE_SIZE;
    if (offset < 0) {
      this.offset.set(0);
    } else {
      this.offset.set(offset);
    }
    this.loadCases();
  }

  // The user picked a case in the list. The open tab stays, so the same part of two
  // cases is easy to compare.
  protected openCase(chosen: CreditCase) {
    this.selected.set(chosen);
    // The code of the delete window may still be loading: it must not open for another case.
    this.caseToDelete.set(undefined);
    this.savedMessage.set('');
    this.listOpen.set(false);
  }

  // "New case": forget the message about the last one and open the window.
  protected startNewCase() {
    this.savedMessage.set('');
    this.caseToDelete.set(undefined);
    this.newCaseOpen.set(true);
  }

  // Runs when the "New case" window has saved a case.
  protected showCreated(created: CreditCase) {
    this.savedMessage.set(`Case created for ${created.company_name}.`);
    this.selected.set(created);
    this.listOpen.set(false);
    // A new case has no documents yet, and they are added on the first tab.
    this.tab.set('analysis');
    // Go back to the first page, where the new case is. Reload instead of adding the
    // row here, so the list always matches the database.
    this.offset.set(0);
    this.loadCases();
  }

  // "Delete case": forget the last message and ask first.
  protected startDelete(chosen: CreditCase) {
    this.savedMessage.set('');
    this.caseToDelete.set(chosen);
  }

  // The open case was deleted, or it may have been and nobody knows (an empty message).
  // Close it, and open the newest case of a fresh list.
  protected showGone(message: string) {
    this.savedMessage.set(message);
    this.selected.set(undefined);
    // Empty the list too, so the deleted case cannot be opened while the new list loads.
    this.cases.set([]);
    this.listOpen.set(false);
    this.tab.set('analysis');
    this.offset.set(0);
    this.loadCases();
    // The button that had the focus is gone. Move it to the message, so the keyboard goes on
    // from there and not from the start of the page.
    afterNextRender(() => this.statusLine().nativeElement.focus(), { injector: this.injector });
  }

  // "Reload the page", when the code of a part could not be downloaded.
  protected reloadPage() {
    location.reload();
  }

  // The user chose a page in the knowledge graph: its text is on the "Analysis" tab.
  protected showPage(page: PageChoice) {
    this.tab.set('analysis');
    this.documentsPanel()?.openPage(page.documentId, page.pageNumber);
  }

  // The left and right arrow keys move between the tabs, as in other programs.
  protected moveTab(step: 1 | -1) {
    let index = 0;
    for (let i = 0; i < this.tabs.length; i++) {
      if (this.tabs[i].id === this.tab()) {
        index = i;
      }
    }
    // After the last tab comes the first one again.
    const next = this.tabs[(index + step + this.tabs.length) % this.tabs.length];
    this.tab.set(next.id);
    this.tabRow()?.nativeElement.querySelector<HTMLElement>(`#tab-${next.id}`)?.focus();
  }
}
