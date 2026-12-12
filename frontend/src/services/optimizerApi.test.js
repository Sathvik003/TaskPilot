/**
 * Phase 4: the Code Optimizer page client. In the installed desktop app it goes through the
 * Electron bridge (main process, signed-in session); in development and on the web it
 * keeps calling the backend directly.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { OptimizerServiceError, optimizeCode } from './optimizerApi';

const RESULT = { optimized_code: 'print(1)\n', original_code: 'print(1)', changes: [], warnings: [], summary: '' };

afterEach(() => {
  delete window.electronAPI;
  vi.restoreAllMocks();
});

describe('optimizeCode through the desktop bridge', () => {
  it('remote mode: returns the main-process result and never calls fetch', async () => {
    const run = vi.fn(async () => ({ ok: true, mode: 'remote', data: RESULT }));
    window.electronAPI = { optimizer: { run } };
    const fetchSpy = vi.spyOn(globalThis, 'fetch');
    await expect(optimizeCode({ code: 'print(1)', language: 'Python' })).resolves.toEqual(RESULT);
    expect(run).toHaveBeenCalledWith({ code: 'print(1)', language: 'Python', context: '' });
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it('remote mode: errors keep their status and retry hint', async () => {
    window.electronAPI = {
      optimizer: {
        run: async () => ({
          ok: false,
          mode: 'remote',
          error: { message: 'Too many optimization requests.', status: 429, retryAfterSeconds: 30, isNetworkError: false },
        }),
      },
    };
    const err = await optimizeCode({ code: 'x' }).catch((e) => e);
    expect(err).toBeInstanceOf(OptimizerServiceError);
    expect(err).toMatchObject({ status: 429, retryAfterSeconds: 30 });
    expect(err.message).toMatch(/try again in 30s/);

    window.electronAPI.optimizer.run = async () => ({
      ok: false, mode: 'remote', error: { message: 'Your session has ended. Please sign in again.', status: 401 },
    });
    await expect(optimizeCode({ code: 'x' })).rejects.toMatchObject({ status: 401, message: expect.stringMatching(/sign in again/) });
  });

  it('local mode (development) falls back to the local backend', async () => {
    window.electronAPI = { optimizer: { run: async () => ({ ok: true, mode: 'local' }) } };
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify(RESULT), { status: 200, headers: { 'Content-Type': 'application/json' } }),
    );
    await optimizeCode({ code: 'print(1)' });
    expect(String(fetchSpy.mock.calls[0][0])).toMatch(/\/optimize$/);
    expect(String(fetchSpy.mock.calls[0][0])).not.toMatch(/\/api\/optimize$/);
  });

  it('the web (cloud) path never uses the desktop bridge', async () => {
    const run = vi.fn();
    window.electronAPI = { optimizer: { run } };
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify(RESULT), { status: 200, headers: { 'Content-Type': 'application/json' } }),
    );
    await optimizeCode({ code: 'print(1)', cloud: true });
    expect(run).not.toHaveBeenCalled();
    expect(String(fetchSpy.mock.calls[0][0])).toMatch(/\/api\/optimize$/);
  });
});
