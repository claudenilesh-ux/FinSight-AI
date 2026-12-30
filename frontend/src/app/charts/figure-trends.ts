// "Over the years": one small bar chart per figure, one bar per year, oldest year on the left.
// The amounts and the change come from the API (Python). Here they only become heights in
// pixels and words. Plain HTML and CSS, like the other charts: no chart library.

import { DecimalPipe } from '@angular/common';
import { Component, computed, input } from '@angular/core';
import { CaseTrends, FigureTrend, SkippedYear, TrendPoint } from '../api/cases-api';
import { titleOf } from '../results/ratio-text';

/** The height in pixels of the bar with the largest amount (above or below zero). */
export const TALLEST_BAR = 96;
/** Every amount that is not zero gets at least this height, so it stays visible. */
export const SMALLEST_BAR = 2;
/** A zero amount is drawn as a thin line on the zero line. */
export const ZERO_BAR = 1;

// One bar: its height in pixels and whether it hangs below the zero line.
export interface TrendBar {
  height: number;
  below: boolean;
  /** True for an amount of exactly 0: a thin line on the zero line. */
  zero: boolean;
}

// The bars of one chart, and how much room they need above and below the zero line.
export interface TrendHeights {
  bars: TrendBar[];
  /** Pixels above the zero line: the tallest bar that is zero or more. */
  above: number;
  /** Pixels below the zero line: the tallest bar below zero, or 0 when there is none. */
  below: number;
}

// The height of one bar. The largest amount of the chart gets the full height.
function barHeight(amount: number, largest: number) {
  if (amount === 0) {
    return ZERO_BAR;
  }
  const height = (Math.abs(amount) / largest) * TALLEST_BAR;
  if (height < SMALLEST_BAR) {
    return SMALLEST_BAR;
  }
  return height;
}

/** The heights of the bars of one figure, in the order of the amounts. */
export function trendBarHeights(amounts: string[]): TrendHeights {
  // The scale: the largest amount without its sign.
  let largest = 0;
  for (const amount of amounts) {
    const size = Math.abs(Number(amount));
    if (size > largest) {
      largest = size;
    }
  }

  const bars: TrendBar[] = [];
  let above = 0;
  let below = 0;
  for (const amount of amounts) {
    const value = Number(amount);
    const height = barHeight(value, largest);
    const isBelow = value < 0;
    bars.push({ height: height, below: isBelow, zero: value === 0 });
    if (isBelow) {
      below = Math.max(below, height);
    } else {
      above = Math.max(above, height);
    }
  }
  return { bars: bars, above: above, below: below };
}

/** The change in words, such as 'Revenue: up 31.3% from 2023 to 2025'. */
export function changeText(figure: FigureTrend) {
  const name = titleOf(figure.name);
  const change = figure.change;
  const years = `${change.from_year} to ${change.to_year}`;
  if (change.direction === 'flat') {
    return `${name}: unchanged from ${years}`;
  }
  // The oldest amount was 0, so there is no percentage.
  if (change.percent === null) {
    return `${name}: ${change.direction} from 0 in ${years}`;
  }
  // The word "down" already says it went down, so the "-" is left out.
  let percent = change.percent;
  if (percent.startsWith('-')) {
    percent = percent.slice(1);
  }
  return `${name}: ${change.direction} ${percent}% from ${years}`;
}

/** A year that is not drawn: '2024: <problem>', or only the problem when it is about all years. */
export function skippedText(skipped: SkippedYear) {
  if (skipped.year === null) {
    return skipped.problem;
  }
  return `${skipped.year}: ${skipped.problem}`;
}

// The note about documents still being read, or '' when there are none.
function processingText(count: number) {
  if (count === 0) {
    return '';
  }
  if (count === 1) {
    return '1 document is still being read.';
  }
  return `${count} documents are still being read.`;
}

// The note about documents that failed, or '' when there are none.
function failedText(count: number) {
  if (count === 0) {
    return '';
  }
  if (count === 1) {
    return '1 document failed.';
  }
  return `${count} documents failed.`;
}

// One chart with everything the screen needs.
interface TrendView {
  figure: FigureTrend;
  heights: TrendHeights;
  change: string;
  sources: string;
}

// The pages the points were read from, each page once: 'a.pdf, page 1; b.pdf, page 2'.
function sourcesText(points: TrendPoint[]) {
  const seen: string[] = [];
  for (const point of points) {
    const source = `${point.filename}, page ${point.page_number}`;
    if (!seen.includes(source)) {
      seen.push(source);
    }
  }
  return seen.join('; ');
}

@Component({
  imports: [DecimalPipe],
  selector: 'app-figure-trends',
  styleUrl: './figure-trends.css',
  templateUrl: './figure-trends.html',
})
export class FigureTrends {
  readonly trends = input.required<CaseTrends>();
  /** The names of the figures the analyst entered by hand. They are not in the trends. */
  readonly entered = input<string[]>([]);

  // The block is shown only when there is something to show: no empty frame.
  protected readonly hasContent = computed(() => {
    const trends = this.trends();
    return trends.figures.length > 0 || trends.skipped_figures.length > 0;
  });

  protected readonly views = computed(() => {
    const views: TrendView[] = [];
    for (const figure of this.trends().figures) {
      const amounts: string[] = [];
      for (const point of figure.points) {
        amounts.push(point.amount);
      }
      views.push({
        figure: figure,
        heights: trendBarHeights(amounts),
        change: changeText(figure),
        sources: sourcesText(figure.points),
      });
    }
    return views;
  });

  // Which of the figures shown here were entered by hand, so nobody expects to see them.
  protected readonly enteredNote = computed(() => {
    const names: string[] = [];
    for (const figure of this.trends().figures) {
      if (this.entered().includes(figure.name)) {
        names.push(titleOf(figure.name));
      }
    }
    if (names.length === 0) {
      return '';
    }
    return `Only amounts printed in the documents are shown here, not the ones you entered: ${names.join(', ')}.`;
  });
  protected readonly processingNote = computed(() =>
    processingText(this.trends().documents_processing),
  );
  protected readonly failedNote = computed(() => failedText(this.trends().documents_failed));

  protected readonly title = titleOf;
  protected readonly skipped = skippedText;
}
