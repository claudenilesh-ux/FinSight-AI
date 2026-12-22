// Three small buttons at the bottom of the case list: the computer's own theme, light or dark.
// The choice is saved in this browser. index.html reads it again before the first draw.

import { Component, signal } from '@angular/core';

const STORAGE_KEY = 'finsight-theme';

type Theme = 'system' | 'light' | 'dark';

// The saved choice. Anything else, or a browser that blocks storage, means "system".
function savedTheme(): Theme {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    if (saved === 'light' || saved === 'dark') {
      return saved;
    }
  } catch {
    // Storage is blocked: the switch still works until the page is closed.
  }
  return 'system';
}

@Component({
  selector: 'app-theme-switch',
  styleUrl: './theme-switch.css',
  templateUrl: './theme-switch.html',
})
export class ThemeSwitch {
  protected readonly theme = signal<Theme>(savedTheme());

  protected choose(theme: Theme) {
    this.theme.set(theme);
    // styles.css reads data-theme on the html element.
    if (theme === 'system') {
      delete document.documentElement.dataset['theme'];
    } else {
      document.documentElement.dataset['theme'] = theme;
    }
    try {
      localStorage.setItem(STORAGE_KEY, theme);
    } catch {
      // Storage is blocked: nothing to save.
    }
  }
}
