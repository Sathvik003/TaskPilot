import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import { parseInstallerUrl, resolveDesktopDownload } from '../../config/desktopDownload';
import DownloadForWindows from './DownloadForWindows';

const URL_OK = 'https://abc123.public.blob.vercel-storage.com/releases/TaskPilot-Setup-1.0.0.exe';
const SHA = 'f885fb184b23b290525bde80f1509e3db265a2bd8378d7af97229a4942791fae';

describe('desktop download configuration', () => {
  it('accepts a permanent public HTTPS link to an .exe', () => {
    expect(parseInstallerUrl(URL_OK)).toBe(URL_OK);
    expect(parseInstallerUrl(`${URL_OK}?download=1`)).toBe(`${URL_OK}?download=1`);
    expect(parseInstallerUrl('https://github.com/o/r/releases/download/v1.0.0/TaskPilot-Setup-1.0.0.exe')).not.toBeNull();
  });

  it.each([
    ['empty', ''],
    ['not a URL', 'TaskPilot-Setup-1.0.0.exe'],
    ['plain http', 'http://example.com/TaskPilot-Setup-1.0.0.exe'],
    ['javascript', 'javascript:alert(1)//.exe'],
    ['credentials in the link', 'https://user:pw@example.com/TaskPilot-Setup-1.0.0.exe'],
    ['not an installer', 'https://example.com/download'],
    ['pre-signed S3/R2 link', 'https://b.example.com/TaskPilot-Setup-1.0.0.exe?X-Amz-Signature=abc&X-Amz-Expires=3600'],
    ['Azure SAS link', 'https://a.blob.core.windows.net/c/TaskPilot-Setup-1.0.0.exe?sv=2024&sig=abc'],
    ['token link', 'https://example.com/TaskPilot-Setup-1.0.0.exe?token=abc'],
  ])('refuses %s', (_name, raw) => {
    expect(parseInstallerUrl(raw)).toBeNull();
    expect(resolveDesktopDownload({ VITE_WINDOWS_INSTALLER_URL: raw })).toBeNull();
  });

  it('reads version, size and checksum, with safe fallbacks', () => {
    expect(
      resolveDesktopDownload({
        VITE_WINDOWS_INSTALLER_URL: URL_OK,
        VITE_WINDOWS_INSTALLER_VERSION: '1.0.0',
        VITE_WINDOWS_INSTALLER_SIZE_MB: '236',
        VITE_WINDOWS_INSTALLER_SHA256: SHA.toUpperCase(),
      }),
    ).toEqual({ url: URL_OK, version: '1.0.0', sizeMb: 236, sha256: SHA });
    // version from the file name; invalid size/checksum are left out rather than shown wrong
    expect(
      resolveDesktopDownload({
        VITE_WINDOWS_INSTALLER_URL: URL_OK.replace('1.0.0', '1.2.3'),
        VITE_WINDOWS_INSTALLER_VERSION: 'latest<script>',
        VITE_WINDOWS_INSTALLER_SIZE_MB: 'big',
        VITE_WINDOWS_INSTALLER_SHA256: 'abc',
      }),
    ).toMatchObject({ version: '1.2.3', sizeMb: null, sha256: null });
  });
});

describe('Download for Windows button', () => {
  afterEach(() => {
    delete window.electronAPI;
    vi.unstubAllEnvs();
    vi.resetModules();
  });

  const download = { url: URL_OK, version: '1.0.0', sizeMb: 236, sha256: SHA };

  it('links straight to the installer and shows version and Windows x64 compatibility', () => {
    render(<DownloadForWindows download={download} />);
    const link = screen.getByRole('link', { name: /download for windows/i });
    expect(link).toHaveAttribute('href', URL_OK);
    expect(link).toHaveAttribute('download');
    expect(screen.getByTestId('download-windows-details')).toHaveTextContent('Version 1.0.0 · Windows 10 or 11 · 64-bit (x64) · 236 MB');
    expect(screen.getByText(SHA)).toBeInTheDocument();
    expect(screen.getByText(/SmartScreen/)).toBeInTheDocument();
  });

  it('renders nothing without a configured download', () => {
    const { container } = render(<DownloadForWindows download={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('is not offered inside the desktop app itself', () => {
    window.electronAPI = {};
    const { container } = render(<DownloadForWindows download={download} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('appears on the sign-in layout (before sign-in) when the build sets the URL', async () => {
    vi.stubEnv('VITE_WINDOWS_INSTALLER_URL', URL_OK);
    vi.stubEnv('VITE_WINDOWS_INSTALLER_SIZE_MB', '236');
    vi.resetModules();
    const { AuthLayout } = await import('./AuthUi');
    render(
      <AuthLayout>
        <p>sign-in form</p>
      </AuthLayout>,
    );
    // one in the wide-screen side panel, one under the card for narrow screens (CSS shows one)
    const links = screen.getAllByRole('link', { name: /download for windows/i });
    expect(links).toHaveLength(2);
    for (const link of links) expect(link).toHaveAttribute('href', URL_OK);
    expect(within(links[0].closest('section')).getByText(/Version 1\.0\.0/)).toBeInTheDocument();
    expect(screen.getByText('sign-in form')).toBeInTheDocument();
  });

  it('is absent from the sign-in layout when no URL is configured', async () => {
    vi.stubEnv('VITE_WINDOWS_INSTALLER_URL', '');
    vi.resetModules();
    const { AuthLayout } = await import('./AuthUi');
    render(
      <AuthLayout>
        <p>sign-in form</p>
      </AuthLayout>,
    );
    expect(screen.queryByRole('link', { name: /download for windows/i })).toBeNull();
  });
});
