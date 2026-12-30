// The "Knowledge graph" panel of one case (spec ui-02): which figures, pages and files each
// ratio comes from. Click a box to follow its links.
//
// The API builds the graph (spec 13b). graph-layout.ts places the boxes and lines.
// File names were typed by people, so everything is shown as plain text ({{ }}), never as HTML.

import {
  Component,
  computed,
  DestroyRef,
  effect,
  ElementRef,
  inject,
  input,
  output,
  signal,
  untracked,
} from '@angular/core';
import { Subscription } from 'rxjs';
import { CaseGraph, CasesApi, CreditCase, PageNode } from '../api/cases-api';
import { failedMessage } from '../api/try-again';
import { failedText, processingText } from '../results/document-notes';
import {
  columnsOf,
  curveOf,
  GraphBox,
  GraphColumn,
  GraphLine,
  heightOf,
  limitOf,
  linesOf,
  linkedTo,
  linksOf,
} from './graph-layout';

export const LOAD_ERROR = 'The knowledge graph could not be loaded.';
export const EMPTY_TEXT =
  'No documents to show yet. Upload financial statements on the Analysis tab.';
export const READING_TEXT = 'The documents are still being read. The graph appears after that.';

// The page the user wants to read.
export interface PageChoice {
  documentId: string;
  pageNumber: number;
}

// One line of the panel under the picture.
interface LinkedRow {
  box: GraphBox;
  /** The page a figure was found on, such as '1-balance-sheet.pdf, page 1', or ''. */
  place: string;
}

// The linked boxes of one column.
interface LinkedGroup {
  title: string;
  rows: LinkedRow[];
}

