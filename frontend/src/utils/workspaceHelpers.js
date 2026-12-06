import {
  FileText,
  Image,
  FileSpreadsheet,
  Presentation,
  Video,
  Music,
  Archive,
  Code2,
  Package,
  HelpCircle,
  Folder,
} from 'lucide-react';

export function formatBytes(bytes) {
  if (!bytes || bytes === 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const idx = Math.floor(Math.log(bytes) / Math.log(1024));
  const val = bytes / Math.pow(1024, idx);
  return `${val.toFixed(val < 10 && idx > 0 ? 2 : 1)} ${units[idx]}`;
}

export function formatShortDate(iso) {
  if (!iso) return '—';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleDateString(undefined, {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
    });
  } catch {
    return String(iso);
  }
}

/**
 * Muted architectural desktop color tokens & metadata per TaskPilot category.
 */
export const CATEGORY_STYLE = {
  PDFs: {
    shortLabel: 'PDFs',
    folderColor: '#C96F6D',
    folderShade: '#AE5654',
    tabColor: '#D68482',
    badgeBg: 'rgba(201, 111, 109, 0.12)',
    badgeText: '#A84846',
    dotColor: '#C96F6D',
    icon: FileText,
    kind: 'pdf',
  },
  'Word Documents': {
    shortLabel: 'Documents',
    folderColor: '#6488B4',
    folderShade: '#4F709A',
    tabColor: '#7A9BC4',
    badgeBg: 'rgba(100, 136, 180, 0.13)',
    badgeText: '#3E608A',
    dotColor: '#6488B4',
    icon: FileText,
    kind: 'word',
  },
  Images: {
    shortLabel: 'Images',
    folderColor: '#5E9E82',
    folderShade: '#488269',
    tabColor: '#75B096',
    badgeBg: 'rgba(94, 158, 130, 0.13)',
    badgeText: '#3D785E',
    dotColor: '#5E9E82',
    icon: Image,
    kind: 'image',
  },
  Code: {
    shortLabel: 'Code',
    folderColor: '#353740',
    folderShade: '#202126',
    tabColor: '#4A4D58',
    badgeBg: 'rgba(32, 33, 38, 0.10)',
    badgeText: '#202126',
    dotColor: '#353740',
    icon: Code2,
    kind: 'code',
  },
  'Excel/Spreadsheets': {
    shortLabel: 'Spreadsheets',
    folderColor: '#4C9187',
    folderShade: '#39766D',
    tabColor: '#63A59B',
    badgeBg: 'rgba(76, 145, 135, 0.13)',
    badgeText: '#2F6E65',
    dotColor: '#4C9187',
    icon: FileSpreadsheet,
    kind: 'spreadsheet',
  },
  'PowerPoint/Presentations': {
    shortLabel: 'Presentations',
    folderColor: '#C28258',
    folderShade: '#A66840',
    tabColor: '#D09670',
    badgeBg: 'rgba(194, 130, 88, 0.14)',
    badgeText: '#965A34',
    dotColor: '#C28258',
    icon: Presentation,
    kind: 'presentation',
  },
  Videos: {
    shortLabel: 'Videos',
    folderColor: '#7C6EA8',
    folderShade: '#62558D',
    tabColor: '#9184BA',
    badgeBg: 'rgba(124, 110, 168, 0.14)',
    badgeText: '#574A83',
    dotColor: '#7C6EA8',
    icon: Video,
    kind: 'video',
  },
  Audio: {
    shortLabel: 'Audio',
    folderColor: '#B5789A',
    folderShade: '#985E7E',
    tabColor: '#C58EAE',
    badgeBg: 'rgba(181, 120, 154, 0.14)',
    badgeText: '#8A4F70',
    dotColor: '#B5789A',
    icon: Music,
    kind: 'audio',
  },
  Archives: {
    shortLabel: 'Archives',
    folderColor: '#B89352',
    folderShade: '#9B783B',
    tabColor: '#C8A76D',
    badgeBg: 'rgba(184, 147, 82, 0.14)',
    badgeText: '#87652C',
    dotColor: '#B89352',
    icon: Archive,
    kind: 'archive',
  },
  'Applications / Installers': {
    shortLabel: 'Apps',
    folderColor: '#6E7484',
    folderShade: '#565B6A',
    tabColor: '#848A99',
    badgeBg: 'rgba(110, 116, 132, 0.13)',
    badgeText: '#494E5C',
    dotColor: '#6E7484',
    icon: Package,
    kind: 'archive',
  },
  Other: {
    shortLabel: 'Other',
    folderColor: '#8C8C94',
    folderShade: '#707078',
    tabColor: '#9F9FA7',
    badgeBg: 'rgba(140, 140, 148, 0.14)',
    badgeText: '#5C5C64',
    dotColor: '#8C8C94',
    icon: HelpCircle,
    kind: 'document',
  },
  Folders: {
    shortLabel: 'Folders',
    folderColor: '#7770E8',
    folderShade: '#5B54D6',
    tabColor: '#8D87EC',
    badgeBg: 'rgba(119, 112, 232, 0.14)',
    badgeText: '#554ED1',
    dotColor: '#7770E8',
    icon: Folder,
    kind: 'folder',
  },
};

