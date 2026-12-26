/**
 * Converter reliability (Phase 2), web converter view: every output of a multi-page
 * conversion, mixed batches, polling failures that never leave an endless spinner,
 * and releasing jobs from "Choose other files" / "Convert more files".
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { setCsrfToken } from '../../services/authApi';
import { configureCloudPolling } from '../../services/cloudApi';
import { createFakeCloudServer } from './cloudTestServer';
import CloudConverterView from './CloudConverterView';

const INSPECTION = {
  files: [{ file_id: 'in-1', name: 'report.pdf', valid: true, source_format: 'PDF', size_formatted: '1 KB' }],
  compatible_targets: [{ target_format: 'PNG', label: 'PNG Image', short_label: 'PNG', supported: true, mode_options: [] }],
  valid_count: 1,
};

const THREE_PAGES = {
  status: 'COMPLETED',
  phase_label: '1 file(s) converted.',
  result: {
    items: [{ name: 'report.pdf', status: 'COMPLETED', output_file_id: 'p1', output_file_ids: ['p1', 'p2', 'p3'] }],
    completed_count: 1,
    failed_count: 0,
  },
  outputs: [1, 2, 3].map((n) => ({ file_id: `p${n}`, name: `report_page_${n}.png`, size_bytes: 100 })),
};

function file(name, size = 10) {
  return new File([new Uint8Array(size)], name);
}

let server;

function useServer(options = {}) {
  server = createFakeCloudServer({ inspection: INSPECTION, ...options });
  vi.stubGlobal('fetch', vi.fn(server.fetchImpl));
  return server;
}

async function uploadAndConvert(user, names = ['report.pdf']) {
  render(<CloudConverterView />);
  await user.upload(screen.getByTestId('cloud-file-input'), names.map((n) => file(n)));
  await user.click(await screen.findByRole('radio', { name: 'PNG' }));
  await user.click(screen.getByRole('button', { name: /convert 1 file/i }));
}

beforeEach(() => {
  window.sessionStorage.clear();
  setCsrfToken('csrf-test-token');
  configureCloudPolling({ intervalMs: 1, maxIntervalMs: 2, retryDelaysMs: [1, 1] });
});

afterEach(() => {
  configureCloudPolling(null);
  vi.unstubAllGlobals();
  setCsrfToken(null);
});

describe('CloudConverterView outputs', () => {
  it('lists every page of a multi-page conversion and offers them all as one ZIP', async () => {
    useServer({ onConvert: () => THREE_PAGES });
    const user = userEvent.setup();
    await uploadAndConvert(user);
    const result = await screen.findByTestId('cloud-converter-result');
    for (const n of [1, 2, 3]) {
      const link = within(result).getByRole('link', { name: new RegExp(`report_page_${n}\\.png`) });
      expect(link.getAttribute('href')).toBe(`/api/cloud/jobs/job-1/files/p${n}/download`);
    }
    const all = within(result).getByRole('link', { name: /download all \(3 files, zip\)/i });
    expect(all.getAttribute('href')).toBe('/api/cloud/jobs/job-1/outputs.zip');
    expect(within(result).getAllByRole('button', { name: /^preview report_page_/i })).toHaveLength(3);
  });

  it('shows failed and skipped files with their reasons', async () => {
    useServer({
      onConvert: () => ({
        status: 'PARTIAL',
        phase_label: '1 converted, 1 failed.',
        result: {
          items: [
            { name: 'report.pdf', status: 'COMPLETED', output_file_ids: ['p1'] },
            { name: 'huge.pdf', status: 'FAILED', error_code: 'timeout', error_message: 'This file took too long to convert.' },
            { name: 'broken.png', status: 'SKIPPED', error_code: 'invalid', error_message: 'Image file appears corrupted or unreadable.' },
          ],
        },
        outputs: [{ file_id: 'p1', name: 'report.png', size_bytes: 10 }],
      }),
    });
    const user = userEvent.setup();
    await uploadAndConvert(user);
    const result = await screen.findByTestId('cloud-converter-result');
    expect(within(result).getByText('This file took too long to convert.')).toBeInTheDocument();
    expect(within(result).getByText(/Skipped: Image file appears corrupted/)).toBeInTheDocument();
    expect(within(result).queryByRole('link', { name: /download all/i })).toBeNull();
  });
});

describe('CloudConverterView intake', () => {
  it('skips unsupported, empty and refused files and converts the rest', async () => {
    useServer({ uploadReject: (name) => (name === 'odd.png' ? { status: 415, detail: 'This file type is not accepted.' } : null) });
    const user = userEvent.setup({ applyAccept: false });
    render(<CloudConverterView />);
    await user.upload(screen.getByTestId('cloud-file-input'), [file('report.pdf'), file('tool.exe'), file('empty.txt', 0), file('odd.png')]);
    expect(await screen.findByRole('radio', { name: 'PNG' })).toBeInTheDocument();
    expect(server.state.uploads.map((u) => u.name)).toEqual(['report.pdf']);
    const notice = screen.getByTestId('cloud-skipped-files');
    expect(notice).toHaveTextContent('3 files were not added');
    expect(notice).toHaveTextContent("tool.exe: .exe files can't be converted.");
    expect(notice).toHaveTextContent('empty.txt: The file is empty.');
    expect(notice).toHaveTextContent('odd.png: This file type is not accepted.');
  });

  it('creates no job when nothing in the selection can be converted', async () => {
    useServer();
    const user = userEvent.setup({ applyAccept: false });
    render(<CloudConverterView />);
    await user.upload(screen.getByTestId('cloud-file-input'), [file('a.exe'), file('b.zip')]);
    expect(await screen.findByRole('alert')).toHaveTextContent(/none of the selected files can be converted/i);
    expect(server.calls.some((c) => c.method === 'POST')).toBe(false);
  });

  it('deletes the job when the server refuses every file', async () => {
    useServer({ uploadReject: () => ({ status: 415, detail: 'Refused.' }) });
    const user = userEvent.setup();
    render(<CloudConverterView />);
    await user.upload(screen.getByTestId('cloud-file-input'), [file('a.png')]);
    expect(await screen.findByRole('alert')).toHaveTextContent(/none of the selected files could be uploaded/i);
    await waitFor(() => expect(server.calls.some((c) => c.method === 'DELETE')).toBe(true));
    expect(screen.getByTestId('cloud-file-picker')).toBeInTheDocument();
  });

  it('offers every backend format in the file picker, preferring the server list', async () => {
    useServer();
    const { unmount } = render(<CloudConverterView />);
    const accept = screen.getByTestId('cloud-file-input').getAttribute('accept');
    for (const ext of ['.svg', '.xlsm', '.ppt', '.log', '.xml', '.pdf', '.pptx', '.docx']) expect(accept.split(',')).toContain(ext);
    unmount();

    useServer({ limits: { max_file_bytes: 1000, max_batch_bytes: 5000, max_files_per_job: 10, converter_extensions: ['.png', '.pdf'] } });
    render(<CloudConverterView />);
    await waitFor(() => expect(screen.getByTestId('cloud-file-input').getAttribute('accept')).toBe('.png,.pdf'));
  });
});

describe('CloudConverterView polling', () => {
  it('rides out a few failed status checks', async () => {
    useServer({
      onConvert: () => ({ ...THREE_PAGES, status: 'PROCESSING', phase_label: 'Converting...' }),
      jobGet: (job, n, json) => {
        if (n === 1) throw new TypeError('Failed to fetch');
        if (n === 2) return json(503, {});
        Object.assign(job, THREE_PAGES);
        return null;
      },
    });
    const user = userEvent.setup();
    await uploadAndConvert(user);
    expect(await screen.findByTestId('cloud-converter-result')).toBeInTheDocument();
    expect(screen.queryByTestId('cloud-converter-stalled')).toBeNull();
  });

  it('stops spinning when status checks keep failing, and can check again', async () => {
    let online = false;
    useServer({
      onConvert: () => ({ status: 'PROCESSING', phase_label: 'Converting 1 file(s) to PNG...' }),
      jobGet: (job, n, json) => {
        if (!online) return json(503, {});
        Object.assign(job, THREE_PAGES);
        return null;
      },
    });
    const user = userEvent.setup();
    await uploadAndConvert(user);
    const stalled = await screen.findByTestId('cloud-converter-stalled');
    expect(stalled).toHaveTextContent(/may still be running/i);
    expect(screen.getByRole('alert')).toHaveTextContent(/lost contact/i);

    online = true;
    await user.click(within(stalled).getByRole('button', { name: /check again/i }));
    expect(await screen.findByTestId('cloud-converter-result')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('follows a conversion that started although the convert request got no answer', async () => {
    useServer({
      onConvert: () => THREE_PAGES,
      convertError: () => {
        throw new TypeError('Failed to fetch');
      },
    });
    const user = userEvent.setup();
    await uploadAndConvert(user);
    expect(await screen.findByTestId('cloud-converter-result')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('reports a failed job with its message', async () => {
    useServer({
      onConvert: () => ({
        status: 'FAILED',
        phase_label: '0 converted, 1 failed.',
        error_message: 'This file needs more memory than the converter has. Try a smaller or simpler file.',
        result: { items: [{ name: 'report.pdf', status: 'FAILED', error_code: 'memory', error_message: 'This file needs more memory than the converter has. Try a smaller or simpler file.' }] },
      }),
    });
    const user = userEvent.setup();
    await uploadAndConvert(user);
    expect(await screen.findByRole('alert')).toHaveTextContent(/needs more memory/);
    expect(screen.getByTestId('cloud-converter-result')).toBeInTheDocument();
  });
});

describe('CloudConverterView job release', () => {
  it('"Choose other files" deletes the unconverted job', async () => {
    useServer();
    const user = userEvent.setup();
    render(<CloudConverterView />);
    await user.upload(screen.getByTestId('cloud-file-input'), [file('report.pdf')]);
    await user.click(await screen.findByRole('button', { name: /choose other files/i }));
    await waitFor(() => expect(server.calls.some((c) => c.method === 'DELETE' && c.url.endsWith('/jobs/job-1'))).toBe(true));
    expect(screen.getByTestId('cloud-file-picker')).toBeInTheDocument();
  });

  it('"Convert more files" starts over and keeps the finished results downloadable', async () => {
    useServer({ onConvert: () => THREE_PAGES });
    const user = userEvent.setup();
    await uploadAndConvert(user);
    await screen.findByTestId('cloud-converter-result');
    await user.click(screen.getByRole('button', { name: /convert more files/i }));
    expect(screen.getByTestId('cloud-file-picker')).toBeInTheDocument();
    expect(server.calls.some((c) => c.method === 'DELETE')).toBe(false);
    expect(window.sessionStorage.getItem('taskpilot.cloud.converterJob')).toBeNull();

    // a second batch gets a new job
    await user.upload(screen.getByTestId('cloud-file-input'), [file('report.pdf')]);
    await screen.findByRole('radio', { name: 'PNG' });
    expect(server.calls.filter((c) => c.method === 'POST' && c.url.endsWith('/api/cloud/jobs'))).toHaveLength(2);
  });
});
