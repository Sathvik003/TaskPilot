import { motionAllowed } from './motionPrefs';

const KEY = 'taskpilot.theme';

export function storedTheme() {
  try {
    const v = window.localStorage.getItem(KEY);
    return v === 'dark' || v === 'light' ? v : null;
  } catch {
    return null;
  }
}

export function currentTheme() {
  return typeof document !== 'undefined' && document.documentElement.classList.contains('dark') ? 'dark' : 'light';
}

export function applyTheme(theme) {
  const root = document.documentElement;
  root.classList.toggle('dark', theme === 'dark');
  root.style.colorScheme = theme === 'dark' ? 'dark' : 'light';
  try {
    window.localStorage.setItem(KEY, theme);
  } catch {
    /* storage unavailable: theme still applies for this session */
  }
  window.dispatchEvent(new CustomEvent('taskpilot:theme', { detail: theme }));
}

/** Applies the saved theme (or the OS preference) before the first render: no flash. */
export function initTheme() {
  if (typeof document === 'undefined') return;
  let theme = storedTheme();
  if (!theme) {
    try {
      theme = window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    } catch {
      theme = 'light';
    }
  }
  document.documentElement.classList.toggle('dark', theme === 'dark');
  document.documentElement.style.colorScheme = theme === 'dark' ? 'dark' : 'light';
}

/**
 * Theme switching that reveals from the click position (interaction 14): the new theme
 * grows as a circle from (x, y) until it covers the window. Uses the View Transitions API
 * when the browser has it (Chromium / Electron); otherwise, or with reduced motion, the
 * theme changes at once. Returns 'animated' or 'instant'.
 */
export function switchTheme(next, x, y) {
  const root = document.documentElement;
  if (!motionAllowed() || typeof document.startViewTransition !== 'function') {
    applyTheme(next);
    return 'instant';
  }
  const w = window.innerWidth;
  const h = window.innerHeight;
  const cx = Number.isFinite(x) ? x : w / 2;
  const cy = Number.isFinite(y) ? y : h / 2;
  const radius = Math.hypot(Math.max(cx, w - cx), Math.max(cy, h - cy));
  root.classList.add('tp-theme-switching');
  const transition = document.startViewTransition(() => applyTheme(next));
  transition.ready
    .then(() => {
      root.animate(
        { clipPath: [`circle(0px at ${cx}px ${cy}px)`, `circle(${radius}px at ${cx}px ${cy}px)`] },
        { duration: 560, easing: 'cubic-bezier(0.22, 1, 0.36, 1)', pseudoElement: '::view-transition-new(root)' },
      );
    })
    .catch(() => {});
  transition.finished.finally(() => root.classList.remove('tp-theme-switching'));
  return 'animated';
}
