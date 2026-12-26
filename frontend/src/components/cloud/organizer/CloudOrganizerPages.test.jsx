import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useState } from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { setCsrfToken } from '../../../services/authApi';
import { batchFromFiles, batchFromFolderInput, readDirectoryHandle, readDrop } from '../../../services/browserFolders';
import { declareAllFolders } from '../../../services/cloudApi';
import { WorkspaceContext } from '../../../context/workspaceStore';
import { createFakeCloudServer } from '../cloudTestServer';
import CloudOrganizerProvider from './CloudOrganizerProvider';
import { BATCH_STORAGE_KEY, CloudOrganizerContext } from './cloudOrganizerStore';
import CloudFileOrganizerPage from './CloudFileOrganizerPage';
import CloudDuplicateReviewPage from './CloudDuplicateReviewPage';
import CloudEmptySectionPage from './CloudEmptySectionPage';
import Sidebar from '../../Sidebar';
import FileOrganizer from '../../FileOrganizer';

// Full upload-to-export journeys over 60+ plan rows with per-keystroke typing take ~4-6 s in
// jsdom, close to Vitest's 5 s default; give them explicit headroom so load does not fail them.
const HEAVY_TEST_MS = 15000;

// ── fixtures ──────────────────────────────────────────────────────────────────

function planEntry(path, action, extra = {}) {
  const filename = path.split('/').pop();
  return {
    filename,
    original_path: path,
    destination_folder: extra.destination_folder || 'Documents',
    proposed_action: action,
    category: extra.category || 'Documents',
    size_formatted: '10 B',
    size_bytes: 10,
    ...extra,
  };
}

function scanFile(path, extra = {}) {
  const name = path.split('/').pop();
  return { name, path, extension: `.${name.split('.').pop()}`, size_bytes: 10, size_formatted: '10 B', category: 'Documents', ...extra };
}

function makeAnalysis({ extraMoves = 0, emptyFolders = [] } = {}) {
  const entries = [
    planEntry('photo.png', 'MOVE', { destination_folder: 'Images', category: 'Images' }),
    planEntry('copy/a.txt', 'MOVE'),
    planEntry('report.pdf', 'CONFLICT', { conflict_reason: 'A file with this name already exists there.' }),
    planEntry('a.txt', 'KEEP_IN_PLACE'),
    ...Array.from({ length: extraMoves }, (_, i) => planEntry(`bulk/file-${String(i).padStart(3, '0')}.txt`, 'MOVE')),
  ];
  return {
    summary: {
      total_files: entries.length + 1,
      total_folders: 2,
      total_size_formatted: '1.0 KB',
      categories: [
        { category: 'Images', count: 1 },
        { category: 'Documents', count: entries.length },
      ],
    },
    files: [...entries.map((e) => scanFile(e.original_path, { category: e.category })), scanFile('empty.txt', { size_bytes: 0, size_formatted: '0 B' })],
    organization_plan: {
      entries,
      total_files: entries.length,
      move_count: entries.filter((e) => e.proposed_action === 'MOVE').length,
      conflict_count: 1,
      excluded_count: 0,
      already_organized_count: 1,
    },
    duplicates: {
      total_duplicate_groups: 1,
      groups: [
        {
          group_id: 'g1',
          file_hash: 'abcdef0123456789',
          copy_count: 2,
          file_size_formatted: '10 B',
          reclaimable_size_bytes: 10,
          reclaimable_size_formatted: '10 B',
          suggested_retained_path: 'a.txt',
          recommendation_reason: 'Shortest path kept.',
          files: [
            { name: 'a.txt', path: 'a.txt', size_bytes: 10, size_formatted: '10 B', is_suggested_retained: true },
            { name: 'a.txt', path: 'copy/a.txt', size_bytes: 10, size_formatted: '10 B', is_suggested_retained: false },
          ],
        },
      ],
    },
    empty_items: {
      empty_files: [{ name: 'empty.txt', path: 'empty.txt' }],
      empty_folders: emptyFolders.map((p) => ({ name: p.split('/').pop(), path: p, empty_subfolder_count: 0 })),
    },
  };
}

// The fake server reports as empty exactly the folders the page declared.
const analysisFromDeclared = (job, state) => makeAnalysis({ emptyFolders: state.folders[job.job_id] || [] });

function file(name, size = 10) {
  return new File([new Uint8Array(size)], name, { type: 'application/octet-stream' });
}

function fileHandle(name, size = 10) {
  return { kind: 'file', name, getFile: async () => file(name, size) };
}

function dirHandle(name, children) {
  return {
    kind: 'directory',
    name,
    async *values() {
      for (const c of children) yield c;
    },
  };
}

function fileEntry(name, size = 10) {
  return { isFile: true, isDirectory: false, name, file: (ok) => ok(file(name, size)) };
}

