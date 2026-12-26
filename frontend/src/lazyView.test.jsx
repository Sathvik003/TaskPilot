import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { Suspense } from 'react';
import { lazyView, preloadWhenIdle } from './lazyView';

afterEach(() => vi.useRealTimers());

describe('lazyView (route-level code splitting)', () => {
  it('downloads a view once: preload and the first render share the same request', async () => {
    const factory = vi.fn(() => Promise.resolve({ default: () => <p>Loaded view</p> }));
    const View = lazyView(factory);
    expect(factory).not.toHaveBeenCalled(); // nothing is fetched until needed
    await View.preload();
    render(
      <Suspense fallback={<p>Loading...</p>}>
        <View />
      </Suspense>,
    );
    expect(await screen.findByText('Loaded view')).toBeInTheDocument();
    expect(factory).toHaveBeenCalledTimes(1);
  });

  it('shows the fallback until a view that was not preloaded arrives', async () => {
    const View = lazyView(() => Promise.resolve({ default: () => <p>Late view</p> }));
    render(
      <Suspense fallback={<p>Loading...</p>}>
        <View />
      </Suspense>,
    );
    expect(screen.getByText('Loading...')).toBeInTheDocument();
    expect(await screen.findByText('Late view')).toBeInTheDocument();
  });

  it('retries after a failed download instead of caching the failure', async () => {
    const factory = vi
      .fn()
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce({ default: () => null });
    const View = lazyView(factory);
    await expect(View.preload()).rejects.toThrow('offline');
    await expect(View.preload()).resolves.toBeTruthy();
    expect(factory).toHaveBeenCalledTimes(2);
  });

  it('preloads views when idle and can be cancelled', () => {
    vi.useFakeTimers();
    const a = { preload: vi.fn(() => Promise.resolve()) };
    const b = { preload: vi.fn(() => Promise.resolve()) };
    const cancel = preloadWhenIdle([a]);
    cancel();
    preloadWhenIdle([b]);
    vi.advanceTimersByTime(5000);
    expect(a.preload).not.toHaveBeenCalled();
    expect(b.preload).toHaveBeenCalledTimes(1);
  });
});
