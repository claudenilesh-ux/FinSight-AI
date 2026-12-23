// Turns the amounts of a chart into positions on the screen. The amounts themselves come
// from the API; here they only become percentages of the width.

import { ChartBar } from '../api/cases-api';

// One coloured piece of a bar. left and width are percentages of the whole width.
export interface Piece {
  name: string;
  left: number;
  width: number;
  /** For an amount below zero: where it ends, counted from the right. Otherwise null. */
  right: number | null;
}

// Where zero is, and the pieces of every bar in the order of the bars.
export interface BarLengths {
  zero: number;
  bars: Piece[][];
}

// How far one bar reaches to the left (below zero) and to the right (above zero).
function reach(bar: ChartBar) {
  let below = 0;
  let above = 0;
  for (const part of bar.parts) {
    const amount = Number(part.amount);
    if (amount < 0) {
      below -= amount;
    } else {
      above += amount;
    }
  }
  return { below, above };
}

// All bars of one chart share one scale and one zero line, so their lengths can be compared.
export function barLengths(bars: ChartBar[]): BarLengths {
  // The scale must fit the longest bar on each side of zero.
  let below = 0;
  let above = 0;
  for (const bar of bars) {
    const sides = reach(bar);
    below = Math.max(below, sides.below);
    above = Math.max(above, sides.above);
  }
  // With only zeros there is nothing to draw. 1 prevents a division by zero.
  const whole = below + above || 1;

  const result: Piece[][] = [];
  for (const bar of bars) {
    // The next positive piece starts at "right", the next negative one ends at "left".
    let right = below;
    let left = below;
    const pieces: Piece[] = [];
    for (const part of bar.parts) {
      const size = Math.abs(Number(part.amount));
      let start = right;
      let fromRight: number | null = null;
      if (Number(part.amount) < 0) {
        left -= size;
        start = left;
        fromRight = 100 - ((left + size) / whole) * 100;
      } else {
        right += size;
      }
      pieces.push({
        name: part.name,
        left: (start / whole) * 100,
        width: (size / whole) * 100,
        right: fromRight,
      });
    }
    result.push(pieces);
  }
  return { zero: (below / whole) * 100, bars: result };
}