function dirEntry(name, children) {
  return {
    isFile: false,
    isDirectory: true,
    name,
    createReader() {
      let sent = false;
      return {
        readEntries(ok) {
          // children come in two batches, as browsers do for big folders
          let batch;
          if (!sent) {
            sent = true;
            batch = children.slice(0, 1);
            children = children.slice(1);
          } else {
            batch = children;
            children = [];
          }
          ok(batch);
        },
      };
    },
  };
}

// ── harness ───────────────────────────────────────────────────────────────────

let server;

function useServer(options = {}) {
  server = createFakeCloudServer({ analysis: makeAnalysis(), ...options });
  vi.stubGlobal('fetch', vi.fn(server.fetchImpl));
}

beforeEach(() => {
  window.sessionStorage.clear();
  setCsrfToken('csrf-test-token');
  useServer();
});

afterEach(() => {
  vi.unstubAllGlobals();
  delete window.showDirectoryPicker;
  setCsrfToken(null);
});

function expectOnlyCloudCalls() {
  for (const c of server.calls) {
    expect(c.url.startsWith('/api/cloud/')).toBe(true);
    expect(c.credentials).toBe('include');
    if (c.method !== 'GET') expect(c.headers['X-CSRF-Token']).toBe('csrf-test-token');
  }
}

function renderPage(Page) {
  return render(
    <CloudOrganizerProvider enabled>
      <Page />
    </CloudOrganizerProvider>,
  );
}

const PAGES = { organizer: CloudFileOrganizerPage, duplicates: CloudDuplicateReviewPage, empty: CloudEmptySectionPage };

function Switcher() {
  const [page, setPage] = useState('organizer');
  const Page = PAGES[page];
  return (
    <>
      {Object.keys(PAGES).map((p) => (
        <button key={p} type="button" onClick={() => setPage(p)}>
          {`go-${p}`}
        </button>
      ))}
      <Page key={page} />
    </>
  );
}

function renderAllPages() {
  return render(
    <CloudOrganizerProvider enabled>
      <Switcher />
    </CloudOrganizerProvider>,
  );
}

const exportCalls = () => server.calls.filter((c) => c.method === 'POST' && c.url.endsWith('/export'));

async function uploadBatch(user, files = [file('photo.png'), file('a.txt'), file('empty.txt', 0)]) {
  await user.upload(screen.getByTestId('cloud-file-input'), files);
  await screen.findByTestId('cloud-batch-bar');
}

// ── File Organizer ────────────────────────────────────────────────────────────

