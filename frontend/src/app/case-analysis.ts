// Shows the results of one case: the ratios, their limits and the figures used.

import { DecimalPipe } from '@angular/common';
import { httpResource } from '@angular/common/http';
import { Component, computed, input, output } from '@angular/core';
import { Analysis, CaseDocument, Figure, Ratio } from './cases-api';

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

  /** 'total_current_assets' becomes 'Total current assets'. */
  protected title(name: string) {
    const words = name.replaceAll('_', ' ');
    return words[0].toUpperCase() + words.slice(1);
  }

  /** The main finding in one sentence. It counts results and never suggests a decision. */
  protected readonly summary = computed(() => {
    const ratios = this.analysis.hasValue() ? this.analysis.value().ratios : [];
    // checked: ratios that have a limit. review: the ones outside their limit.
    const checked = ratios.filter((ratio) => ratio.needs_review !== null);
    const review = checked.filter((ratio) => ratio.needs_review);
    const failed = ratios.filter((ratio) => ratio.value === null).length;
    const parts = [];
    if (review.length) {
      const names = review.map((ratio) => this.title(ratio.name)).join(', ');
      parts.push(`Outside the sample limit: ${names}.`);
    } else if (checked.length) {
      parts.push(`Within the sample limit: ${checked.length} of ${checked.length} checked ratios.`);
    }
    if (failed) parts.push(`Not calculated: ${failed} of ${ratios.length} ratios.`);
    return parts.join(' ');
  });

  // '1.89' becomes '1.89 times', and '7.50' becomes '7.50%'.
  protected withUnit(value: string, ratio: Ratio) {
    return value + (ratio.unit === 'percent' ? '%' : ' times');
  }

  // The limit as text, such as 'At least 1.25 times'. Empty if there is no limit.
  protected limit(ratio: Ratio) {
    if (ratio.minimum !== null) return `At least ${this.withUnit(ratio.minimum, ratio)}`;
    if (ratio.maximum !== null) return `At most ${this.withUnit(ratio.maximum, ratio)}`;
    return null;
  }

  /**
   * Where to draw a result, in percent, or null if there is no limit. The limit is always at 50
   * and better results are to the right, so a maximum is mirrored.
   */
  protected position(ratio: Ratio) {
    const limit = ratio.minimum ?? ratio.maximum;
    if (limit === null || ratio.value === null) return null;
    const share = (Number(ratio.value) / Number(limit)) * 50;
    // Kept off the very ends, so the marker is never cut off.
    return Math.min(97, Math.max(3, ratio.minimum !== null ? share : 100 - share));
  }
}
