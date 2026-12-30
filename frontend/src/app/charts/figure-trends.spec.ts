// Tests for "Over the years". The amounts are made up; the change comes from the API.

import { TestBed } from '@angular/core/testing';
import { CaseTrends, FigureTrend, TrendChange, TrendPoint } from '../api/cases-api';
import {
  FigureTrends,
  SMALLEST_BAR,
  TALLEST_BAR,
  trendBarHeights,
  ZERO_BAR,
} from './figure-trends';

// One point read from page 1 of the 3-year sample.
function point(year: number, amount: string): TrendPoint {
  return {
    year: year,
    amount: amount,
    document_id: 'doc-1',
    filename: 'dubai-star-profit-and-loss-3-years.pdf',
    page_number: 1,
  };
}

// A figure with these amounts for 2023, 2024 and 2025 and this change.
function figure(name: string, amounts: string[], change: Partial<TrendChange>): FigureTrend {
  const points: TrendPoint[] = [];
  for (let index = 0; index < amounts.length; index++) {
    points.push(point(2023 + index, amounts[index]));
  }
  const base: TrendChange = {
    from_year: 2023,
    to_year: 2025,
    percent: '31.3',
    direction: 'up',
  };
  return {
    name: name,
    currency: 'AED',
    points: points,
    change: { ...base, ...change },
    skipped: [],
  };
}

const REVENUE = figure('revenue', ['3200000', '3800000', '4200000'], {});

// The answer of the API with nothing in it: a case with only one year.
const EMPTY: CaseTrends = {
  figures: [],
  skipped_figures: [],
  documents_processing: 0,
  documents_failed: 0,
};

function show(trends: CaseTrends): HTMLElement {
  const fixture = TestBed.createComponent(FigureTrends);
  fixture.componentRef.setInput('trends', trends);
  fixture.detectChanges();
  return fixture.nativeElement;
}

// The text of an element, with one space between the texts of its parts.
function textOf(element: Element | null) {
  return element!.textContent!.replace(/\s+/g, ' ').trim();
}

// The heights in pixels of the bars that reached the screen, in the order of the years.
function drawnHeights(page: HTMLElement) {
  const heights: number[] = [];
  for (const bar of page.querySelectorAll<HTMLElement>('.bar')) {
    heights.push(parseFloat(bar.style.height));
  }
  return heights;
}

// ---- The heights themselves ----

it('scales the bars to the largest amount, without its sign', () => {
  const heights = trendBarHeights(['50', '100', '-200']);
  expect(heights.bars[0]).toEqual({ height: TALLEST_BAR / 4, below: false, zero: false });
  expect(heights.bars[1]).toEqual({ height: TALLEST_BAR / 2, below: false, zero: false });
  expect(heights.bars[2]).toEqual({ height: TALLEST_BAR, below: true, zero: false });
  // Room above zero for the tallest bar above, room below for the tallest loss.
  expect(heights.above).toBe(TALLEST_BAR / 2);
  expect(heights.below).toBe(TALLEST_BAR);
});

it('gives every amount that is not zero at least 2 px, and a zero 1 px', () => {
  const heights = trendBarHeights(['1', '1000000', '-1', '0']);
  expect(SMALLEST_BAR).toBe(2);
  expect(ZERO_BAR).toBe(1);
  expect(heights.bars[0]).toEqual({ height: 2, below: false, zero: false });
  expect(heights.bars[2]).toEqual({ height: 2, below: true, zero: false });
  expect(heights.bars[3]).toEqual({ height: 1, below: false, zero: true });
  // An amount just big enough keeps its real height.
  expect(trendBarHeights(['3', '96']).bars[0].height).toBe(3);
});

it('draws only zeros as thin lines, with no room below zero', () => {
  const heights = trendBarHeights(['0', '0']);
  expect(heights.bars).toEqual([
    { height: 1, below: false, zero: true },
    { height: 1, below: false, zero: true },
  ]);
  expect(heights.above).toBe(1);
  expect(heights.below).toBe(0);
});

// ---- The screen ----

it('shows no block at all when both lists are empty', () => {
  const page = show(EMPTY);
  expect(page.querySelector('section')).toBeNull();
  expect(page.textContent!.trim()).toBe('');
});

it('draws one bar per year, oldest first, with its year, amount and the change', () => {
  const page = show({ ...EMPTY, figures: [REVENUE] });
  expect(textOf(page.querySelector('h2'))).toBe('Over the years');
  expect(textOf(page.querySelector('h3'))).toBe('Revenue');
  const years = page.querySelectorAll('.year');
  expect(Array.from(years).map((year) => year.textContent)).toEqual(['2023', '2024', '2025']);
  const amounts = page.querySelectorAll('.amount');
  expect(Array.from(amounts).map((amount) => amount.textContent)).toEqual([
    '3,200,000',
    '3,800,000',
    '4,200,000',
  ]);
  expect(textOf(page.querySelector('.change'))).toBe('Revenue: up 31.3% from 2023 to 2025');
  expect(textOf(page.querySelector('.about'))).toContain(
    'In AED. From dubai-star-profit-and-loss-3-years.pdf, page 1',
  );
  // The heights reach the screen: 4,200,000 is the full height.
  const heights = drawnHeights(page);
  expect(heights.length).toBe(3);
  expect(heights[2]).toBe(TALLEST_BAR);
  expect(heights[0]).toBeCloseTo((3200000 / 4200000) * TALLEST_BAR, 3);
});