export function getCategoryStyle(category) {
  return CATEGORY_STYLE[category] || CATEGORY_STYLE.Other;
}

export function getFileKind(file) {
  if (!file) return 'document';
  if (file.isFolder || file.item_type === 'EMPTY_FOLDER') return 'folder';
  const ext = (file.extension || '').toLowerCase();
  if (ext === '.pdf') return 'pdf';
  if (['.doc', '.docx', '.rtf', '.odt', '.txt', '.md'].includes(ext)) return 'word';
  if (['.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.svg', '.heic'].includes(ext)) return 'image';
  if (['.xls', '.xlsx', '.csv', '.ods', '.tsv'].includes(ext)) return 'spreadsheet';
  if (['.ppt', '.pptx', '.key', '.odp'].includes(ext)) return 'presentation';
  if (['.mp4', '.mov', '.mkv', '.avi', '.webm', '.wmv'].includes(ext)) return 'video';
  if (['.mp3', '.wav', '.flac', '.m4a', '.aac', '.ogg'].includes(ext)) return 'audio';
  if (['.zip', '.rar', '.7z', '.tar', '.gz', '.bz2', '.xz'].includes(ext)) return 'archive';
  if (['.js', '.jsx', '.ts', '.tsx', '.py', '.java', '.cpp', '.c', '.rs', '.go', '.html', '.css', '.json', '.sql', '.php', '.sh', '.yaml', '.yml'].includes(ext)) {
    return 'code';
  }
  return getCategoryStyle(file.category).kind || 'document';
}

/**
 * Clearly marked demonstration placeholder items shown ONLY before a real folder scan is performed.
 */
export const DEMO_FOLDERS = [
  { category: 'PDFs', count: 42, total_size_bytes: 94371840, total_size_formatted: '90.0 MB' },
  { category: 'Word Documents', count: 28, total_size_bytes: 18874368, total_size_formatted: '18.0 MB' },
  { category: 'Images', count: 114, total_size_bytes: 312475648, total_size_formatted: '298.0 MB' },
  { category: 'Code', count: 67, total_size_bytes: 12582912, total_size_formatted: '12.0 MB' },
  { category: 'Excel/Spreadsheets', count: 19, total_size_bytes: 25165824, total_size_formatted: '24.0 MB' },
  { category: 'Videos', count: 8, total_size_bytes: 1288490188, total_size_formatted: '1.20 GB' },
  { category: 'Archives', count: 14, total_size_bytes: 419430400, total_size_formatted: '400.0 MB' },
  { category: 'Audio', count: 11, total_size_bytes: 67108864, total_size_formatted: '64.0 MB' },
  { category: 'PowerPoint/Presentations', count: 9, total_size_bytes: 47185920, total_size_formatted: '45.0 MB' },
  { category: 'Other', count: 23, total_size_bytes: 15728640, total_size_formatted: '15.0 MB' },
];

