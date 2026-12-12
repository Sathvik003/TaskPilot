/**
 * Free-domain deployment: uploads go straight to the API host with a job-scoped token
 * (no cookie, no CSRF token); every other request stays same-origin with the cookie.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setCsrfToken } from './authApi';
import { UPLOAD_ORIGIN, cloudApi, uploadFiles } from './cloudApi';

const API = 'https://taskpilot-api.onrender.com';

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  setCsrfToken(null);
});

describe('cloud uploads', () => {
  it('has no upload origin outside a production build, so uploads use the session request', async () => {
    expect(UPLOAD_ORIGIN).toBe('');
    setCsrfToken('csrf-1');
    const fetchMock = vi.fn(async () => jsonResponse({ id: 'f1' }));
    vi.stubGlobal('fetch', fetchMock);
    await uploadFiles('job 1', [{ file: new Blob(['abc']), name: 'a.txt' }]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/cloud/jobs/job%201/files?name=a.txt');
    expect(init.credentials).toBe('include');
    expect(init.headers['X-CSRF-Token']).toBe('csrf-1');
    expect(init.headers.Authorization).toBeUndefined();
  });

  it('with an upload origin: gets a token same-origin, then PUTs straight to the API without cookies', async () => {
    setCsrfToken('csrf-1');
    const fetchMock = vi.fn(async (url) =>
      String(url).endsWith('/upload-token')
        ? jsonResponse({ upload_token: 'tok-1', expires_in: 600 })
        : jsonResponse({ id: 'f' }),
    );
    vi.stubGlobal('fetch', fetchMock);
    const files = [
      { file: new Blob(['a']), name: 'a.txt' },
      { file: new Blob(['b']), name: 'dir/b.txt' },
    ];
    await uploadFiles('j1', files, { uploadOrigin: API });

    const [tokenUrl, tokenInit] = fetchMock.mock.calls[0];
    expect(tokenUrl).toBe('/api/cloud/jobs/j1/upload-token');
    expect(tokenInit).toMatchObject({ method: 'POST', credentials: 'include' });
    expect(tokenInit.headers['X-CSRF-Token']).toBe('csrf-1');

    // One token serves the batch while it is fresh.
    expect(fetchMock).toHaveBeenCalledTimes(3);
    for (const [i, name] of ['a.txt', 'dir%2Fb.txt'].entries()) {
      const [url, init] = fetchMock.mock.calls[i + 1];
      expect(url).toBe(`${API}/api/cloud/jobs/j1/files?name=${name}`);
      expect(init.method).toBe('PUT');
      expect(init.credentials).toBe('omit');
      expect(init.headers.Authorization).toBe('Bearer tok-1');
      expect(init.headers['X-CSRF-Token']).toBeUndefined();
      expect(init.body).toBe(files[i].file);
    }
  });

  it('gets a new token when the current one is about to expire', async () => {
    vi.useFakeTimers({ now: Date.UTC(2026, 11, 12) });
    let n = 0;
    const fetchMock = vi.fn(async (url) => {
      if (String(url).endsWith('/upload-token')) {
        n += 1;
        return jsonResponse({ upload_token: `tok-${n}`, expires_in: 90 });
      }
      vi.advanceTimersByTime(45_000); // each upload takes 45 s
      return jsonResponse({ id: 'f' });
    });
    vi.stubGlobal('fetch', fetchMock);
    const entries = [1, 2, 3].map((i) => ({ file: new Blob([String(i)]), name: `${i}.txt` }));
    await uploadFiles('j1', entries, { uploadOrigin: API });
    const auth = fetchMock.mock.calls.filter(([u]) => String(u).startsWith(API)).map(([, init]) => init.headers.Authorization);
    expect(auth).toEqual(['Bearer tok-1', 'Bearer tok-2', 'Bearer tok-3']);
  });

  it('stops when the token request is refused, without uploading anything', async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ detail: 'This job is no longer available.' }, 404));
    vi.stubGlobal('fetch', fetchMock);
    await expect(uploadFiles('j1', [{ file: new Blob(['a']), name: 'a.txt' }], { uploadOrigin: API })).rejects.toMatchObject({
      status: 404,
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('previews and downloads stay same-origin (through the web proxy)', () => {
    expect(cloudApi.downloadUrl('j1', 'f1')).toBe('/api/cloud/jobs/j1/files/f1/download');
    expect(cloudApi.contentUrl('j1', 'f1')).toBe('/api/cloud/jobs/j1/files/f1/content');
  });
});
