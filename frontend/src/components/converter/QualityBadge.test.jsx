/**
 * Phase 5: PDF -> Word quality grade and the image-based exact-layout companion copy, in the
 * desktop completion view and the web converter.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import QualityBadge from './QualityBadge';
import { isExactLayoutName } from './qualityHelpers';
import ConversionCompleteView from './ConversionCompleteView';
import { setCsrfToken } from '../../services/authApi';
import { configureCloudPolling } from '../../services/cloudApi';
import { createFakeCloudServer } from '../cloud/cloudTestServer';
import CloudConverterView from '../cloud/CloudConverterView';

vi.mock('./OutputPreviewPanel', () => ({ default: () => <div data-testid="preview-stub" /> }));

const HIGH = { grade: 'high', label: 'High fidelity', summary: 'Text, reading order and structure checks passed.' };
const REVIEW = { grade: 'needs_review', label: 'Needs review', summary: 'Some text or layout problems were detected.' };

describe('QualityBadge', () => {
  it('shows the grade label with the summary as its tooltip', () => {
    render(<QualityBadge quality={HIGH} />);
    const badge = screen.getByLabelText('Conversion quality: High fidelity');
    expect(badge).toHaveTextContent('High fidelity');
    expect(badge.getAttribute('title')).toBe(HIGH.summary);
  });

  it('labels image-based output as not editable', () => {
    render(<QualityBadge quality={{ grade: 'image_based' }} />);
    expect(screen.getByText('Image-based (not editable)')).toBeInTheDocument();
  });

  it('renders nothing without a known grade', () => {
    const { container } = render(
      <>
        <QualityBadge quality={null} />
        <QualityBadge quality={{ grade: 'perfect' }} />
      </>,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('recognizes the exact-layout file name', () => {
    expect(isExactLayoutName('cv (exact layout).docx')).toBe(true);
    expect(isExactLayoutName('cv.docx')).toBe(false);
    expect(isExactLayoutName(undefined)).toBe(false);
  });
});

function desktopJob(item) {
  return {
    job_id: 'j1',
    status: 'COMPLETED',
    conversion_mode: 'editable',
    completed_count: 1,
    failed_count: 0,
    cancelled_count: 0,
    phase_label: 'Done',
    destination_dir: 'C:\\Out',
    warnings: [],
    items: [
      {
        index: 0,
        original_name: 'cv.pdf',
        source_format: 'PDF',
        target_format: 'DOCX',
        status: 'COMPLETED',
        output_path: 'C:\\Out\\cv.docx',
        output_size_bytes: 1000,
        warnings: [],
        ...item,
      },
    ],
  };
}

function saveAsAction(executeSaveAs = vi.fn()) {
  return {
    savingAs: false,
    saveFeedback: null,
    pendingOverwrite: null,
    executeSaveAs,
    confirmPendingOverwrite: vi.fn(),
    cancelPendingOverwrite: vi.fn(),
    clearSaveFeedback: vi.fn(),
  };
}

describe('ConversionCompleteView quality', () => {
  it('shows the quality grade and summary of a PDF -> Word item', () => {
    render(<ConversionCompleteView job={desktopJob({ quality: HIGH })} saveAsAction={saveAsAction()} />);
    expect(screen.getByLabelText('Conversion quality: High fidelity')).toBeInTheDocument();
    expect(screen.getByText(HIGH.summary)).toBeInTheDocument();
    expect(screen.queryByText(/exact layout/i)).toBeNull();
  });

  it('offers the exact-layout copy clearly labelled as image-based', async () => {
    const executeSaveAs = vi.fn();
    const job = desktopJob({
      quality: REVIEW,
      extra_outputs: [
        { path: 'C:\\Out\\cv (exact layout).docx', kind: 'exact_layout', label: 'Exact layout copy (image-based, not editable)' },
      ],
    });
    render(<ConversionCompleteView job={job} saveAsAction={saveAsAction(executeSaveAs)} />);
    expect(screen.getByLabelText('Conversion quality: Needs review')).toBeInTheDocument();
    expect(screen.getByText('cv (exact layout).docx')).toBeInTheDocument();
    expect(screen.getByText(/image-based, not editable/)).toBeInTheDocument();
    expect(screen.getByText(/its text cannot be edited/)).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Save As cv (exact layout).docx' }));
    expect(executeSaveAs).toHaveBeenCalledWith('C:\\Out\\cv (exact layout).docx');
  });

  it('keeps other conversions unchanged (no badge without a quality report)', () => {
    render(
      <ConversionCompleteView
        job={desktopJob({ source_format: 'PNG', target_format: 'JPG', output_path: 'C:\\Out\\a.jpg' })}
        saveAsAction={saveAsAction()}
      />,
    );
    expect(screen.queryByLabelText(/Conversion quality/)).toBeNull();
  });
});

describe('CloudConverterView quality', () => {
  const INSPECTION = {
    files: [{ file_id: 'in-1', name: 'cv.pdf', valid: true, source_format: 'PDF', size_formatted: '1 KB' }],
    compatible_targets: [{ target_format: 'DOCX', label: 'Word Document', short_label: 'DOCX', supported: true, mode_options: [] }],
    valid_count: 1,
  };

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

  it('shows the grade and marks the exact-layout copy as image-based', async () => {
    const server = createFakeCloudServer({
      inspection: INSPECTION,
      onConvert: () => ({
        status: 'COMPLETED',
        phase_label: '1 file(s) converted.',
        result: {
          items: [{ name: 'cv.pdf', status: 'COMPLETED', output_file_ids: ['d1', 'd2'], quality: REVIEW }],
          completed_count: 1,
          failed_count: 0,
        },
        outputs: [
          { file_id: 'd1', name: 'cv.docx', size_bytes: 100 },
          { file_id: 'd2', name: 'cv (exact layout).docx', size_bytes: 300 },
        ],
      }),
    });
    vi.stubGlobal('fetch', vi.fn(server.fetchImpl));
    const user = userEvent.setup();
    render(<CloudConverterView />);
    await user.upload(screen.getByTestId('cloud-file-input'), [new File([new Uint8Array(10)], 'cv.pdf')]);
    await user.click(await screen.findByRole('radio', { name: 'DOCX' }));
    await user.click(screen.getByRole('button', { name: /convert 1 file/i }));
    const result = await screen.findByTestId('cloud-converter-result');
    expect(within(result).getByLabelText('Conversion quality: Needs review')).toBeInTheDocument();
    expect(within(result).getByText(REVIEW.summary)).toBeInTheDocument();
    expect(within(result).getByText(/Exact layout copy: image-based, text not editable/)).toBeInTheDocument();
    expect(within(result).getByRole('link', { name: /cv \(exact layout\)\.docx/ })).toBeInTheDocument();
  });
});
