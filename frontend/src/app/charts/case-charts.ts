// The charts at the top of the results: the amounts behind the ratios as bars.
// They are plain HTML and CSS, so no chart library has to be downloaded.

import { DecimalPipe } from '@angular/common';
import { Component, computed, input } from '@angular/core';
import { Chart, ChartBar, Ratio } from '../api/cases-api';
import { limitText, titleOf, valueText } from '../results/ratio-text';
import { barLengths, BarLengths, Piece } from './bar-lengths';

// One chart with everything the screen needs.
interface ChartView {
  chart: Chart;
  ratios: Ratio[];
  lengths: BarLengths;
}

// The colour of each part. The same thing has the same colour in every chart.
const COLOURS: Record<string, string> = {
  cash_available: 'has',
  current_assets: 'has',
  long_term_assets: 'has-soft',
  not_more_than_60_days_late: 'has',
  revenue: 'has',
  principal: 'owes',
  interest: 'owes-soft',
  debts_due_within_a_year: 'owes',
  debts_due_later: 'owes-soft',
  more_than_60_days_late: 'owes',
  new_loan_first_year: 'new',
  equity: 'left',
  net_profit: 'left',
};

@Component({
  imports: [DecimalPipe],
  selector: 'app-case-charts',
  styleUrl: './case-charts.css',
  templateUrl: './case-charts.html',
})
export class CaseCharts {
  readonly charts = input.required<Chart[]>();
  /** All ratios of the same results. Each chart picks its own from them. */
  readonly ratios = input.required<Ratio[]>();

  protected readonly views = computed(() => {
    const views: ChartView[] = [];
    for (const chart of this.charts()) {
      views.push({
        chart: chart,
        ratios: this.ratios().filter((ratio) => chart.ratios.includes(ratio.name)),
        lengths: barLengths(chart.bars),
      });
    }
    return views;
  });

  // These functions are shared with the Ratios table, so both write everything the same way.
  protected readonly title = titleOf;
  protected readonly value = valueText;
  protected readonly limit = limitText;

  protected colour(partName: string) {
    return COLOURS[partName] ?? 'has';
  }

  // More than nothing, but too small to see at its real length.
  protected isTiny(piece: Piece) {
    return piece.width > 0 && piece.width < 1.5;
  }

  // A bar with one part needs no list of parts: its name and total already say it all.
  protected hasParts(bar: ChartBar) {
    return bar.parts.length > 1;
  }

  // Whole amounts without decimals, all others with two: '880,000' and '188,018.16'.
  protected decimals(amount: string) {
    if (Number.isInteger(Number(amount))) {
      return '1.0-0';
    }
    return '1.2-2';
  }
}
