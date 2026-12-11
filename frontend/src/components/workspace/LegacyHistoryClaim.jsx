import { useEffect, useState } from 'react';
import { History, Loader2 } from 'lucide-react';
import { claimLegacyHistory, getLegacySummary } from '../../services/localDataApi';

function plural(n, one, many) {
  return `${n.toLocaleString()} ${n === 1 ? one : many}`;
}

/**
 * Phase 2A: explicit claim of local history created before sign-in (desktop only).
 * Nothing is claimed automatically; the user reviews the counts and confirms.
 * Renders nothing when there is no unclaimed history.
 */
export default function LegacyHistoryClaim({ email }) {
  const [summary, setSummary] = useState(null);
  const [state, setState] = useState('loading'); // loading | ready | confirm | claiming | done | error
  const [message, setMessage] = useState(null);

  useEffect(() => {
    let active = true;
    getLegacySummary()
      .then((data) => {
        if (!active) return;
        setSummary(data);
        setState('ready');
      })
      .catch(() => {
        if (active) setState('error'); // e.g. signed out or offline backend: show nothing
      });
    return () => {
      active = false;
    };
  }, []);

  const claim = async () => {
    setState('claiming');
    setMessage(null);
    try {
      const result = await claimLegacyHistory(summary.unclaimed);
      const c = result.claimed;
      setMessage(
        result.already_claimed
          ? 'There was no unclaimed history left.'
          : `Added ${plural(c.sessions, 'organizer session', 'organizer sessions')} and ${plural(
              c.conversion_jobs,
              'conversion',
              'conversions',
            )} to your account.`,
      );
      setSummary((s) => (s ? { ...s, has_unclaimed: false } : s));
      setState('done');
    } catch (err) {
      if (err.status === 409 && err.code === 'claim_in_progress') {
        setSummary((s) => ({ ...s, can_claim: false, claim_in_progress_elsewhere: true }));
        setMessage(null);
        setState('ready');
        return;
      }
      if (err.status === 409 && err.unclaimed) {
        setSummary((s) => ({ ...s, unclaimed: err.unclaimed }));
        setMessage(err.message);
        setState('ready');
        return;
      }
      setMessage(err.message);
      setState('ready');
    }
  };

  if (state === 'loading' || state === 'error') return null;
  if (state !== 'done' && (!summary || !summary.has_unclaimed)) return null;

  const u = summary.unclaimed;
  return (
    <div className="desk-card rounded-2xl p-6 space-y-3" data-testid="legacy-history-claim">
      <div className="flex items-center gap-2">
        <History size={15} className="text-[#7770E8]" />
        <h3 className="text-sm font-bold text-[#191A1D] font-display">Local history from before sign-in</h3>
      </div>
      {state === 'done' ? (
        <p role="status" className="text-xs text-emerald-700">
          {message}
        </p>
      ) : (
        <>
          <p className="text-xs text-[#5A5B63] leading-relaxed">
            This computer has {plural(u.sessions, 'organizer session', 'organizer sessions')} (
            {plural(u.operation_records, 'file operation', 'file operations')}) and{' '}
            {plural(u.conversion_jobs, 'conversion', 'conversions')} that were created before anyone signed in. They
            are not linked to any account yet.
          </p>
          {summary.claim_in_progress_elsewhere ? (
            <p className="text-[11px] text-amber-800">
              Another account on this computer started adding this history and has not finished. Only that account
              can finish it.
            </p>
          ) : (
            !summary.can_claim && (
              <p className="text-[11px] text-amber-800">Connect to the internet to add this history to your account.</p>
            )
          )}
          {summary.resume_pending && (
            <p className="text-[11px] text-[#5A5B63]">
              Adding this history to your account was interrupted. Confirm again to finish it.
            </p>
          )}
          {message && (
            <p role="alert" className="text-[11px] text-rose-600">
              {message}
            </p>
          )}
          {summary.can_claim && state !== 'confirm' && state !== 'claiming' && (
            <button
              type="button"
              onClick={() => setState('confirm')}
              className="px-3.5 py-2 rounded-xl bg-white border border-[#191A1D]/[0.1] hover:bg-[#F5F5F2] text-xs font-semibold text-[#191A1D] cursor-pointer"
            >
              Add to my account…
            </button>
          )}
          {(state === 'confirm' || state === 'claiming') && (
            <div className="space-y-2 p-3 rounded-xl bg-[#F5F5F2]/80 border border-[#191A1D]/[0.06]">
              <p className="text-[11px] text-[#5A5B63]">
                Add all of this history to {email ? <strong>{email}</strong> : 'your account'}? Other accounts on this
                computer will no longer be able to add it. Your files are not changed.
              </p>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  disabled={state === 'claiming'}
                  onClick={claim}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[#191A1D] hover:bg-[#2C2D33] disabled:opacity-55 text-[11px] font-semibold text-white cursor-pointer"
                >
                  {state === 'claiming' && <Loader2 size={12} className="animate-spin" />}
                  Yes, add to my account
                </button>
                <button
                  type="button"
                  disabled={state === 'claiming'}
                  onClick={() => setState('ready')}
                  className="px-3 py-1.5 rounded-lg bg-white border border-[#191A1D]/[0.1] text-[11px] font-semibold text-[#191A1D] cursor-pointer"
                >
                  Cancel
                </button>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}
