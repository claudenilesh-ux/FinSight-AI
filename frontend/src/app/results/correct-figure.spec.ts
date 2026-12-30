// Tests for the start values of the window that enters a figure (spec 17).

import { Figure } from '../api/cases-api';
import { usualCurrency, usualDate } from './correct-figure';

function figure(end: string | null, currency: string | null = 'AED'): Figure {
  return { period: { end }, currency } as Figure;
}

it('starts with the end date most figures have, and the later one when two are equal', () => {
  expect(usualDate([])).toBe('');
  expect(usualDate([figure(null), { period: null } as Figure])).toBe('');
  expect(usualDate([figure('2024-12-31'), figure('2024-12-31'), figure('2025-12-31')])).toBe(
    '2024-12-31',
  );
  expect(usualDate([figure('2025-12-31'), figure('2024-12-31')])).toBe('2025-12-31');
  expect(usualDate([figure('2024-12-31'), figure('2025-12-31')])).toBe('2025-12-31');
});

it('starts with the currency of the first figure that has one', () => {
  expect(usualCurrency([])).toBe('AED');
  expect(usualCurrency([figure(null, null), figure(null, 'USD'), figure(null)])).toBe('USD');
});
