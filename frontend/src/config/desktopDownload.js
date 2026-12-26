/**
 * Public download of the Windows desktop installer, shown on the sign-in page.
 *
 * Configured at build time with public VITE_* variables (they are compiled into the page,
 * so they hold only the public link and its details, never a storage credential):
 *   VITE_WINDOWS_INSTALLER_URL      required: permanent public HTTPS link to the .exe
 *   VITE_WINDOWS_INSTALLER_VERSION  optional: shown version (default: read from the file
 *                                   name, e.g. TaskPilot-Setup-1.0.0.exe -> 1.0.0)
 *   VITE_WINDOWS_INSTALLER_SIZE_MB  optional: shown download size in MB
 *   VITE_WINDOWS_INSTALLER_SHA256   optional: SHA-256 shown so users can verify the file
 *
 * Without a valid URL there is no download button at all, rather than a broken link.
 */

// Query parameters that mark a pre-signed, expiring link (S3/R2, Azure, GCS, generic tokens).
const TEMPORARY_LINK_PARAMS = /^(x-amz-|x-goog-|sig$|signature$|se$|sv$|token$|expires$)/i;

function cleanText(value, max) {
  if (typeof value !== 'string') return '';
  const text = value.trim();
  return text && text.length <= max ? text : '';
}

/** A permanent public HTTPS link to a Windows installer (.exe), or null. */
export function parseInstallerUrl(raw) {
  const text = cleanText(raw, 2048);
  if (!text) return null;
  let url;
  try {
    url = new URL(text);
  } catch {
    return null;
  }
  if (url.protocol !== 'https:') return null;
  if (url.username || url.password) return null;
  if (!/\.exe$/i.test(url.pathname)) return null;
  for (const key of url.searchParams.keys()) {
    if (TEMPORARY_LINK_PARAMS.test(key)) return null;
  }
  return url.href;
}

function versionFromUrl(href) {
  const file = decodeURIComponent(new URL(href).pathname.split('/').pop() || '');
  const m = /(\d+\.\d+\.\d+)(?:[-.][0-9A-Za-z.]+)?\.exe$/i.exec(file);
  return m ? m[1] : '';
}

/** The download shown on the sign-in page, or null when none is configured. */
export function resolveDesktopDownload(env = {}) {
  const url = parseInstallerUrl(env.VITE_WINDOWS_INSTALLER_URL);
  if (!url) return null;

  const versionRaw = cleanText(env.VITE_WINDOWS_INSTALLER_VERSION, 32);
  const version = /^\d+\.\d+\.\d+([-.][0-9A-Za-z.]+)?$/.test(versionRaw) ? versionRaw : versionFromUrl(url);

  const sizeRaw = Number(cleanText(env.VITE_WINDOWS_INSTALLER_SIZE_MB, 10));
  const sizeMb = Number.isFinite(sizeRaw) && sizeRaw > 0 && sizeRaw < 10_000 ? Math.round(sizeRaw) : null;

  const shaRaw = cleanText(env.VITE_WINDOWS_INSTALLER_SHA256, 64).toLowerCase();
  const sha256 = /^[0-9a-f]{64}$/.test(shaRaw) ? shaRaw : null;

  return Object.freeze({ url, version: version || null, sizeMb, sha256 });
}

export const DESKTOP_DOWNLOAD = resolveDesktopDownload(import.meta.env);
