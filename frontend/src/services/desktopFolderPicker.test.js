/**
 * Phase 4: in the desktop app the folder pickers use the Electron dialog
 * (window.electronAPI.selectFolder), because the installed backend has no tkinter.
 * In a plain browser / development without the bridge they keep using the backend.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { openFolderPicker } from './organizerApi';
import { selectConversionDestination } from './conversionApi';

afterEach(() => {
  delete window.electronAPI;
  vi.unstubAllGlobals();
});

describe('desktop folder picker', () => {
  it('organizer: uses the Electron dialog and never calls the backend', async () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal('fetch', fetchSpy);
    window.electronAPI = { selectFolder: vi.fn(async () => 'C:\\Users\\me\\Pictures\\2024') };
    await expect(openFolderPicker()).resolves.toEqual({
      selected: true,
      folder_path: 'C:\\Users\\me\\Pictures\\2024',
      folder_name: '2024',
      message: 'Folder selected.',
    });
    expect(window.electronAPI.selectFolder).toHaveBeenCalledWith('organize');
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it('organizer: a cancelled dialog selects nothing; POSIX paths are named too', async () => {
    window.electronAPI = { selectFolder: vi.fn().mockResolvedValueOnce(null).mockResolvedValueOnce('/home/me/Downloads/') };
    await expect(openFolderPicker()).resolves.toMatchObject({ selected: false, folder_path: null });
    await expect(openFolderPicker()).resolves.toMatchObject({ selected: true, folder_name: 'Downloads' });
  });

  it('converter destination: uses the Electron dialog', async () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal('fetch', fetchSpy);
    window.electronAPI = { selectFolder: vi.fn().mockResolvedValueOnce('/Users/me/Converted').mockResolvedValueOnce(null) };
    await expect(selectConversionDestination()).resolves.toEqual({ selected: true, destination_path: '/Users/me/Converted', message: 'Destination selected.' });
    await expect(selectConversionDestination()).resolves.toMatchObject({ selected: false, destination_path: null });
    expect(window.electronAPI.selectFolder).toHaveBeenCalledWith('destination');
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it('without the desktop bridge both pickers still ask the backend', async () => {
    const fetchSpy = vi.fn(async () => new Response(JSON.stringify({ selected: false }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetchSpy);
    window.electronAPI = { openPath: vi.fn() }; // an older bridge without selectFolder
    await openFolderPicker();
    await selectConversionDestination();
    const urls = fetchSpy.mock.calls.map(([u]) => String(u));
    expect(urls.some((u) => u.endsWith('/organizer/select-folder'))).toBe(true);
    expect(urls.some((u) => u.endsWith('/conversion/select-destination'))).toBe(true);
  });
});