describe('web File Organizer page', () => {
  it('uploads, shows the plan with nothing preselected, and exports only the approved moves after confirmation', async () => {
    const user = userEvent.setup();
    renderPage(CloudFileOrganizerPage);
    await uploadBatch(user);

    expect(server.state.uploads.map((u) => u.name)).toEqual(['photo.png', 'a.txt', 'empty.txt']);
    const boxes = within(screen.getByTestId('organizer-plan-list')).getAllByRole('checkbox');
    expect(boxes).toHaveLength(2); // only MOVE entries can be approved
    for (const b of boxes) expect(b).not.toBeChecked();
    const exportButton = screen.getByRole('button', { name: /review & export \(0\)/i });
    expect(exportButton).toBeDisabled();
    expect(screen.getByText('Conflict (Skipped)')).toBeInTheDocument();
    expect(screen.getByText('A file with this name already exists there.')).toBeInTheDocument();

    await user.click(screen.getByRole('checkbox', { name: 'Approve moving photo.png' }));
    expect(screen.getByTestId('organizer-approval-summary')).toHaveTextContent('1 of 2 proposed moves approved');

    // Cancel: preview only, nothing exported
    await user.click(screen.getByRole('button', { name: /review & export \(1\)/i }));
    const dialog = await screen.findByRole('dialog', { name: /confirm organized export/i });
    expect(await within(dialog).findByText('organize/photo.png')).toBeInTheDocument();
    expect(within(dialog).getByText('TaskPilot-organized.zip')).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(exportCalls()).toHaveLength(0);
    expect(server.state.previewBodies.at(-1)).toEqual({
      approved_moves: ['photo.png'],
      approved_duplicates: [],
      approved_empty_files: [],
      approved_empty_folders: [],
      scope: 'organize',
    });

    // Confirm
    await user.click(screen.getByRole('button', { name: /review & export \(1\)/i }));
    await user.click(await screen.findByRole('button', { name: /build organized zip \(1\)/i }));
    const link = await screen.findByRole('link', { name: /download organized zip/i });
    expect(link.getAttribute('href')).toBe('/api/cloud/jobs/job-1/files/zip-organize/download');
    expect(server.state.exportBodies).toEqual([
      { approved_moves: ['photo.png'], approved_duplicates: [], approved_empty_files: [], scope: 'organize' },
    ]);
    expectOnlyCloudCalls();
  }, HEAVY_TEST_MS);

  it('filters, searches and pages the plan; select-all only covers proposed moves', async () => {
    useServer({ analysis: makeAnalysis({ extraMoves: 60 }) });
    const user = userEvent.setup();
    renderPage(CloudFileOrganizerPage);
    await uploadBatch(user);

    expect(screen.getByText(/Page 1 \/ 2/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /next/i }));
    expect(screen.getByText(/Page 2 \/ 2/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Conflicts (1)' }));
    expect(within(screen.getByTestId('organizer-plan-list')).getAllByText('report.pdf').length).toBeGreaterThan(0);
    expect(within(screen.getByTestId('organizer-plan-list')).queryAllByRole('checkbox')).toHaveLength(0);
    expect(screen.queryByText(/Page \d \/ \d/)).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'All (64)' }));
    await user.type(screen.getByRole('searchbox', { name: 'Search plan...' }), 'file-05');
    expect(within(screen.getByTestId('organizer-plan-list')).getAllByRole('checkbox')).toHaveLength(10);
    await user.click(screen.getByRole('button', { name: 'Select 10 Shown' }));
    expect(screen.getByTestId('organizer-approval-summary')).toHaveTextContent('10 of 62 proposed moves approved');

    await user.clear(screen.getByRole('searchbox', { name: 'Search plan...' }));
    await user.click(screen.getByRole('button', { name: 'Select All Moves' }));
    expect(screen.getByTestId('organizer-approval-summary')).toHaveTextContent('62 of 62 proposed moves approved');
    await user.click(screen.getByRole('button', { name: 'Clear Moves' }));
    expect(screen.getByTestId('organizer-approval-summary')).toHaveTextContent('0 of 62 proposed moves approved');
  }, HEAVY_TEST_MS);

  it('lists every uploaded file with category filters and a web-only details panel', async () => {
    const user = userEvent.setup();
    renderPage(CloudFileOrganizerPage);
    await uploadBatch(user);
    await user.click(screen.getByRole('tab', { name: /all uploaded files/i }));
    expect(screen.getByText('Uploaded Files (5)')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /^Images \(1\)$/ }));
    expect(screen.getByText('Uploaded Files (1)')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /photo\.png/ }));
    const details = screen.getByRole('dialog', { name: 'Details of photo.png' });
    expect(within(details).queryByRole('button', { name: /open file|convert/i })).not.toBeInTheDocument();
  });

  it('sorts the uploaded files (name, size, direction) without changing what is selected', async () => {
    const user = userEvent.setup();
    renderPage(CloudFileOrganizerPage);
    await uploadBatch(user);
    await user.click(screen.getByRole('tab', { name: /all uploaded files/i }));
    const order = () =>
      Array.from(screen.getByTestId('organizer-files-list').querySelectorAll('[data-flip-key]')).map((r) => r.dataset.flipKey);
    expect(order()).toEqual(['photo.png', 'copy/a.txt', 'report.pdf', 'a.txt', 'empty.txt']); // upload order
    await user.selectOptions(screen.getByRole('combobox', { name: /sort by/i }), 'size');
    expect(order()[0]).toBe('empty.txt');
    await user.selectOptions(screen.getByRole('combobox', { name: /sort by/i }), 'name');
    expect(order().at(-1)).toBe('report.pdf');
    await user.click(screen.getByRole('button', { name: /sorted ascending/i }));
    expect(order()[0]).toBe('report.pdf');
    expect(screen.getByRole('button', { name: /sorted descending/i })).toBeInTheDocument();
    expect(screen.getByTestId('organizer-approval-summary')).toHaveTextContent('0 of 2 proposed moves approved');
  });

  it('shows a floating toolbar for the approved moves that opens the same confirmation and clears', async () => {
    const user = userEvent.setup();
    renderPage(CloudFileOrganizerPage);
    await uploadBatch(user);
    expect(screen.queryByRole('toolbar', { name: 'Approved moves' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('checkbox', { name: 'Approve moving photo.png' }));
    await user.click(screen.getByRole('checkbox', { name: 'Approve moving copy/a.txt' }));
    const toolbar = screen.getByRole('toolbar', { name: 'Approved moves' });
    expect(toolbar).toHaveTextContent('2 moves selected');
    expect(within(toolbar).getByTestId('selection-stack').dataset.stack).toBe('2');
    await user.click(within(toolbar).getByRole('button', { name: 'Review selection' }));
    expect(await screen.findByRole('dialog', { name: /confirm organized export/i })).toBeInTheDocument();
    expect(exportCalls()).toHaveLength(0); // opening the review exports nothing
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    await user.click(within(screen.getByRole('toolbar', { name: 'Approved moves' })).getByRole('button', { name: 'Clear selection' }));
    expect(screen.queryByRole('toolbar', { name: 'Approved moves' })).not.toBeInTheDocument();
    expect(screen.getByTestId('organizer-approval-summary')).toHaveTextContent('0 of 2 proposed moves approved');
  });

  it('refuses an over-limit selection without creating a batch', async () => {
    useServer({ limits: { max_file_bytes: 50, max_batch_bytes: 80, max_files_per_job: 10 } });
    const user = userEvent.setup();
    renderPage(CloudFileOrganizerPage);
    await waitFor(() => expect(server.calls.some((c) => c.url.endsWith('/limits'))).toBe(true));
    await user.upload(screen.getByTestId('cloud-file-input'), [file('a.bin', 40), file('b.bin', 41)]);
    expect(await screen.findByRole('alert')).toHaveTextContent(/at most/);
    expect(server.calls.some((c) => c.method === 'POST')).toBe(false);
  });

  it('refuses two files with the same name from a flat selection', async () => {
    const user = userEvent.setup();
    renderPage(CloudFileOrganizerPage);
    await user.upload(screen.getByTestId('cloud-file-input'), [file('same.txt'), file('same.txt')]);
    expect(await screen.findByRole('alert')).toHaveTextContent(/both named/);
    expect(server.state.uploads).toEqual([]);
  });

  it('keeps going past a refused file and says which one was skipped', async () => {
    useServer({ uploadReject: (name) => (name === 'a.txt' ? { status: 413, detail: 'Too large.' } : null) });
    const user = userEvent.setup();
    renderPage(CloudFileOrganizerPage);
    await uploadBatch(user);
    expect(screen.getByTestId('cloud-skipped-files')).toHaveTextContent('a.txt: Too large.');
    expect(server.state.uploads.map((u) => u.name)).toEqual(['photo.png', 'empty.txt']);
  });

  it('shows the server error and keeps the page usable when the ZIP fails', async () => {
    useServer({ exportFail: () => true });
    const user = userEvent.setup();
    renderPage(CloudFileOrganizerPage);
    await uploadBatch(user);
    await user.click(screen.getByRole('checkbox', { name: 'Approve moving photo.png' }));
    await user.click(screen.getByRole('button', { name: /review & export \(1\)/i }));
    await user.click(await screen.findByRole('button', { name: /build organized zip/i }));
    expect(await screen.findByText('The ZIP could not be built.')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /download organized zip/i })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /review & export \(1\)/i })).toBeEnabled();
  });

  it('restores the batch after a reload with nothing selected', async () => {
    const user = userEvent.setup();
    const first = renderPage(CloudFileOrganizerPage);
    await uploadBatch(user);
    await user.click(screen.getByRole('checkbox', { name: 'Approve moving photo.png' }));
    first.unmount();
    expect(JSON.parse(window.sessionStorage.getItem(BATCH_STORAGE_KEY))).toMatchObject({ jobId: 'job-1', source: 'files', foldersKnown: false });

    renderPage(CloudFileOrganizerPage);
    expect(await screen.findByTestId('cloud-batch-bar')).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'Approve moving photo.png' })).not.toBeChecked();
    expect(server.state.uploads).toHaveLength(3); // nothing uploaded again
  });

  it('lists earlier batches that can be reopened', async () => {
    const user = userEvent.setup();
    const first = renderPage(CloudFileOrganizerPage);
    await uploadBatch(user);
    first.unmount();
    window.sessionStorage.clear();
    renderPage(CloudFileOrganizerPage);
    const recent = await screen.findByTestId('cloud-recent-batches');
    await user.click(within(recent).getByRole('button', { name: 'Open' }));
    expect(await screen.findByTestId('cloud-batch-bar')).toBeInTheDocument();
    expect(server.calls.some((c) => c.url.includes('/jobs?kind=organizer'))).toBe(true);
  });
});

