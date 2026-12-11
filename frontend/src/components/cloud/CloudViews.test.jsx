import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { setCsrfToken } from '../../services/authApi';
import { checkSelection, uploadNameFor } from '../../services/cloudApi';
import { optimizeCode } from '../../services/optimizerApi';
import { AuthContext, isCloudRuntime } from '../../context/authStore';
import { proposalsFrom } from './cloudHelpers';
import { createFakeCloudServer } from './cloudTestServer';
import CloudOrganizerView from './CloudOrganizerView';
import CloudConverterView from './CloudConverterView';
import CloudJobsView from './CloudJobsView';
import { WorkspaceProvider } from '../../context/WorkspaceContext';

const ANALYSIS = {
  summary: { total_files: 4, total_size_formatted: '1.0 KB' },
  organization_plan: {
    entries: [
      { original_path: 'photo.png', destination_folder: 'Images', proposed_action: 'MOVE' },
      { original_path: 'copy/a.txt', destination_folder: 'Documents', proposed_action: 'MOVE' },
      { original_path: 'empty.txt', destination_folder: 'Documents', proposed_action: 'MOVE' },
      { original_path: 'a.txt', destination_folder: 'Documents', proposed_action: 'KEEP_IN_PLACE' },
    ],
  },
  duplicates: {
    groups: [
      {
        group_id: 'g1',
        copy_count: 2,
        file_size_formatted: '10 B',
        suggested_retained_path: 'a.txt',
        files: [
          { path: 'a.txt', is_suggested_retained: true },
          { path: 'copy/a.txt', is_suggested_retained: false },
        ],
      },
    ],
  },
  empty_items: { empty_files: [{ path: 'empty.txt' }] },
};

const INSPECTION = {
  files: [{ file_id: 'in-1', name: 'red.png', valid: true, source_format: 'PNG', size_formatted: '1 KB' }],
  compatible_targets: [
    { target_format: 'JPG', label: 'JPG Image', short_label: 'JPG', supported: true, mode_options: [] },
    { target_format: 'PDF', label: 'PDF Document', short_label: 'PDF', supported: true, mode_options: [] },
  ],
  valid_count: 1,
};

function file(name, size = 10, type = 'application/octet-stream') {
  return new File([new Uint8Array(size)], name, { type });
}

let server;

beforeEach(() => {
  window.sessionStorage.clear();
  setCsrfToken('csrf-test-token');
  server = createFakeCloudServer({ analysis: ANALYSIS, inspection: INSPECTION });
  vi.stubGlobal('fetch', vi.fn(server.fetchImpl));
});

afterEach(() => {
  vi.unstubAllGlobals();
  setCsrfToken(null);
});

function expectOnlyCloudCalls() {
  for (const c of server.calls) {
    expect(c.url.startsWith('/api/cloud/')).toBe(true); // never 127.0.0.1 / a local backend
    expect(c.credentials).toBe('include');
    if (c.method !== 'GET') expect(c.headers['X-CSRF-Token']).toBe('csrf-test-token');
  }
}

describe('cloud runtime detection', () => {
  it('is cloud only in the browser with runtime_mode cloud', () => {
    expect(isCloudRuntime({ isDesktop: false, capabilities: { runtime_mode: 'cloud' } })).toBe(true);
    expect(isCloudRuntime({ isDesktop: false, capabilities: { runtime_mode: 'desktop' } })).toBe(false);
    expect(isCloudRuntime({ isDesktop: true, capabilities: { runtime_mode: 'cloud' } })).toBe(false);
    expect(isCloudRuntime({ isDesktop: false, capabilities: null })).toBe(false);
    expect(isCloudRuntime(null)).toBe(false);
  });
});

