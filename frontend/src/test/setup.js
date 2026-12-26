import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach, beforeEach, vi } from 'vitest';
import { configureAuthRetries } from '../services/authApi';

// Unit tests answer instantly: read requests are not retried unless a test opts in.
beforeEach(() => configureAuthRetries({ budgetMs: 0 }));
// Animations off by default (see components/motion/motionPrefs.js); motion tests opt in.
beforeEach(() => {
  globalThis.__TP_MOTION__ = false;
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  configureAuthRetries();
});