// ── Duplicate Review ──────────────────────────────────────────────────────────

describe('web Duplicate Review page', () => {
  it('shows groups with names and sizes, protects the kept copy, and exports only the chosen copies', async () => {
    const user = userEvent.setup();
    renderPage(CloudDuplicateReviewPage);
    await uploadBatch(user);

    const groups = screen.getByTestId('duplicate-groups');
    expect(within(groups).getByText('a.txt')).toBeInTheDocument();
    expect(within(groups).getByText(/2 copies · 10 B each/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /review & export \(0\)/i })).toBeDisabled();

    await user.click(within(groups).getByRole('button', { expanded: false }));
    expect(screen.getByText('(Kept Original — Protected)')).toBeInTheDocument();
    const boxes = within(groups).getAllByRole('checkbox');
    expect(boxes).toHaveLength(1); // the kept original has no checkbox
    expect(boxes[0]).not.toBeChecked();
    await user.click(screen.getByRole('checkbox', { name: 'Select duplicate copy copy/a.txt' }));
    expect(screen.getByTestId('duplicates-selection-summary')).toHaveTextContent('1 of 1 redundant copies selected');

    await user.click(screen.getByRole('button', { name: /review & export \(1\)/i }));
    const dialog = await screen.findByRole('dialog', { name: /confirm duplicates export/i });
    expect(await within(dialog).findByText('duplicates/copy/a.txt')).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: /build duplicates zip/i }));
    const link = await screen.findByRole('link', { name: /download duplicates zip/i });
    expect(link.getAttribute('href')).toBe('/api/cloud/jobs/job-1/files/zip-duplicates/download');
    expect(server.state.exportBodies).toEqual([
      { approved_moves: [], approved_duplicates: ['copy/a.txt'], approved_empty_files: [], scope: 'duplicates' },
    ]);
  });

  it('says so when there are no duplicates', async () => {
    useServer({ analysis: { ...makeAnalysis(), duplicates: { total_duplicate_groups: 0, groups: [] } } });
    const user = userEvent.setup();
    renderPage(CloudDuplicateReviewPage);
    await uploadBatch(user);
    expect(screen.getByText('No duplicate files found.')).toBeInTheDocument();
  });
});