describe('cloud API helpers', () => {
  it('checks per-file and per-batch limits before uploading', () => {
    const limits = { max_file_bytes: 100, max_batch_bytes: 250, max_files_per_job: 10 };
    expect(checkSelection([file('a', 100), file('b', 100)], limits).ok).toBe(true);
    expect(checkSelection([file('big', 101)], limits)).toMatchObject({ ok: false });
    expect(checkSelection([file('a', 100), file('b', 100), file('c', 51)], limits).message).toMatch(/at most/);
    expect(checkSelection(Array.from({ length: 11 }, (_, i) => file(`f${i}`, 1)), limits).ok).toBe(false);
  });

  it('keeps folder paths and can drop the picked folder name', () => {
    const f = file('a.txt');
    Object.defineProperty(f, 'webkitRelativePath', { value: 'Picked/sub/a.txt' });
    expect(uploadNameFor(f)).toBe('Picked/sub/a.txt');
    expect(uploadNameFor(f, { stripTopFolder: true })).toBe('sub/a.txt');
    expect(uploadNameFor(file('b.txt'))).toBe('b.txt');
  });

  it('proposes moves, duplicate copies and empty files without overlap', () => {
    expect(proposalsFrom(ANALYSIS)).toEqual({ moves: ['photo.png'], duplicates: ['copy/a.txt'], empties: ['empty.txt'] });
    expect(proposalsFrom(null)).toEqual({ moves: [], duplicates: [], empties: [] });
  });

  it('sends the optimizer to the cloud service with the session in cloud mode', async () => {
    const fetchMock = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ optimized_code: 'x', original_code: 'x' }) }));
    vi.stubGlobal('fetch', fetchMock);
    await optimizeCode({ code: 'print(1)', cloud: true });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/optimize');
    expect(init.credentials).toBe('include');
    expect(init.headers['X-CSRF-Token']).toBe('csrf-test-token');

    await optimizeCode({ code: 'print(1)' });
    const [desktopUrl, desktopInit] = fetchMock.mock.calls[1];
    expect(desktopUrl).toMatch(/\/optimize$/);
    expect(desktopUrl).not.toMatch(/\/api\/optimize$/);
    expect(desktopInit.headers['X-CSRF-Token']).toBeUndefined();
  });
});

describe('CloudOrganizerView', () => {
  it('uploads chosen files, shows the plan and exports the approved ZIP', async () => {
    const user = userEvent.setup();
    render(<CloudOrganizerView />);
    await user.upload(screen.getByTestId('cloud-file-input'), [file('photo.png'), file('a.txt'), file('empty.txt', 0)]);

    expect(await screen.findByText('photo.png')).toBeInTheDocument();
    expect(server.state.uploads.map((u) => u.name)).toEqual(['photo.png', 'a.txt', 'empty.txt']);

    await user.click(screen.getByRole('tab', { name: 'Duplicates' }));
    expect(screen.getByText('copy/a.txt')).toBeInTheDocument();
    await user.click(screen.getByRole('tab', { name: 'Empty Files' }));
    expect(screen.getByText('empty.txt')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /build organized zip/i }));
    const link = await screen.findByRole('link', { name: /download organized zip/i });
    expect(link.getAttribute('href')).toBe('/api/cloud/jobs/job-1/files/zip-1/download');
    expect(server.state.exportBody).toEqual({
      approved_moves: ['photo.png'],
      approved_duplicates: ['copy/a.txt'],
      approved_empty_files: ['empty.txt'],
    });
    expectOnlyCloudCalls();
  });

  it('lets the user leave a proposed action out of the ZIP', async () => {
    const user = userEvent.setup();
    render(<CloudOrganizerView defaultTab="duplicates" />);
    await user.upload(screen.getByTestId('cloud-file-input'), [file('a.txt')]);
    await user.click(await screen.findByRole('checkbox'));
    await user.click(screen.getByRole('button', { name: /build organized zip/i }));
    await screen.findByRole('link', { name: /download organized zip/i });
    expect(server.state.exportBody.approved_duplicates).toEqual([]);
  });

  it('refuses an over-limit selection without creating a job', async () => {
    server = createFakeCloudServer({
      analysis: ANALYSIS,
      limits: { max_file_bytes: 50, max_batch_bytes: 80, max_files_per_job: 10 },
    });
    vi.stubGlobal('fetch', vi.fn(server.fetchImpl));
    const user = userEvent.setup();
    render(<CloudOrganizerView />);
    await waitFor(() => expect(server.calls.some((c) => c.url.endsWith('/limits'))).toBe(true));
    await user.upload(screen.getByTestId('cloud-file-input'), [file('a.bin', 40), file('b.bin', 41)]);
    expect(await screen.findByRole('alert')).toHaveTextContent(/at most/);
    expect(server.calls.some((c) => c.method === 'POST')).toBe(false);
  });

  it('refuses two files with the same name from a flat selection', async () => {
    const user = userEvent.setup();
    render(<CloudOrganizerView />);
    await user.upload(screen.getByTestId('cloud-file-input'), [file('same.txt'), file('same.txt')]);
    expect(await screen.findByRole('alert')).toHaveTextContent(/both named/);
    expect(server.state.uploads).toEqual([]);
  });
});

