// Tests for the charts. The amounts are made up.

import { TestBed } from '@angular/core/testing';
import { Chart, Ratio } from '../api/cases-api';
import { CaseCharts } from './case-charts';

const COVERAGE: Ratio = {
  name: 'debt_service_coverage',
  question: 'Can it pay its loan payments?',
  formula: 'A ÷ B',
  unit: 'times',
  value: '0.80',
  problem: null,
  minimum: '1.25',
  maximum: null,
  needs_review: true,
  entered_figures: [],
};

const CASH: Chart = {
  name: 'cash_and_loan_payments',
  question: 'Does its cash cover its loan payments?',
  ratios: ['debt_service_coverage'],
  currency: 'AED',
  period: 'Year ended 31 December 2025',
  bars: [
    {
      name: 'cash_available',
      total: '320000.00',
      parts: [{ name: 'cash_available', amount: '320000.00' }],
    },
    {
      name: 'payments_now',
      total: '400000.50',
      parts: [
        { name: 'principal', amount: '320000' },
        { name: 'interest', amount: '80000.50' },
      ],
    },
  ],
  problem: null,
  note: null,
};

function show(chart: Chart, ratio: Ratio): HTMLElement {
  const fixture = TestBed.createComponent(CaseCharts);
  fixture.componentRef.setInput('charts', [chart]);
  // The second ratio belongs to another chart and must not be shown.
  fixture.componentRef.setInput('ratios', [ratio, { ...COVERAGE, name: 'current_ratio' }]);
  fixture.detectChanges();
  return fixture.nativeElement;
}

// The text of an element, with one space between the texts of its parts.
function textOf(element: Element | null) {
  return element!.innerHTML
    .replace(/<[^>]*>/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

it('writes every amount as text and hides the picture from screen readers', () => {
  const page = show(CASH, COVERAGE);
  expect(textOf(page.querySelector('.chart > .about'))).toBe('Year ended 31 December 2025, in AED');
  const [cash, payments] = page.querySelectorAll('.bars > li');
  expect(textOf(cash)).toBe('Cash available 320,000');
  expect(textOf(payments)).toContain('400,000.50');
  const parts = Array.from(payments.querySelectorAll('.parts li')).map(textOf);
  expect(parts).toEqual(['Principal 320,000', 'Interest 80,000.50']);
  // A bar with one part needs no list of parts.
  expect(cash.querySelector('.parts')).toBeNull();
  for (const lane of page.querySelectorAll('.lane')) {
    expect(lane.getAttribute('aria-hidden')).toBe('true');
  }
  expect(page.querySelectorAll('.piece').length).toBe(3);
  expect(page.querySelector('.zero')).toBeNull();
});

it('shows its own ratio with the limit and the status', () => {
  const list = show(CASH, COVERAGE).querySelector('.ratio-list');
  expect(list!.children.length).toBe(1);
  expect(textOf(list)).toBe('Debt service coverage 0.80 times At least 1.25 times Needs review');
  const good = show(CASH, { ...COVERAGE, value: '1.89', needs_review: false });
  expect(textOf(good.querySelector('.ratio-list'))).toContain('Within limit');
});

it('never calls a ratio without a limit "Within limit"', () => {
  const page = show(CASH, { ...COVERAGE, minimum: null, needs_review: null });
  expect(textOf(page.querySelector('.ratio-list'))).toBe(
    'Debt service coverage 0.80 times No limit set',
  );
  expect(page.querySelector('.pill')).toBeNull();
});

it('gives the reason of a ratio without a value', () => {
  const page = show(CASH, { ...COVERAGE, value: null, problem: 'Nothing to pay.' });
  expect(textOf(page.querySelector('.ratio-list'))).toBe('Debt service coverage Nothing to pay.');
  expect(page.querySelectorAll('.bars > li').length).toBe(2);
});

it('shows the reason in place of a chart that cannot be drawn', () => {
  const problem = 'Needs a clear figure for: interest due.';
  const page = show({ ...CASH, bars: [], problem, currency: null, period: null }, COVERAGE);
  expect(textOf(page.querySelector('.problem'))).toBe(`No chart. ${problem}`);
  expect(page.querySelector('.bars')).toBeNull();
});

it('says what is left out of a chart', () => {
  const note = 'The new loan is not shown. The figures are in different currencies.';
  const page = show({ ...CASH, note }, COVERAGE);
  expect(textOf(page.querySelector('.problem'))).toBe(note);
  expect(page.querySelectorAll('.bars > li').length).toBe(2);
});

it('marks zero when an amount is negative', () => {
  const amount = '-80000';
  const loss = { name: 'cash_available', total: amount, parts: [{ name: 'cash', amount }] };
  const page = show({ ...CASH, bars: [loss, CASH.bars[1]] }, COVERAGE);
  // 80,000 below zero and 400,000.50 above it, so zero is at one sixth of the width.
  const zeros = page.querySelectorAll<HTMLElement>('.zero');
  expect(zeros.length).toBe(2);
  expect(parseFloat(zeros[0].style.left)).toBeCloseTo(16.67, 2);
  expect(textOf(page.querySelector('.bars > li'))).toContain('-80,000');
});

it('draws every piece at its place and in its length', () => {
  const pieces = show(CASH, COVERAGE).querySelectorAll<HTMLElement>('.piece');
  const places = Array.from(pieces).map((piece) => [
    Math.round(parseFloat(piece.style.left)),
    Math.round(parseFloat(piece.style.width)),
  ]);
  expect(places).toEqual([
    [0, 80],
    [0, 80],
    [80, 20],
  ]);
});

it('keeps a very small amount visible, but not an amount of zero', () => {
  const bar = {
    name: 'owed_by_customers',
    total: '1000',
    parts: [
      { name: 'more_than_60_days_late', amount: '5' },
      { name: 'interest', amount: '0' },
      { name: 'not_more_than_60_days_late', amount: '995' },
    ],
  };
  const pieces = show({ ...CASH, bars: [bar] }, COVERAGE).querySelectorAll('.piece');
  const tiny = Array.from(pieces).map((piece) => piece.classList.contains('tiny'));
  expect(tiny).toEqual([true, false, false]);
});

it('ends a small loss at the zero line and never crosses it', () => {
  const amount = '-10000';
  const loss = { name: 'net_profit', total: amount, parts: [{ name: 'net_profit', amount }] };
  const sales = {
    name: 'revenue',
    total: '3000000',
    parts: [{ name: 'revenue', amount: '3000000' }],
  };
  const page = show({ ...CASH, bars: [sales, loss] }, COVERAGE);
  const zero = parseFloat(page.querySelector<HTMLElement>('.zero')!.style.left);
  const [, piece] = page.querySelectorAll<HTMLElement>('.piece');
  expect(piece.classList.contains('tiny')).toBe(true);
  expect(piece.style.left).toBe('');
  expect(100 - parseFloat(piece.style.right)).toBeCloseTo(zero);
});
