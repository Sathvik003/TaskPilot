import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('../../services/localDataApi', () => ({
  getLegacySummary: vi.fn(),
  claimLegacyHistory: vi.fn(),
}));

import { claimLegacyHistory, getLegacySummary } from '../../services/localDataApi';
import LegacyHistoryClaim from './LegacyHistoryClaim';

const UNCLAIMED = { sessions: 28, operation_records: 65474, execution_jobs: 8, conversion_jobs: 9, conversion_history: 9 };
const NONE = { sessions: 0, operation_records: 0, execution_jobs: 0, conversion_jobs: 0, conversion_history: 0 };

function summary(overrides = {}) {
  return { unclaimed: UNCLAIMED, has_unclaimed: true, can_claim: true, ...overrides };
}

describe('LegacyHistoryClaim', () => {
  beforeEach(() => {
    vi.mocked(getLegacySummary).mockReset();
    vi.mocked(claimLegacyHistory).mockReset();
  });

  it('shows nothing when there is no unclaimed history', async () => {
    getLegacySummary.mockResolvedValue(summary({ unclaimed: NONE, has_unclaimed: false }));
    const { container } = render(<LegacyHistoryClaim email="a@example.test" />);
    await waitFor(() => expect(getLegacySummary).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it('shows nothing when the summary cannot be loaded', async () => {
    getLegacySummary.mockRejectedValue(Object.assign(new Error('no'), { status: 401 }));
    const { container } = render(<LegacyHistoryClaim />);
    await waitFor(() => expect(getLegacySummary).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it('never claims without an explicit confirmation, and sends the counts the user saw', async () => {
    getLegacySummary.mockResolvedValue(summary());
    claimLegacyHistory.mockResolvedValue({
      claimed: { sessions: 28, execution_jobs: 8, conversion_jobs: 9, conversion_history: 9 },
      already_claimed: false,
    });
    const user = userEvent.setup();
    render(<LegacyHistoryClaim email="a@example.test" />);
    expect(await screen.findByText(/28 organizer sessions/)).toBeInTheDocument();
    expect(screen.getByText(/65,474 file operations/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /add to my account…/i }));
    expect(claimLegacyHistory).not.toHaveBeenCalled();
    expect(screen.getByText('a@example.test')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /cancel/i }));
    expect(claimLegacyHistory).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: /add to my account…/i }));
    await user.click(screen.getByRole('button', { name: /yes, add to my account/i }));
    expect(claimLegacyHistory).toHaveBeenCalledTimes(1);
    expect(claimLegacyHistory).toHaveBeenCalledWith(UNCLAIMED);
    expect(await screen.findByRole('status')).toHaveTextContent(/added 28 organizer sessions and 9 conversions/i);
  });

  it('asks to go online instead of offering the claim when offline', async () => {
    getLegacySummary.mockResolvedValue(summary({ can_claim: false }));
    render(<LegacyHistoryClaim />);
    expect(await screen.findByText(/connect to the internet/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /add to my account/i })).not.toBeInTheDocument();
  });

  it('refreshes the counts when they changed before the claim (409)', async () => {
    getLegacySummary.mockResolvedValue(summary());
    const fresher = { ...UNCLAIMED, sessions: 29 };
    claimLegacyHistory.mockRejectedValueOnce(
      Object.assign(new Error('Local history changed. Review the updated counts.'), { status: 409, unclaimed: fresher }),
    );
    const user = userEvent.setup();
    render(<LegacyHistoryClaim />);
    await user.click(await screen.findByRole('button', { name: /add to my account…/i }));
    await user.click(screen.getByRole('button', { name: /yes, add to my account/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/changed/i);
    expect(screen.getByText(/29 organizer sessions/)).toBeInTheDocument();
    // A new confirmation is needed; the new counts are what gets sent
    claimLegacyHistory.mockResolvedValueOnce({ claimed: { ...fresher }, already_claimed: false });
    await user.click(screen.getByRole('button', { name: /add to my account…/i }));
    await user.click(screen.getByRole('button', { name: /yes, add to my account/i }));
    expect(claimLegacyHistory).toHaveBeenLastCalledWith(fresher);
  });

  it('explains an unfinished claim by another account and offers no claim button', async () => {
    getLegacySummary.mockResolvedValue(summary({ can_claim: false, claim_in_progress_elsewhere: true }));
    render(<LegacyHistoryClaim />);
    expect(await screen.findByText(/another account on this computer started adding this history/i)).toBeInTheDocument();
    expect(screen.queryByText(/connect to the internet/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /add to my account/i })).not.toBeInTheDocument();
  });

  it('hides the claim button when the server reports another account’s claim in progress', async () => {
    getLegacySummary.mockResolvedValue(summary());
    claimLegacyHistory.mockRejectedValueOnce(
      Object.assign(new Error('in progress'), { status: 409, code: 'claim_in_progress', unclaimed: null }),
    );
    const user = userEvent.setup();
    render(<LegacyHistoryClaim />);
    await user.click(await screen.findByRole('button', { name: /add to my account…/i }));
    await user.click(screen.getByRole('button', { name: /yes, add to my account/i }));
    expect(await screen.findByText(/only that account can finish it/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /add to my account/i })).not.toBeInTheDocument();
  });

  it('lets the same user finish an interrupted claim', async () => {
    const remaining = { ...UNCLAIMED, conversion_jobs: 0, conversion_history: 0 };
    getLegacySummary.mockResolvedValue(summary({ unclaimed: remaining, resume_pending: true }));
    claimLegacyHistory.mockResolvedValue({ claimed: { ...UNCLAIMED }, already_claimed: false, resumed: true });
    const user = userEvent.setup();
    render(<LegacyHistoryClaim />);
    expect(await screen.findByText(/was interrupted/i)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /add to my account…/i }));
    await user.click(screen.getByRole('button', { name: /yes, add to my account/i }));
    expect(claimLegacyHistory).toHaveBeenCalledWith(remaining);
    expect(await screen.findByRole('status')).toHaveTextContent(/added 28 organizer sessions and 9 conversions/i);
  });
});
