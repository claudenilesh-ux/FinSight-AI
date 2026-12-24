// Shows the results of one case: the ratios, their limits and the figures used.

import { DecimalPipe, NgTemplateOutlet } from '@angular/common';
import { httpResource } from '@angular/common/http';
import { Component, computed, inject, input, linkedSignal, output, untracked } from '@angular/core';
import { rxResource } from '@angular/core/rxjs-interop';
import { firstValueFrom } from 'rxjs';
import {
  Analysis,
  CaseDocument,
  CaseTrends,
  CasesApi,
  DocumentCheck,
  Explanation,
  Figure,
  Period,
  Ratio,
} from '../api/cases-api';
import { failedMessage, tryAgainMessage } from '../api/try-again';
import { CaseCharts } from '../charts/case-charts';
import { FigureTrends } from '../charts/figure-trends';
import { limitText, titleOf, valueText } from './ratio-text';

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const FREQUENCY_WORDS = {
  annual: 'Year',
  half_year: 'Six months',
  quarterly: 'Quarter',
  monthly: 'Month',
};
// The fixed messages under a ratio when there is no explanation text.
const WITHHELD_MESSAGE =
  'The explanation was held back because it contained a number that is not in the results.';
const UNAVAILABLE_MESSAGE =
  'Explanations are not available right now. The results above do not depend on them.';
const FAILED_MESSAGE = 'Could not get an explanation. Please try again.';

// The message for a withheld explanation: the API's reason says which check it broke
// (a number not in the results, or a safety rule). The fixed message is only for an
// answer that gives no reason.
function withheldMessage(answer: Explanation) {
  if (answer.reason === null) {
    return WITHHELD_MESSAGE;
  }
  return answer.reason;
}

// What is shown under one ratio row after the user clicked "Explain".
interface ShownExplanation {
  /** The ratio it belongs to, such as 'current_ratio'. */
  ratio: string;
  /** The API's answer, or null when the request itself failed (404, 409, 500, network). */
  answer: Explanation | null;
  /** What to show when the request itself failed; '' when there is an answer. */
  failure: string;
}

const TYPE_WORDS = {
  financial_statement: 'Financial statement',
  balance_sheet: 'Balance sheet',
  debt_schedule: 'Debt schedule',
  receivables_ageing: 'Receivables ageing',
  credit_policy: 'Credit policy',
  analyst_notes: 'Analyst notes',
  unknown: 'Unknown',
};

// One word for where a document is: still being read, ready, or failed.
// 'queued' and 'processing' give the same word, because neither changes the results.
function stage(document: CaseDocument) {
  if (document.status === 'ready' || document.status === 'failed') {
    return document.status;
  }
  return 'unfinished';
}

@Component({
  imports: [CaseCharts, DecimalPipe, FigureTrends, NgTemplateOutlet],
  selector: 'app-case-analysis',
  styleUrl: './case-analysis.css',
  templateUrl: './case-analysis.html',
})
export class CaseAnalysis {
  /** All documents of one case, at least one. The list is fetched again every 2 s while
   *  a document is being read, so a new list alone does not load the results again. */
  readonly documents = input.required<CaseDocument[]>();
  // An output sends a message to the parent component. Here: "show me this figure's page".
  readonly showSource = output<Figure>();

  private readonly api = inject(CasesApi);

  // The documents in one line of text, such as 'case-1 doc-1:ready doc-2:unfinished'.
  // It changes only when a document is added, deleted, or becomes ready or failed.
  // A computed() tells the code that uses it only when its value really changes, so a poll
  // that brings the same list does not load the results again.
  private readonly documentsKey = computed(() => {
    const documents = this.documents();
    const parts: string[] = [documents[0].case_id];
    for (const document of documents) {
      parts.push(`${document.id}:${stage(document)}`);
    }
    return parts.join(' ');
  });