describe('CloudConverterView', () => {
  it('uploads, picks a target, converts and offers the download', async () => {
    const user = userEvent.setup();
    render(<CloudConverterView />);
    await user.upload(screen.getByTestId('cloud-file-input'), [file('red.png', 10, 'image/png')]);
    await user.click(await screen.findByRole('radio', { name: 'JPG' }));
    await user.click(screen.getByRole('button', { name: /convert 1 file/i }));
    const link = await screen.findByRole('link', { name: /red\.jpg/ });
    expect(link.getAttribute('href')).toBe('/api/cloud/jobs/job-1/files/out-1/download');
    expect(server.state.convertBody).toEqual({ target_format: 'JPG', conversion_mode: null });
    expectOnlyCloudCalls();
  });

  it('deletes the job files on request', async () => {
    const user = userEvent.setup();
    render(<CloudConverterView />);
    await user.upload(screen.getByTestId('cloud-file-input'), [file('red.png', 10, 'image/png')]);
    await user.click(await screen.findByRole('button', { name: /delete files now/i }));
    await waitFor(() => expect(server.calls.some((c) => c.method === 'DELETE')).toBe(true));
    expect(await screen.findByTestId('cloud-file-picker')).toBeInTheDocument();
  });
});

describe('CloudJobsView', () => {
  it('lists only what the server returns for this user', async () => {
    await server.fetchImpl('/api/cloud/jobs', { method: 'POST', body: JSON.stringify({ kind: 'organizer' }) });
    render(<CloudJobsView />);
    expect(await screen.findAllByTestId('cloud-job-row')).toHaveLength(1);
  });
});

describe('WorkspaceProvider runtime split', () => {
  function renderProvider(auth) {
    const fetchSpy = vi.fn(async () => ({ ok: false, status: 503, json: async () => ({}), headers: { get: () => null } }));
    vi.stubGlobal('fetch', fetchSpy);
    render(
      <AuthContext.Provider value={{ status: 'authenticated', ...auth }}>
        <WorkspaceProvider>
          <span>workspace</span>
        </WorkspaceProvider>
      </AuthContext.Provider>,
    );
    return fetchSpy;
  }

  it('never calls a local backend in cloud mode', async () => {
    const fetchSpy = renderProvider({ isDesktop: false, capabilities: { runtime_mode: 'cloud' } });
    expect(await screen.findByText('workspace')).toBeInTheDocument();
    await new Promise((r) => setTimeout(r, 50));
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it('still checks the local backend outside cloud mode (control)', async () => {
    const fetchSpy = renderProvider({ isDesktop: true, capabilities: { runtime_mode: 'desktop' } });
    await waitFor(() => expect(fetchSpy).toHaveBeenCalled());
    expect(String(fetchSpy.mock.calls[0][0])).toMatch(/\/health$/);
  });
});
