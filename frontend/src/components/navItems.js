import { LayoutDashboard, FolderTree, RefreshCw, Copy, FolderMinus, History, ShieldAlert, User, Settings } from 'lucide-react';

/** Sidebar navigation, in display order (also the order for direction-aware page transitions). */
export const NAV_ITEMS = [
  { id: 'dashboard', label: 'Dashboard', icon: LayoutDashboard },
  { id: 'file-organizer', label: 'File Organizer', icon: FolderTree },
  { id: 'file-converter', label: 'File Converter', icon: RefreshCw },
  { id: 'duplicate-review', label: 'Duplicate Review', icon: Copy },
  { id: 'empty-section', label: 'Empty Section', icon: FolderMinus },
  { id: 'scan-history', label: 'Scan History', icon: History },
  { id: 'quarantine-recovery', label: 'Quarantine / Recovery', icon: ShieldAlert },
  { id: 'profile', label: 'Profile', icon: User },
  { id: 'settings', label: 'Settings', icon: Settings },
];
