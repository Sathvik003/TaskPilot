import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { WorkspaceContext } from '../../context/workspaceStore';
import IntroExperience from './IntroExperience';
import { FEATURE_FILES, INTRO_STAGES, computeIntroCameraState } from './CameraController';

// The real app shell (sidebar, top bar) is covered by its own tests; here it is a plain frame.
vi.mock('../workspace/DesktopLayout', () => ({ default: ({ children }) => <div data-testid="app-shell">{children}</div> }));

// Every source file of the landing experience, as text, for the safety checks below.
const SOURCES = import.meta.glob(['./*.js', './*.jsx', '!./*.test.jsx'], { query: '?raw', import: 'default', eager: true });

describe('3D landing page · safety: demo files only', () => {
  it('has source files to check', () => {
    expect(Object.keys(SOURCES).length).toBeGreaterThanOrEqual(8);
  });

  it('imports no service, API, IPC or file-system module', () => {
    for (const [file, code] of Object.entries(SOURCES)) {
      const imports = [...code.matchAll(/from\s+['"]([^'"]+)['"]/g)].map((m) => m[1]);
      for (const spec of imports) {
        const allowed =
          spec === 'react' ||
          spec === 'lucide-react' ||
          spec.startsWith('./') ||
          spec === '../../context/workspaceStore' ||
          spec === '../workspace/DesktopLayout';
        expect(allowed, `${file} imports ${spec}`).toBe(true);
      }
    }
  });

  it('never calls the network, the desktop bridge or storage', () => {
    for (const [file, code] of Object.entries(SOURCES)) {
      expect(code, file).not.toMatch(/\bfetch\s*\(|XMLHttpRequest|axios|ipcRenderer|window\.taskpilot|electronAPI|localStorage|sessionStorage|indexedDB/);
    }
  });
});

describe('3D landing page · choreography', () => {
  it('has 11 contiguous stages covering the whole scroll range', () => {
    expect(INTRO_STAGES).toHaveLength(11);
    expect(INTRO_STAGES[0].start).toBe(0);
    expect(INTRO_STAGES.at(-1).end).toBe(1);
    for (let i = 1; i < INTRO_STAGES.length; i += 1) expect(INTRO_STAGES[i].start).toBe(INTRO_STAGES[i - 1].end);
    expect(INTRO_STAGES.map((s) => s.key)).toEqual([
      'hero', 'approach', 'open-folder', 'scan', 'organize', 'duplicates', 'empty', 'recovery', 'return', 'close-pullback', 'reveal',
    ]);
  });

  it('explains the five features with fictional files, each on its own stage', () => {
    expect(FEATURE_FILES.map((f) => f.id)).toEqual(['scan', 'organize', 'duplicates', 'empty', 'recovery']);
    for (const f of FEATURE_FILES) expect(INTRO_STAGES[f.stageIndex].key).toBe(f.id);
  });

  it('opens the folder, then closes it and reveals the dashboard', () => {
    const at = (p) => computeIntroCameraState(p);
    expect(at(0).mainFolderOpen).toBe(0);
    expect(at(0.33).mainFolderOpen).toBeGreaterThan(0.9);
    expect(at(1).mainFolderOpen).toBe(0);
    expect(at(0).appRevealProgress).toBe(0);
    expect(at(1).appRevealProgress).toBe(1);
  });

  it('is reversible: the scene depends only on the scroll position, not on the direction', () => {
    const forward = [];
    const backward = [];
    for (let i = 0; i <= 40; i += 1) forward.push(computeIntroCameraState(i / 40));
    for (let i = 40; i >= 0; i -= 1) backward.unshift(computeIntroCameraState(i / 40));
    expect(backward).toEqual(forward);
  });

  it('keeps the camera still with reduced motion', () => {
    const states = [0, 0.3, 0.6, 0.9].map((p) => computeIntroCameraState(p, true));
    for (const s of states) {
      expect(s.cameraY).toBe(0);
      expect(s.holderRotateY).toBe(0);
    }
  });
});

describe('3D landing page · in the app', () => {
  let fetchSpy;
  beforeEach(() => {
    fetchSpy = vi.fn(() => Promise.reject(new Error('no network in the intro')));
    vi.stubGlobal('fetch', fetchSpy);
  });
  afterEach(() => vi.unstubAllGlobals());

  const renderIntro = () =>
    render(
      <WorkspaceContext.Provider
        value={{ reducedMotion: true, mainScrollRef: { current: null }, activeNav: 'dashboard', navigateToSection: vi.fn() }}
      >
        <IntroExperience>
          <div data-testid="dashboard">Dashboard</div>
        </IntroExperience>
      </WorkspaceContext.Provider>,
    );

  it('starts on the intro with the dashboard hidden, and Escape skips straight to the dashboard', () => {
    renderIntro();
    const app = screen.getByTestId('dashboard').closest('[aria-hidden]');
    expect(app).toHaveAttribute('aria-hidden', 'true');
    expect(screen.getByRole('button', { name: /skip intro/i })).toBeInTheDocument();
    act(() => {
      fireEvent.keyDown(window, { key: 'Escape' });
    });
    expect(app).toHaveAttribute('aria-hidden', 'false');
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it('steps through stages with the keyboard and back again', () => {
    renderIntro();
    const stage = (n) => screen.getByRole('tab', { name: new RegExp(`^Stage ${n}:`) });
    expect(stage(1)).toHaveAttribute('aria-selected', 'true');
    act(() => {
      fireEvent.keyDown(window, { key: 'ArrowDown' });
    });
    expect(stage(2)).toHaveAttribute('aria-selected', 'true');
    act(() => {
      fireEvent.keyDown(window, { key: 'ArrowUp' });
    });
    expect(stage(1)).toHaveAttribute('aria-selected', 'true');
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});
