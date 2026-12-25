// How names, values and limits are written. The Ratios table, the charts and
// the knowledge graph share it.

import { Ratio } from '../api/cases-api';

// The parts of a ratio these functions need. A ratio of the knowledge graph has them too.
type RatioUnit = Pick<Ratio, 'unit'>;
type RatioLimits = Pick<Ratio, 'unit' | 'minimum' | 'maximum'>;

/** 'total_current_assets' becomes 'Total current assets'. */
export function titleOf(name: string) {
  const words = name.replaceAll('_', ' ');
  const firstLetter = words[0].toUpperCase();
  const rest = words.slice(1);
  return firstLetter + rest;
}

/** '1.89' becomes '1.89 times', and '7.50' becomes '7.50%'. */
export function valueText(value: string, ratio: RatioUnit) {
  if (ratio.unit === 'percent') {
    return `${value}%`;
  }
  return `${value} times`;
}

/** The limit as text, such as 'At least 1.25 times', or null if there is no limit. */
export function limitText(ratio: RatioLimits) {
  if (ratio.minimum !== null) {
    return `At least ${valueText(ratio.minimum, ratio)}`;
  }
  if (ratio.maximum !== null) {
    return `At most ${valueText(ratio.maximum, ratio)}`;
  }
  return null;
}