// ── Empty Section ─────────────────────────────────────────────────────────────

describe('web Empty Section page', () => {
  it('finds empty folders through the directory picker and exports only the approved items', async () => {
    window.showDirectoryPicker = vi.fn(async () =>
      dirHandle('Picked', [
        fileHandle('notes.txt'),
        fileHandle('empty.txt', 0),
        dirHandle('Blank', []),
        dirHandle('Archive', [dirHandle('2024', [])]),
        dirHandle('docs', [fileHandle('a.txt')]),
      ]),
    );
    useServer({ analysis: analysisFromDeclared });
    const user = userEvent.setup();
    renderPage(CloudEmptySectionPage);
    expect(screen.getByTestId('folder-support-notice')).toHaveTextContent(/lists every sub-folder/);

    await user.click(screen.getByRole('button', { name: 'Choose Folder' }));
    await screen.findByTestId('cloud-batch-bar');
    expect(window.showDirectoryPicker).toHaveBeenCalledWith({ mode: 'read' });
    expect(server.state.uploads.map((u) => u.name)).toEqual(['notes.txt', 'empty.txt', 'docs/a.txt']);
    expect(server.state.folders['job-1']).toEqual(['Blank', 'Archive/2024']);
    expect(screen.queryByTestId('empty-folders-unknown')).not.toBeInTheDocument();
    expect(screen.getByTestId('cloud-batch-bar')).toHaveTextContent('Picked');

    const folders = screen.getByTestId('empty-folders-list');
    for (const b of within(folders).getAllByRole('checkbox')) expect(b).not.toBeChecked();
    await user.click(screen.getByRole('checkbox', { name: 'Select empty folder Blank' }));
    await user.click(screen.getByRole('checkbox', { name: 'Select empty file empty.txt' }));
    expect(screen.getByTestId('empty-selection-summary')).toHaveTextContent('1 of 1 empty files and 1 of 2 empty folders selected');

    await user.click(screen.getByRole('button', { name: /review & export \(2\)/i }));
    const dialog = await screen.findByRole('dialog', { name: /confirm empty-items export/i });
    expect(await within(dialog).findByText('Empty Section/Empty Folders/Blank/')).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: /build empty-items zip/i }));
    await screen.findByRole('link', { name: /download empty-items zip/i });
    expect(server.state.exportBodies).toEqual([
      { approved_moves: [], approved_duplicates: [], approved_empty_files: ['empty.txt'], approved_empty_folders: ['Blank'], scope: 'empty' },
    ]);
    expectOnlyCloudCalls();
  });

  it('does not claim to find empty folders from a plain file upload', async () => {
    const user = userEvent.setup();
    renderPage(CloudEmptySectionPage);
    expect(screen.getByTestId('folder-support-notice')).toHaveTextContent(/only reports folders that contain files/);
    await uploadBatch(user);
    expect(screen.getByTestId('empty-folders-unknown')).toHaveTextContent('as individual files');
    expect(screen.queryByTestId('empty-folders-list')).not.toBeInTheDocument();
    expect(screen.getByText('Not checked')).toBeInTheDocument();
    expect(server.calls.some((c) => c.url.endsWith('/folders'))).toBe(false);
  });

  it("explains that the browser's folder upload cannot report empty folders", async () => {
    const user = userEvent.setup();
    renderPage(CloudEmptySectionPage);
    const a = file('a.txt');
    Object.defineProperty(a, 'webkitRelativePath', { value: 'Picked/sub/a.txt' });
    await user.upload(screen.getByTestId('cloud-folder-input'), [a]);
    await screen.findByTestId('cloud-batch-bar');
    expect(server.state.uploads.map((u) => u.name)).toEqual(['sub/a.txt']);
    expect(screen.getByTestId('empty-folders-unknown')).toHaveTextContent("browser's folder upload");
  });

  it('a picked folder holding only empty folders is still checked', async () => {
    window.showDirectoryPicker = vi.fn(async () => dirHandle('Old', [dirHandle('Blank', [])]));
    useServer({ analysis: analysisFromDeclared });
    const user = userEvent.setup();
    renderPage(CloudEmptySectionPage);
    await user.click(screen.getByRole('button', { name: 'Choose Folder' }));
    await screen.findByTestId('cloud-batch-bar');
    expect(server.state.uploads).toEqual([]);
    expect(server.state.folders['job-1']).toEqual(['Blank']);
    expect(screen.getByRole('checkbox', { name: 'Select empty folder Blank' })).toBeInTheDocument();
  });

  it('a cancelled directory picker changes nothing', async () => {
    window.showDirectoryPicker = vi.fn(async () => {
      throw new DOMException('cancelled', 'AbortError');
    });
    const user = userEvent.setup();
    renderPage(CloudEmptySectionPage);
    await user.click(screen.getByRole('button', { name: 'Choose Folder' }));
    await waitFor(() => expect(window.showDirectoryPicker).toHaveBeenCalled());
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(server.calls.some((c) => c.method === 'POST')).toBe(false);
  });
});