export const DEMO_FILES = [
  {
    name: 'Q4_Architecture_Review.pdf',
    path: 'Demo Workspace\\Documents\\Q4_Architecture_Review.pdf',
    extension: '.pdf',
    size_bytes: 2831155,
    size_formatted: '2.7 MB',
    modified_date: '2026-12-01T14:22:00Z',
    category: 'PDFs',
    can_organize: true,
    isDemo: true,
  },
  {
    name: 'Product_Brief_2027.docx',
    path: 'Demo Workspace\\Notes\\Product_Brief_2027.docx',
    extension: '.docx',
    size_bytes: 842100,
    size_formatted: '822.4 KB',
    modified_date: '2026-12-01T09:40:00Z',
    category: 'Word Documents',
    can_organize: true,
    isDemo: true,
  },
  {
    name: 'Studio_Workspace_Hero.png',
    path: 'Demo Workspace\\Media\\Studio_Workspace_Hero.png',
    extension: '.png',
    size_bytes: 4613734,
    size_formatted: '4.4 MB',
    modified_date: '2026-11-30T19:15:00Z',
    category: 'Images',
    can_organize: true,
    isDemo: true,
  },
  {
    name: 'execution_jobs.py',
    path: 'Demo Workspace\\Projects\\taskpilot\\execution_jobs.py',
    extension: '.py',
    size_bytes: 29480,
    size_formatted: '28.8 KB',
    modified_date: '2026-12-02T11:05:00Z',
    category: 'Code',
    can_organize: true,
    isDemo: true,
  },
  {
    name: 'Annual_Storage_Audit.xlsx',
    path: 'Demo Workspace\\Finance\\Annual_Storage_Audit.xlsx',
    extension: '.xlsx',
    size_bytes: 1468006,
    size_formatted: '1.4 MB',
    modified_date: '2026-11-28T16:10:00Z',
    category: 'Excel/Spreadsheets',
    can_organize: true,
    isDemo: true,
  },
  {
    name: 'Release_Assets_Bundle.zip',
    path: 'Demo Workspace\\Builds\\Release_Assets_Bundle.zip',
    extension: '.zip',
    size_bytes: 67108864,
    size_formatted: '64.0 MB',
    modified_date: '2026-11-26T10:00:00Z',
    category: 'Archives',
    can_organize: true,
    isDemo: true,
  },
  {
    name: 'Product_Launch_Recap.mp4',
    path: 'Demo Workspace\\Media\\Product_Launch_Recap.mp4',
    extension: '.mp4',
    size_bytes: 154140672,
    size_formatted: '147.0 MB',
    modified_date: '2026-11-29T18:10:00Z',
    category: 'Videos',
    can_organize: true,
    isDemo: true,
  },
  {
    name: 'Podcast_Master_Mix.mp3',
    path: 'Demo Workspace\\Audio\\Podcast_Master_Mix.mp3',
    extension: '.mp3',
    size_bytes: 12582912,
    size_formatted: '12.0 MB',
    modified_date: '2026-11-27T15:45:00Z',
    category: 'Audio',
    can_organize: true,
    isDemo: true,
  },
  {
    name: 'Interview_Voice_Memo.wav',
    path: 'Demo Workspace\\Audio\\Interview_Voice_Memo.wav',
    extension: '.wav',
    size_bytes: 28311552,
    size_formatted: '27.0 MB',
    modified_date: '2026-11-25T11:20:00Z',
    category: 'Audio',
    can_organize: true,
    isDemo: true,
  },
  {
    name: 'Investor_Keynote_Deck.pptx',
    path: 'Demo Workspace\\Presentations\\Investor_Keynote_Deck.pptx',
    extension: '.pptx',
    size_bytes: 18874368,
    size_formatted: '18.0 MB',
    modified_date: '2026-11-24T13:15:00Z',
    category: 'PowerPoint/Presentations',
    can_organize: true,
    isDemo: true,
  },
  {
    name: 'Workspace_Notes_Backup.bak',
    path: 'Demo Workspace\\Misc\\Workspace_Notes_Backup.bak',
    extension: '.bak',
    size_bytes: 524288,
    size_formatted: '512.0 KB',
    modified_date: '2026-11-22T09:05:00Z',
    category: 'Other',
    can_organize: true,
    isDemo: true,
  },
];

/**
 * Picks up to `limit` diverse representative real files from a scan result so the
 * scroll sequence stays lightweight (never rendering thousands of DOM nodes).
 */
export function selectCinematicFiles(scanResult, limit = 6) {
  if (!scanResult?.files || scanResult.files.length === 0) {
    return DEMO_FILES.slice(0, limit);
  }

  const preferredOrder = [
    'PDFs',
    'Word Documents',
    'Images',
    'Code',
    'Excel/Spreadsheets',
    'Videos',
    'Archives',
    'PowerPoint/Presentations',
    'Audio',
    'Other',
  ];

  const buckets = new Map();
  for (const f of scanResult.files) {
    const list = buckets.get(f.category) || [];
    // Keep at most 3 top candidates per category without scanning/sorting huge arrays unnecessarily
    if (list.length < 3) {
      list.push(f);
      buckets.set(f.category, list);
    }
  }

  const picked = [];
  const usedPaths = new Set();

  for (const cat of preferredOrder) {
    if (picked.length >= limit) break;
    const candidates = buckets.get(cat);
    if (candidates && candidates.length > 0) {
      picked.push(candidates[0]);
      usedPaths.add(candidates[0].path);
    }
  }

  // Top up if fewer than `limit` distinct categories were populated
  if (picked.length < limit) {
    for (const f of scanResult.files) {
      if (picked.length >= limit) break;
      if (!usedPaths.has(f.path)) {
        picked.push(f);
        usedPaths.add(f.path);
      }
    }
  }

  return picked;
}

/**
 * Safely invokes desktop file opening when running inside Electron wrapper, or returns
 * a structured fallback status so browser mode never fails or fakes filesystem access.
 */
export async function tryOpenFileSafe(filePath) {
  if (!filePath) {
    return { ok: false, mode: 'none', message: 'No file path selected.' };
  }

  if (typeof window !== 'undefined' && window.electronAPI?.openPath) {
    try {
      await window.electronAPI.openPath(filePath);
      return { ok: true, mode: 'electron', message: 'Opened file with default system application.' };
    } catch (err) {
      return { ok: false, mode: 'electron', message: err?.message || 'Desktop open failed.' };
    }
  }

  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(filePath);
      return {
        ok: true,
        mode: 'clipboard',
        message: 'Running in browser mode (direct OS launch requires Electron wrapper). Full path copied to clipboard.',
      };
    } catch {
      // fall through
    }
  }

  return {
    ok: true,
    mode: 'info',
    message: 'Path inspected safely. Native file launching is enabled automatically inside the Electron desktop shell.',
  };
}
