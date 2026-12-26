import { Download, ShieldAlert } from 'lucide-react';
import { DESKTOP_DOWNLOAD } from '../../config/desktopDownload';

const isDesktopApp = () => typeof window !== 'undefined' && Boolean(window.electronAPI);

/**
 * "Download for Windows" on the sign-in page (web only). The link goes straight to the
 * public installer file; nothing is shown in the desktop app itself, or when no valid
 * download is configured (see src/config/desktopDownload.js).
 */
export default function DownloadForWindows({ download = DESKTOP_DOWNLOAD, className = '' }) {
  if (!download || isDesktopApp()) return null;
  const { url, version, sizeMb, sha256 } = download;
  const details = [version && `Version ${version}`, 'Windows 10 or 11', '64-bit (x64)', sizeMb && `${sizeMb} MB`].filter(Boolean);

  return (
    <section aria-labelledby="desktop-download-title" className={`rounded-2xl border border-[#191A1D]/[0.08] bg-white/85 p-4 shadow-[0_12px_32px_-20px_rgba(20,20,25,0.35)] ${className}`}>
      <p id="desktop-download-title" className="text-sm font-semibold">
        Get the desktop app
      </p>
      <p className="text-xs text-[#85858D] mt-0.5">Organize and convert the files on your PC, with full rollback.</p>
      <a
        href={url}
        download
        rel="noopener"
        data-testid="download-windows"
        className="mt-3 w-full inline-flex items-center justify-center gap-2 rounded-xl bg-[#7770E8] hover:bg-[#5E56D6] text-white text-sm font-semibold px-4 py-3 shadow-[0_8px_20px_-6px_rgba(119,112,232,0.6)] transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-[#7770E8] focus-visible:ring-offset-2"
      >
        <Download size={17} strokeWidth={2.2} aria-hidden="true" />
        Download for Windows
      </a>
      <p className="mt-2 text-[11px] text-[#5A5B63] text-center" data-testid="download-windows-details">
        {details.join(' · ')}
      </p>
      <p className="mt-2 flex items-start gap-1.5 text-[11px] text-[#85858D] leading-snug">
        <ShieldAlert size={13} className="text-[#7770E8] flex-shrink-0 mt-px" aria-hidden="true" />
        <span>
          The installer is not code-signed yet, so Windows SmartScreen may ask you to confirm: choose{' '}
          <span className="font-medium">More info → Run anyway</span>.
        </span>
      </p>
      {sha256 && (
        <details className="mt-2 text-[11px] text-[#85858D]">
          <summary className="cursor-pointer select-none">Verify the download (SHA-256)</summary>
          <code className="mt-1.5 block break-all select-all rounded-lg bg-[#191A1D]/[0.04] px-2 py-1.5 text-[10.5px] text-[#191A1D]">
            {sha256}
          </code>
          <span className="mt-1 block">
            In PowerShell: <code className="text-[#191A1D]">Get-FileHash .\TaskPilot-Setup-{version || '<version>'}.exe</code>
          </span>
        </details>
      )}
    </section>
  );
}