// ── the three pages together ──────────────────────────────────────────────────

describe('pages share one batch but keep their own selections and ZIPs', () => {
  it('exports each page selection on its own, never another page items', async () => {
    const user = userEvent.setup();
    renderAllPages();
    await uploadBatch(user);
    await user.click(screen.getByRole('checkbox', { name: 'Approve moving photo.png' }));

    await user.click(screen.getByRole('button', { name: 'go-duplicates' }));
    expect(screen.getByTestId('cloud-batch-bar')).toBeInTheDocument(); // same batch, no new upload
    await user.click(within(screen.getByTestId('duplicate-groups')).getByRole('button', { expanded: false }));
    await user.click(screen.getByRole('checkbox', { name: 'Select duplicate copy copy/a.txt' }));

    await user.click(screen.getByRole('button', { name: 'go-empty' }));
    await user.click(screen.getByRole('checkbox', { name: 'Select empty file empty.txt' }));

    // Duplicate Review exports only its copy
    await user.click(screen.getByRole('button', { name: 'go-duplicates' }));
    expect(screen.getByText('1 selected')).toBeInTheDocument(); // kept while away
    await user.click(within(screen.getByTestId('duplicate-groups')).getByRole('button', { expanded: false }));
    expect(screen.getByRole('checkbox', { name: 'Select duplicate copy copy/a.txt' })).toBeChecked();
    await user.click(screen.getByRole('button', { name: /review & export \(1\)/i }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByText('duplicates/copy/a.txt');
    expect(within(dialog).queryByText(/photo\.png|empty\.txt/)).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: /build duplicates zip/i }));
    await screen.findByRole('link', { name: /download duplicates zip/i });

    // The organizer page still has its own approval and builds its own ZIP
    await user.click(screen.getByRole('button', { name: 'go-organizer' }));
    expect(screen.getByRole('checkbox', { name: 'Approve moving photo.png' })).toBeChecked();
    expect(screen.queryByRole('link', { name: /download duplicates zip/i })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /review & export \(1\)/i }));
    await user.click(await screen.findByRole('button', { name: /build organized zip/i }));
    await screen.findByRole('link', { name: /download organized zip/i });

    expect(server.state.exportBodies.map((b) => b.scope)).toEqual(['duplicates', 'organize']);
    expect(server.state.exportBodies[0]).toMatchObject({ approved_moves: [], approved_duplicates: ['copy/a.txt'], approved_empty_files: [] });
    expect(server.state.exportBodies[1]).toMatchObject({ approved_moves: ['photo.png'], approved_duplicates: [], approved_empty_files: [] });

    // Both ZIPs stay available, each on its own page
    await user.click(screen.getByRole('button', { name: 'go-duplicates' }));
    expect(screen.getByRole('link', { name: /download duplicates zip/i })).toBeInTheDocument();
    expect(server.state.uploads).toHaveLength(3);
  });

  it('a preview the server refuses cannot be confirmed', async () => {
    const user = userEvent.setup();
    renderPage(CloudFileOrganizerPage);
    await uploadBatch(user);
    // Make the fake server lose the analysis, as after expiry: the preview is refused.
    server.state.jobs['job-1'].result = null;
    await user.click(screen.getByRole('checkbox', { name: 'Approve moving photo.png' }));
    await user.click(screen.getByRole('button', { name: /review & export \(1\)/i }));
    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Analyze the batch before exporting.');
    expect(within(dialog).getByRole('button', { name: /build organized zip/i })).toBeDisabled();
    expect(exportCalls()).toHaveLength(0);
  });
});

// ── browser folder reading ────────────────────────────────────────────────────

