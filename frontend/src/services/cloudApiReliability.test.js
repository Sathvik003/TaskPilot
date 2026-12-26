/**
 * Converter reliability (Phase 2): status polling that survives transient failures, the
 * converter's file intake, and uploads that skip files the server refuses one by one.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  CONVERTER_EXTENSIONS,
  CloudApiError,
  configureCloudPolling,
  pollJob,
  selectConvertibleFiles,
  uploadFiles,
} from './cloudApi';

const ok = (body) => ({ ok: true, status: 200, headers: { get: () => null }, json: async () => body });
const fail = (status, detail) => ({ ok: false, status, headers: { get: () => null }, json: async () => (detail ? { detail } : {}) });

function file(name, size = 10) {
  return new File([new Uint8Array(size)], name);
}

beforeEach(() => configureCloudPolling({ intervalMs: 1, maxIntervalMs: 2, retryDelaysMs: [1, 1, 1] }));
afterEach(() => {
  configureCloudPolling(null);
  vi.unstubAllGlobals();
});

describe('pollJob', () => {
  it('retries transient failures and returns the finished job', async () => {
    const replies = [
      () => {
        throw new TypeError('Failed to fetch');
      },
      () => fail(503),
      () => fail(502),
      () => ok({ status: 'PROCESSING', progress_pct: 40 }),
      () => ok({ status: 'COMPLETED', progress_pct: 100 }),
    ];
    const fetchMock = vi.fn(async () => replies.shift()());
    vi.stubGlobal('fetch', fetchMock);
    const seen = [];
    const job = await pollJob('j1', { onUpdate: (j) => seen.push(j.status) });
    expect(job.status).toBe('COMPLETED');
    expect(seen).toEqual(['PROCESSING', 'COMPLETED']);
    expect(fetchMock).toHaveBeenCalledTimes(5);
  });

  it('gives up after repeated failures with a pollFailed error instead of spinning forever', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => fail(503)));
    const err = await pollJob('j1').catch((e) => e);
    expect(err).toBeInstanceOf(CloudApiError);
    expect(err.pollFailed).toBe(true);
    expect(err.message).toMatch(/may still be running/);
    expect(fetch).toHaveBeenCalledTimes(4); // first try + 3 retries
  });

  it('does not retry when the job is gone or the session ended', async () => {
    for (const status of [404, 410, 401]) {
      const fetchMock = vi.fn(async () => fail(status));
      vi.stubGlobal('fetch', fetchMock);
      const err = await pollJob('j1').catch((e) => e);
      expect(err.status).toBe(status);
      expect(err.pollFailed).toBeUndefined();
      expect(fetchMock).toHaveBeenCalledTimes(1);
    }
  });

  it('times out a hung status request and retries it', async () => {
    configureCloudPolling({ intervalMs: 1, requestTimeoutMs: 20, retryDelaysMs: [1] });
    let n = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn((url, init) => {
        n += 1;
        if (n === 1) {
          return new Promise((_, reject) => {
            init.signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
          });
        }
        return Promise.resolve(ok({ status: 'COMPLETED' }));
      }),
    );
    expect((await pollJob('j1')).status).toBe('COMPLETED');
    expect(n).toBe(2);
  });

  it('stops when the caller aborts', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ok({ status: 'PROCESSING' })));
    const controller = new AbortController();
    const pending = pollJob('j1', { signal: controller.signal });
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
  });

  it('slows down while a job makes no progress', async () => {
    configureCloudPolling({ intervalMs: 5, maxIntervalMs: 20 });
    const times = [];
    let n = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        times.push(Date.now());
        n += 1;
        return ok({ status: n < 6 ? 'PROCESSING' : 'COMPLETED', progress_pct: 10, phase_label: 'same' });
      }),
    );
    await pollJob('j1');
    const gaps = times.slice(1).map((t, i) => t - times[i]);
    expect(gaps[gaps.length - 1]).toBeGreaterThanOrEqual(gaps[0]);
  });
});

describe('converter file intake', () => {
  const limits = { max_file_bytes: 100, max_batch_bytes: 250, max_files_per_job: 10 };

  it('accepts every format the backend converts', () => {
    expect(CONVERTER_EXTENSIONS).toEqual([
      '.bmp', '.csv', '.docx', '.gif', '.htm', '.html', '.jpeg', '.jpg', '.json', '.log', '.md',
      '.pdf', '.png', '.ppt', '.pptx', '.svg', '.txt', '.webp', '.xlsm', '.xlsx', '.xml',
    ]);
  });

  it('rejects files one by one with a reason and keeps the rest', () => {
    const files = [file('a.PNG'), file('tool.exe'), file('noext'), file('empty.txt', 0), file('big.pdf', 101), file('A.png'), file('deck.pptx')];
    const { accepted, rejected, batchError } = selectConvertibleFiles(files, limits);
    expect(accepted.map((f) => f.name)).toEqual(['a.PNG', 'deck.pptx']);
    expect(rejected).toEqual([
      { name: 'tool.exe', reason: ".exe files can't be converted." },
      { name: 'noext', reason: "Files without an extension can't be converted." },
      { name: 'empty.txt', reason: 'The file is empty.' },
      { name: 'big.pdf', reason: 'Larger than 100 B.' },
      { name: 'A.png', reason: 'Another selected file has the same name.' },
    ]);
    expect(batchError).toBeNull();
  });

  it('checks the batch size on the accepted files only', () => {
    expect(selectConvertibleFiles([file('a.png', 100), file('b.png', 100), file('c.exe', 100)], limits).batchError).toBeNull();
    expect(selectConvertibleFiles([file('a.png', 100), file('b.png', 100), file('c.png', 100)], limits).batchError).toMatch(/at most 250 B/);
  });

  it("uses the server's list when it has one", () => {
    expect(selectConvertibleFiles([file('a.svg')], limits, ['.png']).accepted).toEqual([]);
  });
});

describe('uploads that continue past per-file refusals', () => {
  it('records refused files and uploads the rest', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url) => {
        const name = new URL(url, 'http://x').searchParams.get('name');
        if (name === 'bad.png') return fail(415, "'.png' content is not valid.");
        if (name === 'dup.png') return fail(409, 'A file with this name was already uploaded to this job.');
        return ok({ file_id: name, name });
      }),
    );
    const rejected = [];
    const entries = ['a.png', 'bad.png', 'dup.png', 'b.png'].map((n) => ({ file: file(n), name: n }));
    const uploaded = await uploadFiles('j1', entries, { continueOnReject: true, rejected });
    expect(uploaded.map((u) => u.name)).toEqual(['a.png', 'b.png']);
    expect(rejected.map((r) => r.name)).toEqual(['bad.png', 'dup.png']);
  });

  it('still stops for problems that are not about one file', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => fail(401)));
    await expect(
      uploadFiles('j1', [{ file: file('a.png'), name: 'a.png' }], { continueOnReject: true }),
    ).rejects.toMatchObject({ status: 401 });
  });

  it('keeps the old stop-at-first-refusal behaviour by default (organizer)', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => fail(415, 'nope')));
    await expect(uploadFiles('j1', [{ file: file('a.png'), name: 'a.png' }])).rejects.toMatchObject({ status: 415 });
  });
});