  // The API does all the arithmetic. This component only shows the results.
  // They load again whenever documentsKey changes.
  protected readonly analysis = httpResource<Analysis>(() => {
    this.documentsKey(); // Reading the key here makes the results load again when it changes.
    // untracked() reads the list without watching it, so a new list alone loads nothing.
    // The case id is in the key too, so another case still loads its own results.
    const caseId = untracked(() => this.documents()[0].case_id);
    return `/api/cases/${caseId}/analysis`;
  });
  // What to show when the results could not be loaded.
  protected readonly analysisError = computed(() =>
    failedMessage('The figures and ratios could not be loaded.', this.analysis.error(), ''),
  );

  // How each figure moved over the years (spec 13a). Like the results, it loads again
  // whenever documentsKey changes, so it always follows the document list it was given.
  protected readonly trends = rxResource<CaseTrends, string>({
    params: () => this.documentsKey(),
    stream: () => {
      const caseId = untracked(() => this.documents()[0].case_id);
      return this.api.getCaseTrends(caseId);
    },
  });
  // What to show when the trends could not be loaded.
  protected readonly trendsError = computed(() =>
    failedMessage('Trends could not be loaded.', this.trends.error(), ''),
  );

  // A linkedSignal goes back to its start value when its "source" changes.
  // When the results load again (another case, an upload, a delete, or a document that
  // became ready or failed), both of these are emptied: no old explanation stays next to
  // new numbers. A poll that changes nothing keeps them.

  // The ratio being explained right now, or null. Only one runs at a time.
  protected readonly explaining = linkedSignal<string, string | null>({
    source: this.documentsKey,
    computation: () => null,
  });
  // The explanation shown under its row, or null when there is none.
  protected readonly shown = linkedSignal<string, ShownExplanation | null>({
    source: this.documentsKey,
    computation: () => null,
  });

  // The note about documents that are still being read, or '' when there are none.
  protected readonly processingNote = computed(() => {
    if (!this.analysis.hasValue()) {
      return '';
    }
    const count = this.analysis.value().documents_processing;
    if (count === 0) {
      return '';
    }
    if (count === 1) {
      return '1 document still processing. Its figures are not included yet.';
    }
    return `${count} documents still processing. Their figures are not included yet.`;
  });

  // The note about documents that failed, or '' when there are none.
  // Without it, the ratios would look as if the file was never uploaded.
  protected readonly failedNote = computed(() => {
    if (!this.analysis.hasValue()) {
      return '';
    }
    const count = this.analysis.value().documents_failed;
    if (count === 0) {
      return '';
    }
    if (count === 1) {
      return '1 document could not be processed and is not included.';
    }
    return `${count} documents could not be processed and are not included.`;
  });

  // Runs when the user clicks "Explain" on a ratio row.
  protected async explain(ratio: Ratio) {
    // The buttons are disabled while one runs. This is a second guard.
    if (this.explaining() !== null) {
      return;
    }
    // Clear the old explanation first, so an old message never stays after a new click.
    this.shown.set(null);
    this.explaining.set(ratio.name);

    // Remember the documents now: if the results load again while we wait, the answer is old.
    const key = this.documentsKey();
    const caseId = this.documents()[0].case_id;
    let answer: Explanation | null = null;
    let failure = '';
    try {
      // "await" waits here until the API has answered (up to a minute).
      answer = await firstValueFrom(this.api.explain(caseId, ratio.name));
    } catch (error) {
      // 503: the API's own sentence. 404, 409, 500 or no network: a general message.
      failure = tryAgainMessage(error) ?? FAILED_MESSAGE;
    }

    // The results were loaded again in the meantime: show nothing about the old ones.
    if (this.documentsKey() !== key) {
      return;
    }
    this.explaining.set(null);
    this.shown.set({ ratio: ratio.name, answer, failure });
  }

  // The explanation for one ratio, or null if this row has none to show.
  protected shownFor(ratio: Ratio) {
    const shown = this.shown();
    if (shown === null || shown.ratio !== ratio.name) {
      return null;
    }
    return shown;
  }

  // The message to show when there is no explanation text, or null when there is text.
  protected messageFor(shown: ShownExplanation) {
    if (shown.answer === null) {
      return shown.failure;
    }
    if (shown.answer.status === 'ok') {
      return null;
    }
    if (shown.answer.status === 'withheld') {
      return withheldMessage(shown.answer);
    }
    return UNAVAILABLE_MESSAGE;
  }