describe('browser folder reading', () => {
  it('reads a dropped folder with its empty sub-folders, without the folder name', async () => {
    const root = dirEntry('Picked', [fileEntry('a.txt'), dirEntry('Blank', []), dirEntry('sub', [fileEntry('b.txt'), dirEntry('deep', [])])]);
    const batch = await readDrop({ roots: [root], files: null });
    expect(batch).toMatchObject({ source: 'drop', rootName: 'Picked', foldersKnown: true, emptyFolders: ['Blank', 'sub/deep'], folderCount: 3 });
    expect(batch.entries.map((e) => e.name)).toEqual(['a.txt', 'sub/b.txt']);
  });

  it('keeps top-level names when several items are dropped', async () => {
    const batch = await readDrop({ roots: [fileEntry('loose.txt'), dirEntry('Empty', [])], files: null });
    expect(batch.entries.map((e) => e.name)).toEqual(['loose.txt']);
    expect(batch.emptyFolders).toEqual(['Empty']);
    expect(batch.foldersKnown).toBe(true);
  });

  it('dropped files alone carry no folder information', async () => {
    const batch = await readDrop({ roots: [fileEntry('x.txt')], files: null });
    expect(batch.foldersKnown).toBe(false);
    const plain = await readDrop({ roots: null, files: [file('y.txt')] });
    expect(plain).toMatchObject({ source: 'files', foldersKnown: false });
  });

  it('reads a directory handle', async () => {
    const batch = await readDirectoryHandle(dirHandle('R', [fileHandle('a.txt'), dirHandle('e', [])]));
    expect(batch).toMatchObject({ source: 'directory-picker', rootName: 'R', foldersKnown: true, emptyFolders: ['e'] });
    expect(batch.entries.map((e) => e.name)).toEqual(['a.txt']);
  });

  it('plain and folder-input selections never claim to know empty folders', () => {
    expect(batchFromFiles([file('a.txt')])).toMatchObject({ foldersKnown: false, emptyFolders: [] });
    const f = file('a.txt');
    Object.defineProperty(f, 'webkitRelativePath', { value: 'Top/x/y/a.txt' });
    expect(batchFromFolderInput([f])).toMatchObject({ foldersKnown: false, rootName: 'Top', folderCount: 2 });
    expect(batchFromFolderInput([f]).entries[0].name).toBe('x/y/a.txt');
  });

  it('sends large folder lists in parts the server accepts', async () => {
    useServer();
    await server.fetchImpl('/api/cloud/jobs', { method: 'POST', body: JSON.stringify({ kind: 'organizer' }) });
    const paths = Array.from({ length: 12 }, (_, i) => `f${i}`);
    const total = await declareAllFolders('job-1', paths, { chunkSize: 5 });
    expect(total).toEqual({ declared: 12, refused: 0 });
    expect(server.calls.filter((c) => c.url.endsWith('/folders'))).toHaveLength(3);
  });
});

// ── provider, sidebar and desktop ─────────────────────────────────────────────

function workspaceValue(overrides = {}) {
  const fn = () => vi.fn();
  return {
    activeNav: 'file-organizer',
    navigateToSection: fn(),
    selectedFolder: '',
    setSelectedFolder: fn(),
    quickFolders: [],
    includeSubfolders: true,
    setIncludeSubfolders: fn(),
    openingPicker: false,
    scanning: false,
    scanSeconds: 0,
    scanProgress: null,
    scanResult: null,
    lastScanAt: null,
    error: null,
    setError: fn(),
    selectedMoves: {},
    setSelectedMoves: fn(),
    selectedReviewDuplicates: {},
    setSelectedReviewDuplicates: fn(),
    selectedEmptyFiles: {},
    setSelectedEmptyFiles: fn(),
    selectedEmptyFolders: {},
    setSelectedEmptyFolders: fn(),
    executing: false,
    executingReview: false,
    executingEmptyReview: false,
    executionResult: null,
    setExecutionResult: fn(),
    activeExecJob: null,
    executionJobsList: [],
    resumingJobId: null,
    rollingBackId: null,
    rollbackResult: null,
    dismissedRollbackIds: [],
    dismissRollbackNotification: fn(),
    sessionsList: [],
    loadingHistory: false,
    historyError: null,
    refreshHistory: fn(),
    handleOpenPicker: fn(),
    handleSelectQuickFolder: fn(),
    handleScan: fn(),
    handleClear: fn(),
    handleExecuteNormalOrganization: fn(),
    handlePreviewDuplicateReview: fn(),
    handleExecuteDuplicateReview: fn(),
    handlePreviewEmptyReview: fn(),
    handleExecuteEmptyReview: fn(),
    handleRollback: fn(),
    handleResumeJob: fn(),
    inspectedFile: null,
    setInspectedFile: fn(),
    openRadialWheelForFiles: fn(),
    converterShortcut: 'Ctrl+Shift+C',
    converterPaths: [],
    ...overrides,
  };
}

