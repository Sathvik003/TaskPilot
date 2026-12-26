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
