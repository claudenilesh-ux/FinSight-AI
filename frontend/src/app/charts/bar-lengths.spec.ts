// Tests for the positions of the bars. The expected percentages were worked out by hand.

import { ChartBar } from '../api/cases-api';
import { barLengths } from './bar-lengths';

// One bar with these amounts as its parts.
function bar(...amounts: string[]): ChartBar {
  const parts = amounts.map((amount, index) => ({ name: `part-${index}`, amount: amount }));
  return { name: 'bar', total: '0', parts: parts };
}

// The left end and the width of each piece of one bar, without tiny rounding differences.
function places(bars: ChartBar[], row: number) {
  return barLengths(bars).bars[row].map((piece) => [
    Number(piece.left.toFixed(3)),
    Number(piece.width.toFixed(3)),
  ]);
}

it('draws all bars on one scale that starts at zero', () => {
  const bars = [bar('320'), bar('300', '100')];
  expect(barLengths(bars).zero).toBe(0);
  expect(places(bars, 0)).toEqual([[0, 80]]);
  // The second part starts where the first one ends.
  expect(places(bars, 1)).toEqual([
    [0, 75],
    [75, 25],
  ]);
});

it('draws an amount below zero to the left of the zero line', () => {
  const bars = [bar('300'), bar('-100')];
  expect(barLengths(bars).zero).toBe(25);
  expect(places(bars, 0)).toEqual([[25, 75]]);
  expect(places(bars, 1)).toEqual([[0, 25]]);
});

it('keeps negative equity and the debts of one bar inside the chart', () => {
  // The bar reaches 1,700 above zero and 200 below it: 1,900 in all.
  const bars = [bar('1500'), bar('800', '900', '-200')];
  expect(barLengths(bars).zero).toBeCloseTo((200 / 1900) * 100);
  const [, later, equity] = places(bars, 1);
  expect(later[0] + later[1]).toBeCloseTo(100);
  expect(equity).toEqual([0, Number(((200 / 1900) * 100).toFixed(3))]);
});

it('draws nothing for amounts of zero', () => {
  expect(places([bar('0'), bar('0', '0')], 1)).toEqual([
    [0, 0],
    [0, 0],
  ]);
  expect(barLengths([])).toEqual({ zero: 0, bars: [] });
});