function desktopScan() {
  const a = makeAnalysis({ extraMoves: 60, emptyFolders: ['Blank'] });
  return {
    ...a,
    folder_path: 'C:\\synthetic\\folder',
    folder_name: 'folder',
    summary: { ...a.summary, categories: a.summary.categories.map((c) => ({ ...c, total_size_formatted: '1 KB' })) },
    duplicates: { ...a.duplicates, groups: a.duplicates.groups.map((g) => ({ ...g, files: g.files.map((f) => ({ ...f, extension: '.txt' })) })) },
    empty_items: { ...a.empty_items, total_empty_files: 1, total_empty_folders: 1 },
  };
}

describe('desktop is unchanged', () => {
  it('the provider makes no request when it is not enabled', async () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal('fetch', fetchSpy);
    window.sessionStorage.setItem(BATCH_STORAGE_KEY, JSON.stringify({ jobId: 'job-9' }));
    render(
      <CloudOrganizerProvider enabled={false}>
        <CloudOrganizerContext.Consumer>{(v) => <span>{v === null ? 'no store' : 'store'}</span>}</CloudOrganizerContext.Consumer>
      </CloudOrganizerProvider>,
    );
    await screen.findByText('no store');
    await new Promise((r) => setTimeout(r, 30));
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it('the desktop sidebar keeps its scan badges; the web sidebar shows the batch counts', () => {
    const scanResult = desktopScan();
    const { unmount } = render(
      <WorkspaceContext.Provider value={workspaceValue({ scanResult })}>
        <Sidebar />
      </WorkspaceContext.Provider>,
    );
    expect(screen.getByRole('button', { name: /File Organizer/ })).toHaveTextContent('62');
    expect(screen.getByRole('button', { name: /Empty Section/ })).toHaveTextContent('2');
    expect(screen.getByText('62 files indexed'.replace('62', String(scanResult.summary.total_files)))).toBeInTheDocument();
    unmount();

    const cloud = {
      job: { job_id: 'job-1' },
      meta: { rootName: 'Picked' },
      analysis: { summary: { total_files: 4 } },
      counts: { moves: 2, duplicateGroups: 1, duplicateCopies: 1, emptyFiles: 1, emptyFolders: 2 },
    };
    render(
      <WorkspaceContext.Provider value={workspaceValue({ scanResult })}>
        <CloudOrganizerContext.Provider value={cloud}>
          <Sidebar />
        </CloudOrganizerContext.Provider>
      </WorkspaceContext.Provider>,
    );
    expect(screen.getByRole('button', { name: /File Organizer/ })).toHaveTextContent(/File Organizer2$/);
    expect(screen.getByRole('button', { name: /Duplicate Review/ })).toHaveTextContent(/Duplicate Review1$/);
    expect(screen.getByRole('button', { name: /Empty Section/ })).toHaveTextContent(/Empty Section3$/);
    expect(screen.getByTestId('sidebar-cloud-batch')).toHaveTextContent('Picked');
    expect(screen.getByText('4 files uploaded')).toBeInTheDocument();
  });

  it('the desktop File Organizer still pages its plan and approves moves through the workspace', async () => {
    vi.stubGlobal('fetch', vi.fn());
    const setSelectedMoves = vi.fn();
    const user = userEvent.setup();
    render(
      <WorkspaceContext.Provider value={workspaceValue({ scanResult: desktopScan(), setSelectedMoves })}>
        <FileOrganizer defaultTab="preview" />
      </WorkspaceContext.Provider>,
    );
    expect(screen.getByText(/Page 1 \/ 2/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /next/i }));
    expect(screen.getByText(/Page 2 \/ 2/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Select All Moves' }));
    expect(setSelectedMoves).toHaveBeenCalled();
    expect(Object.keys(setSelectedMoves.mock.calls[0][0])).toHaveLength(62);
    expect(fetch).not.toHaveBeenCalled();
  });

  it('the desktop Duplicate Review and Empty Section keep their desktop actions', () => {
    vi.stubGlobal('fetch', vi.fn());
    const { unmount } = render(
      <WorkspaceContext.Provider value={workspaceValue({ activeNav: 'duplicate-review', scanResult: desktopScan() })}>
        <FileOrganizer defaultTab="duplicates" />
      </WorkspaceContext.Provider>,
    );
    expect(screen.getByRole('button', { name: /move selected to desktop/i })).toBeInTheDocument();
    unmount();
    render(
      <WorkspaceContext.Provider value={workspaceValue({ activeNav: 'empty-section', scanResult: desktopScan() })}>
        <FileOrganizer defaultTab="empty" />
      </WorkspaceContext.Provider>,
    );
    expect(screen.getByText('Empty Folders (1)')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /move selected \(0\)/i })).toBeInTheDocument();
  });
});