@Component({
  selector: 'app-case-graph',
  styleUrl: './case-graph.css',
  templateUrl: './case-graph.html',
})
export class CaseGraphPanel {
  private readonly api = inject(CasesApi);
  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);

  // The open case, from the parent.
  readonly case = input.required<CreditCase>();
  // True while the "Knowledge graph" tab is open. The graph loads each time it opens.
  readonly active = input(false);
  // Tells the parent which page to open.
  readonly showPage = output<PageChoice>();

  // 'idle' until the tab is first opened.
  protected readonly state = signal<'idle' | 'loading' | 'ready' | 'failed'>('idle');
  protected readonly graph = signal<CaseGraph | null>(null);
  protected readonly error = signal('');
  // The id of the box the user clicked, or null for none.
  protected readonly chosenId = signal<string | null>(null);
  // The request that is running, if any.
  private request: Subscription | undefined;

  // The boxes and lines of the picture.
  protected readonly columns = computed<GraphColumn[]>(() => {
    const graph = this.graph();
    if (graph === null) {
      return [];
    }
    return columnsOf(graph);
  });
  private readonly links = computed(() => {
    const graph = this.graph();
    if (graph === null) {
      return [];
    }
    return linksOf(graph);
  });
  protected readonly height = computed(() => heightOf(this.columns()));
  private readonly lines = computed(() => linesOf(this.columns(), this.links(), this.height()));

  // The chosen box and everything linked to it. Empty when nothing is chosen.
  protected readonly linked = computed(() => {
    const id = this.chosenId();
    if (id === null) {
      return new Set<string>();
    }
    return linkedTo(id, this.links());
  });

  protected readonly chosen = computed(() => {
    for (const column of this.columns()) {
      for (const box of column.boxes) {
        if (box.id === this.chosenId()) {
          return box;
        }
      }
    }
    return undefined;
  });

  // The linked boxes in words, one group per column.
  protected readonly groups = computed(() => {
    const groups: LinkedGroup[] = [];
    for (const column of this.columns()) {
      const rows: LinkedRow[] = [];
      for (const box of column.boxes) {
        // The chosen box is the title above. Only a page is listed again, to open it.
        const isTitle = box.id === this.chosenId() && box.node.kind !== 'page';
        if (this.linked().has(box.id) && !isTitle) {
          rows.push({ box, place: this.placeOf(box) });
        }
      }
      if (rows.length > 0) {
        groups.push({ title: column.title, rows });
      }
    }
    return groups;
  });

  // The notes about documents that are not in the graph.
  protected readonly processingNote = computed(() =>
    processingText(this.graph()?.documents_processing ?? 0),
  );
  protected readonly failedNote = computed(() => failedText(this.graph()?.documents_failed ?? 0));

  // The text in place of the picture when no document is in the graph, or ''.
  protected readonly emptyText = computed(() => {
    const graph = this.graph();
    if (graph === null) {
      return '';
    }
    for (const node of graph.nodes) {
      if (node.kind === 'document') {
        return '';
      }
    }
    if (graph.documents_processing > 0) {
      return READING_TEXT;
    }
    return EMPTY_TEXT;
  });

  protected readonly curve = curveOf;

  constructor() {
    // The case was deleted: stop waiting for an answer about it (spec 19).
    inject(DestroyRef).onDestroy(() => this.request?.unsubscribe());

    // Load the graph when the tab opens, and when another case is chosen while it is open.
    // When the tab is closed, stop waiting for an answer.
    effect(() => {
      this.case();
      const open = this.active();
      untracked(() => {
        if (open) {
          this.reload();
        } else {
          this.request?.unsubscribe();
        }
      });
    });
  }

  // Forget the old graph and load it again. "Try again" and "Load again" also call this.
  protected reload() {
    const caseId = this.case().id;
    // Only the newest request counts: a late answer for another case is never shown.
    this.request?.unsubscribe();
    this.graph.set(null);
    this.chosenId.set(null);
    this.error.set('');
    this.state.set('loading');
    this.request = this.api.getCaseGraph(caseId).subscribe({
      next: (graph) => {
        this.graph.set(graph);
        this.state.set('ready');
      },
      error: (error: unknown) => {
        this.error.set(failedMessage(LOAD_ERROR, error, ''));
        this.state.set('failed');
      },
    });
  }

  // A click on a box chooses it. A second click shows everything again.
  protected choose(box: GraphBox, button: HTMLElement) {
    if (this.chosenId() === box.id) {
      this.chosenId.set(null);
      return;
    }
    this.chosenId.set(box.id);
    // On a phone the other boxes disappear, so keep the chosen one on the screen.
    // The ?. is for the tests, whose browser cannot scroll.
    setTimeout(() => button.scrollIntoView?.({ block: 'nearest' }));
  }

  // "Show everything". This button goes away, so the focus moves to the box that was chosen.
  protected showEverything() {
    const id = this.chosenId();
    this.chosenId.set(null);
    this.host.nativeElement.querySelector<HTMLElement>(`[data-box="${id}"]`)?.focus();
  }

  protected openPage(page: PageNode) {
    this.showPage.emit({ documentId: page.document_id, pageNumber: page.page_number });
  }

  protected linesIn(gap: number) {
    const lines: GraphLine[] = [];
    for (const line of this.lines()) {
      if (line.gap === gap) {
        lines.push(line);
      }
    }
    return lines;
  }

  // A line stays clear when both of its ends are linked to the chosen box.
  protected isLineLinked(line: GraphLine) {
    return this.linked().has(line.from) && this.linked().has(line.to);
  }

  protected hasLinked(column: GraphColumn) {
    for (const box of column.boxes) {
      if (this.linked().has(box.id)) {
        return true;
      }
    }
    return false;
  }

  protected limit(box: GraphBox) {
    return limitOf(box.node);
  }

  // Why a figure or a ratio has no value, in the API's own words, or null.
  protected problemOf(box: GraphBox) {
    if (box.node.kind === 'figure' || box.node.kind === 'ratio') {
      return box.node.problem;
    }
    return null;
  }

  // The page a figure was found on. '' for every other box, and for a figure without a page.
  private placeOf(box: GraphBox) {
    if (box.node.kind !== 'figure') {
      return '';
    }
    for (const link of this.links()) {
      if (link.from !== box.id) {
        continue;
      }
      for (const node of this.graph()?.nodes ?? []) {
        if (node.id === link.to && node.kind === 'page') {
          return `${node.filename}, page ${node.page_number}`;
        }
      }
    }
    return '';
  }
}