it('draws a zero, a tiny and a negative amount so that each can be seen', () => {
  const mixed = figure('net_profit', ['0', '1', '-120000.5'], { percent: null, direction: 'down' });
  const page = show({ ...EMPTY, figures: [mixed] });

  const bars = page.querySelectorAll<HTMLElement>('.bar');
  expect(bars.length).toBe(3);
  // Zero: a 1 px line on the zero line (in the room above it).
  expect(bars[0].style.height).toBe('1px');
  expect(bars[0].classList).toContain('zero');
  expect(bars[0].parentElement!.classList).toContain('above');
  // Tiny: at least 2 px, above the zero line.
  expect(bars[1].style.height).toBe('2px');
  expect(bars[1].parentElement!.classList).toContain('above');
  // Negative: the full height, below the zero line, in the loss colour.
  expect(bars[2].style.height).toBe(`${TALLEST_BAR}px`);
  expect(bars[2].classList).toContain('negative');
  expect(bars[2].parentElement!.classList).toContain('below');
  // The rooms above and below zero have their heights on the screen too.
  const above = page.querySelector<HTMLElement>('.above')!;
  const below = page.querySelector<HTMLElement>('.below')!;
  expect(above.style.height).toBe('2px');
  expect(below.style.height).toBe(`${TALLEST_BAR}px`);
  // Amounts are formatted with up to two decimals.
  const amounts = page.querySelectorAll('.amount');
  expect(Array.from(amounts).map((amount) => amount.textContent)).toEqual(['0', '1', '-120,000.5']);
});

it('writes each kind of change in words', () => {
  const down = figure('revenue', ['4200000', '3200000'], { percent: '-23.8', direction: 'down' });
  const fromZero = figure('revenue', ['0', '5'], { percent: null, direction: 'up' });
  const flat = figure('revenue', ['5', '5'], { percent: '0.0', direction: 'flat' });
  const name = figure('net_profit', ['100', '200'], { percent: '100.0', direction: 'up' });

  const changes: string[] = [];
  for (const trend of [down, fromZero, flat, name]) {
    TestBed.resetTestingModule();
    const page = show({ ...EMPTY, figures: [trend] });
    changes.push(textOf(page.querySelector('.change')));
  }
  expect(changes).toEqual([
    'Revenue: down 23.8% from 2023 to 2025',
    'Revenue: up from 0 in 2023 to 2025',
    'Revenue: unchanged from 2023 to 2025',
    'Net profit: up 100.0% from 2023 to 2025',
  ]);
});

it('lists the skipped years under the chart, oldest first', () => {
  const trend: FigureTrend = {
    ...REVENUE,
    skipped: [{ year: 2022, problem: 'Different amounts in a.pdf page 1, b.pdf page 2.' }],
  };
  const page = show({ ...EMPTY, figures: [trend] });
  const article = page.querySelector('article')!;
  expect(textOf(article.querySelector('.skipped'))).toBe(
    '2022: Different amounts in a.pdf page 1, b.pdf page 2.',
  );
});

it('shows a block with only skipped figures, and a problem about all years without a year', () => {
  const page = show({
    ...EMPTY,
    skipped_figures: [
      {
        name: 'net_profit',
        skipped: [{ year: 2024, problem: 'Different amounts in a.pdf page 1, b.pdf page 2.' }],
      },
      {
        name: 'total_equity',
        skipped: [
          {
            year: null,
            problem: 'Years use different currencies, so they are not compared.',
          },
        ],
      },
    ],
  });
  expect(page.querySelector('section')).not.toBeNull();
  expect(page.querySelectorAll('.bar').length).toBe(0);
  const [profit, equity] = page.querySelectorAll('.skipped-figure');
  expect(textOf(profit.querySelector('h3'))).toBe('Net profit');
  expect(textOf(profit.querySelector('li'))).toBe(
    '2024: Different amounts in a.pdf page 1, b.pdf page 2.',
  );
  expect(textOf(equity.querySelector('h3'))).toBe('Total equity');
  expect(textOf(equity.querySelector('li'))).toBe(
    'Years use different currencies, so they are not compared.',
  );
});

it('says how many documents are still being read or failed, in singular or plural', () => {
  const one = show({ ...EMPTY, figures: [REVENUE], documents_processing: 1, documents_failed: 1 });
  expect(textOf(one.querySelector('.processing'))).toBe('1 document is still being read.');
  expect(textOf(one.querySelector('.failed'))).toBe('1 document failed.');

  TestBed.resetTestingModule();
  const two = show({ ...EMPTY, figures: [REVENUE], documents_processing: 2, documents_failed: 3 });
  expect(textOf(two.querySelector('.processing'))).toBe('2 documents are still being read.');
  expect(textOf(two.querySelector('.failed'))).toBe('3 documents failed.');

  TestBed.resetTestingModule();
  const none = show({ ...EMPTY, figures: [REVENUE] });
  expect(none.querySelector('.processing')).toBeNull();
  expect(none.querySelector('.failed')).toBeNull();
});

it('says that an entered figure is not in the chart, only when that figure is shown', () => {
  const fixture = TestBed.createComponent(FigureTrends);
  fixture.componentRef.setInput('trends', { ...EMPTY, figures: [REVENUE] });
  fixture.componentRef.setInput('entered', ['principal_due']);
  fixture.detectChanges();
  expect(fixture.nativeElement.querySelector('.entered')).toBeNull();
  fixture.componentRef.setInput('entered', ['principal_due', 'revenue']);
  fixture.detectChanges();
  expect(textOf(fixture.nativeElement.querySelector('.entered'))).toBe(
    'Only amounts printed in the documents are shown here, not the ones you entered: Revenue.',
  );
});
