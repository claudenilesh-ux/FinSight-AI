// Tests for the theme switch: the choice is used at once, saved, and read again.

import { TestBed } from '@angular/core/testing';
import { ThemeSwitch } from './theme-switch';

const KEY = 'finsight-theme';

// Build a fresh switch, as after opening the page.
function makeSwitch() {
  const fixture = TestBed.createComponent(ThemeSwitch);
  fixture.detectChanges();
  return fixture;
}

function press(fixture: ReturnType<typeof makeSwitch>, label: string) {
  fixture.nativeElement.querySelector(`[aria-label="${label}"]`).click();
  fixture.detectChanges();
}

function pressedLabel(fixture: ReturnType<typeof makeSwitch>) {
  return fixture.nativeElement.querySelector('[aria-pressed=true]').getAttribute('aria-label');
}

afterEach(() => {
  localStorage.removeItem(KEY);
  delete document.documentElement.dataset['theme'];
});

it('uses the dark theme, saves it and shows it again after a reload', () => {
  const fixture = makeSwitch();
  expect(pressedLabel(fixture)).toBe("Use the computer's theme");
  press(fixture, 'Dark theme');
  expect(document.documentElement.dataset['theme']).toBe('dark');
  expect(pressedLabel(fixture)).toBe('Dark theme');
  expect(pressedLabel(makeSwitch())).toBe('Dark theme');
});

it("goes back to the computer's theme", () => {
  const fixture = makeSwitch();
  press(fixture, 'Light theme');
  press(fixture, "Use the computer's theme");
  expect(document.documentElement.dataset['theme']).toBeUndefined();
});

it('ignores a saved value it does not know', () => {
  localStorage.setItem(KEY, 'purple');
  expect(pressedLabel(makeSwitch())).toBe("Use the computer's theme");
});

it('opens the new theme from the pressed button when the browser can', () => {
  // The test browser cannot do this, so we give it a stand-in that changes the page at once.
  const start = vi.fn((change: () => void) => change());
  Object.assign(document, { startViewTransition: start });
  try {
    press(makeSwitch(), 'Dark theme');
    expect(start).toHaveBeenCalledOnce();
    expect(document.documentElement.dataset['theme']).toBe('dark');
    expect(document.documentElement.style.getPropertyValue('--circle-x')).toBe('0px');
  } finally {
    Reflect.deleteProperty(document, 'startViewTransition');
  }
});
