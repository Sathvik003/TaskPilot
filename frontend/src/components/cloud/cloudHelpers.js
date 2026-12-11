import { useEffect, useState } from 'react';
import { cloudApi, DEFAULT_CLOUD_LIMITS, formatBytes } from '../../services/cloudApi';

export function useCloudLimits() {
  const [limits, setLimits] = useState(DEFAULT_CLOUD_LIMITS);
  useEffect(() => {
    let active = true;
    cloudApi
      .limits()
      .then((l) => {
        if (active && l) setLimits(l);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);
  return limits;
}

/** Remembers the job a view is working on for this tab, so switching sections keeps it. */
export function rememberedJob(key) {
  try {
    return window.sessionStorage.getItem(key);
  } catch {
    return null;
  }
}

export function rememberJob(key, jobId) {
  try {
    if (jobId) window.sessionStorage.setItem(key, jobId);
    else window.sessionStorage.removeItem(key);
  } catch {
    // storage unavailable: the job is simply not restored
  }
}

export function uploadDetail(progress) {
  if (!progress) return null;
  const { index, count, sentBytes, totalBytes } = progress;
  return `${Math.min(index + 1, count)} of ${count} files · ${formatBytes(sentBytes)} of ${formatBytes(totalBytes)}`;
}

/** Paths the analysis proposes for each action (the server re-checks every approval). */
export function proposalsFrom(analysis) {
  const dupGroups = analysis?.duplicates?.groups || [];
  const duplicates = [];
  for (const g of dupGroups) {
    for (const f of g.files || []) {
      if (!f.is_suggested_retained && f.path !== g.suggested_retained_path) duplicates.push(f.path);
    }
  }
  const empties = (analysis?.empty_items?.empty_files || []).map((e) => e.path);
  const taken = new Set([...duplicates, ...empties]);
  const moves = (analysis?.organization_plan?.entries || [])
    .filter((e) => e.proposed_action === 'MOVE' && !taken.has(e.original_path))
    .map((e) => e.original_path);
  return { moves, duplicates, empties };
}