  // The sources in one line, such as '1-balance-sheet.pdf, page 1, notes.pdf, page 3'.
  protected sourcesText(answer: Explanation) {
    const parts: string[] = [];
    for (const source of answer.sources) {
      parts.push(`${source.filename}, page ${source.page_number}`);
    }
    return parts.join(', ');
  }

  // The name a screen reader reads for a row's button, such as 'Explain Current ratio'.
  protected explainLabel(ratio: Ratio) {
    if (this.explaining() === ratio.name) {
      return `Explaining ${this.title(ratio.name)}`;
    }
    return `Explain ${this.title(ratio.name)}`;
  }

  /** '2025-12-31' becomes '31 Dec 2025'. */
  private date(value: string) {
    const [year, month, day] = value.split('-');
    return `${Number(day)} ${MONTHS[Number(month) - 1]} ${year}`;
  }

  // The period of a figure in words, such as 'Year ended 31 Dec 2025' or 'As at 31 Dec 2025'.
  protected periodText(period: Period | null) {
    if (period === null) {
      return 'Not stated';
    }
    if (period.measurement === 'point_in_time' && period.end !== null) {
      return `As at ${this.date(period.end)}`;
    }
    if (period.frequency !== null && period.end !== null) {
      return `${FREQUENCY_WORDS[period.frequency]} ended ${this.date(period.end)}`;
    }
    if (period.frequency !== null && period.financial_year !== null) {
      return `${FREQUENCY_WORDS[period.frequency]}, ${period.financial_year}`;
    }
    return 'Not clear';
  }

  protected typeText(check: DocumentCheck) {
    return TYPE_WORDS[check.document_type];
  }

  // Shared with the charts, so both write everything the same way.
  protected readonly title = titleOf;
  protected readonly withUnit = valueText;
  protected readonly limit = limitText;

  // The main finding in one sentence. It counts results and never suggests a decision.
  // computed() works it out again whenever the results change.
  protected readonly summary = computed(() => {
    if (!this.analysis.hasValue()) {
      return '';
    }
    const ratios = this.analysis.value().ratios;

    // Put each ratio in the right group.
    let withinLimit = 0;
    let notCalculated = 0;
    const outsideLimit: string[] = [];
    for (const ratio of ratios) {
      if (ratio.value === null) {
        notCalculated++;
      } else if (ratio.needs_review === true) {
        outsideLimit.push(this.title(ratio.name));
      } else if (ratio.needs_review === false) {
        withinLimit++;
      }
      // Otherwise needs_review is null: this ratio has no limit, so we do not count it.
    }

    const sentences: string[] = [];
    if (outsideLimit.length > 0) {
      sentences.push(`Outside the sample limit: ${outsideLimit.join(', ')}.`);
    } else if (withinLimit > 0) {
      sentences.push(`Within the sample limit: ${withinLimit} of ${withinLimit} checked ratios.`);
    }
    if (notCalculated > 0) {
      sentences.push(`Not calculated: ${notCalculated} of ${ratios.length} ratios.`);
    }
    return sentences.join(' ');
  });

  // Where to draw the dot in the small chart: 0 is the left end and 100 is the right end.
  // The limit is always in the middle, at 50, and better results are further right.
  // Returns null if there is nothing to draw.
  protected position(ratio: Ratio) {
    if (ratio.value === null) {
      return null;
    }

    let position: number;
    if (ratio.minimum !== null) {
      // Higher is better. A result equal to the limit gives exactly 50.
      position = (Number(ratio.value) / Number(ratio.minimum)) * 50;
    } else if (ratio.maximum !== null) {
      // Lower is better, so we count from the right end.
      position = 100 - (Number(ratio.value) / Number(ratio.maximum)) * 50;
    } else {
      return null;
    }

    // Stay between 3 and 97, so the dot is never cut off at the ends.
    if (position < 3) return 3;
    if (position > 97) return 97;
    return position;
  }
}
