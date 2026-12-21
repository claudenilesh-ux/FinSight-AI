// Shows the results of one case: the ratios, their limits and the figures used.

import { DecimalPipe } from '@angular/common';
import { httpResource } from '@angular/common/http';
import { Component, computed, input, output } from '@angular/core';
import { Analysis, CaseDocument, DocumentCheck, Figure, Period, Ratio } from '../api/cases-api';

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const FREQUENCY_WORDS = {
  annual: 'Year',
  half_year: 'Six months',
  quarterly: 'Quarter',
  monthly: 'Month',
};
const TYPE_WORDS = {
  financial_statement: 'Financial statement',
  balance_sheet: 'Balance sheet',
  debt_schedule: 'Debt schedule',
  receivables_ageing: 'Receivables ageing',
  credit_policy: 'Credit policy',
  analyst_notes: 'Analyst notes',
  unknown: 'Unknown',
};

@Component({
  imports: [DecimalPipe],
  selector: 'app-case-analysis',
  styleUrl: './case-analysis.css',
  templateUrl: './case-analysis.html',
})
export class CaseAnalysis {
  /** All documents of one case, at least one. A new list loads the results again. */
  readonly documents = input.required<CaseDocument[]>();
  // An output sends a message to the parent component. Here: "show me this figure's page".
  readonly showSource = output<Figure>();

  // The API does all the arithmetic. This component only shows the results.
  protected readonly analysis = httpResource<Analysis>(
    () => `/api/cases/${this.documents()[0].case_id}/analysis`,
  );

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

  /** 'total_current_assets' becomes 'Total current assets'. */
  protected title(name: string) {
    const words = name.replaceAll('_', ' ');
    const firstLetter = words[0].toUpperCase();
    const rest = words.slice(1);
    return firstLetter + rest;
  }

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

  // '1.89' becomes '1.89 times', and '7.50' becomes '7.50%'.
  protected withUnit(value: string, ratio: Ratio) {
    if (ratio.unit === 'percent') {
      return `${value}%`;
    }
    return `${value} times`;
  }

  // The limit as text, such as 'At least 1.25 times', or null if there is no limit.
  protected limit(ratio: Ratio) {
    if (ratio.minimum !== null) {
      return `At least ${this.withUnit(ratio.minimum, ratio)}`;
    }
    if (ratio.maximum !== null) {
      return `At most ${this.withUnit(ratio.maximum, ratio)}`;
    }
    return null;
  }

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
