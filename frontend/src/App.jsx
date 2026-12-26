import { Suspense, useEffect } from 'react';
import { WorkspaceProvider } from './context/WorkspaceContext';
import { useWorkspace } from './context/workspaceStore';
import IntroExperience from './components/intro/IntroExperience';
import FileHolderScene from './components/workspace/FileHolderScene';
import { AuthProvider } from './context/AuthContext';
import AuthGate from './components/auth/AuthGate';
import { useCloudMode } from './context/authStore';
import CloudOrganizerProvider from './components/cloud/organizer/CloudOrganizerProvider';
import DirectionalView from './components/motion/DirectionalView';
import { SkeletonSwap } from './components/motion/Presence';
import { NAV_ITEMS } from './components/navItems';
import { lazyView, preloadWhenIdle } from './lazyView';

// Code splitting: the dashboard (FileHolderScene) is in the first bundle; every other view is
// its own chunk, loaded on first visit and preloaded once the browser is idle, so a desktop
// session never downloads the web-only views and vice versa.
const FileOrganizer = lazyView(() => import('./components/FileOrganizer'));
const HistoryAndRecoveryView = lazyView(() => import('./components/workspace/HistoryAndRecoveryView'));
const SettingsView = lazyView(() => import('./components/workspace/SettingsView'));
const ProfileView = lazyView(() => import('./components/workspace/ProfileView'));
const FileConverterView = lazyView(() => import('./components/converter/FileConverterView'));
const CodeOptimizer = lazyView(() => import('./components/CodeOptimizer'));
const CloudFileOrganizerPage = lazyView(() => import('./components/cloud/organizer/CloudFileOrganizerPage'));
const CloudDuplicateReviewPage = lazyView(() => import('./components/cloud/organizer/CloudDuplicateReviewPage'));
const CloudEmptySectionPage = lazyView(() => import('./components/cloud/organizer/CloudEmptySectionPage'));
const CloudConverterView = lazyView(() => import('./components/cloud/CloudConverterView'));
const CloudJobsView = lazyView(() => import('./components/cloud/CloudJobsView'));

const SHARED_VIEWS = [SettingsView, ProfileView, CodeOptimizer];
const DESKTOP_VIEWS = [FileOrganizer, FileConverterView, HistoryAndRecoveryView, ...SHARED_VIEWS];
const CLOUD_VIEWS = [CloudFileOrganizerPage, CloudDuplicateReviewPage, CloudEmptySectionPage, CloudConverterView, CloudJobsView, ...SHARED_VIEWS];

function ViewLoading() {
  return (
    <div className="max-w-6xl mx-auto px-6 py-8">
      <SkeletonSwap loading rows={4} rowHeight={72} label="Loading this section...">
        {null}
      </SkeletonSwap>
    </div>
  );
}

const NAV_ORDER = NAV_ITEMS.map((item) => item.id);

// Phase 3: in cloud runtime mode (web), file work uses uploaded files on the TaskPilot
// server; the local organizer/converter views (which act on folders of this computer) are
// not shown. The three organizer pages share one uploaded batch (CloudOrganizerProvider),
// each with its own selection and its own ZIP.
function cloudView(activeNav) {
  switch (activeNav) {
    case 'file-organizer':
      return <CloudFileOrganizerPage key="cloud-org" />;
    case 'duplicate-review':
      return <CloudDuplicateReviewPage key="cloud-dups" />;
    case 'empty-section':
      return <CloudEmptySectionPage key="cloud-empty" />;
    case 'file-converter':
      return <CloudConverterView />;
    case 'scan-history':
      return <CloudJobsView key="cloud-history" mode="history" />;
    case 'quarantine-recovery':
      return <CloudJobsView key="cloud-recovery" mode="recovery" />;
    default:
      return null;
  }
}

// Direction-aware page transition: a page further down the navigation slides in from the
// right, one further up from the left.
function WorkspaceRouter() {
  const { activeNav } = useWorkspace();
  const cloudMode = useCloudMode();
  // Fetch this runtime's views in the background after the first paint.
  useEffect(() => preloadWhenIdle(cloudMode ? CLOUD_VIEWS : DESKTOP_VIEWS), [cloudMode]);
  return (
    <DirectionalView viewKey={activeNav} index={Math.max(0, NAV_ORDER.indexOf(activeNav))}>
      <Suspense fallback={<ViewLoading />}>
        <WorkspaceView />
      </Suspense>
    </DirectionalView>
  );
}

function WorkspaceView() {
  const { activeNav, organizerInitialTab } = useWorkspace();
  const cloudMode = useCloudMode();

  if (cloudMode) {
    const view = cloudView(activeNav);
    if (view) return view;
  }

  if (activeNav === 'file-organizer') {
    return <FileOrganizer key="org-preview" defaultTab={organizerInitialTab || 'preview'} />;
  }
  if (activeNav === 'file-converter') {
    return <FileConverterView />;
  }
  if (activeNav === 'duplicate-review') {
    return <FileOrganizer key="org-duplicates" defaultTab="duplicates" />;
  }
  if (activeNav === 'empty-section') {
    return <FileOrganizer key="org-empty" defaultTab="empty" />;
  }
  if (activeNav === 'scan-history') {
    return <HistoryAndRecoveryView mode="history" />;
  }
  if (activeNav === 'quarantine-recovery') {
    return <HistoryAndRecoveryView mode="recovery" />;
  }
  if (activeNav === 'profile') {
    return <ProfileView />;
  }
  if (activeNav === 'settings') {
    return <SettingsView />;
  }
  if (activeNav === 'code-optimizer') {
    return <CodeOptimizer />;
  }

  return <FileHolderScene />;
}

// Web only: holds the uploaded organizer batch above the router so the three pages (and the
// sidebar counts) share it. On the desktop it stays inert and makes no request.
function CloudOrganizerBoundary({ children }) {
  const cloudMode = useCloudMode();
  return <CloudOrganizerProvider enabled={cloudMode}>{children}</CloudOrganizerProvider>;
}

export default function App() {
  // Phase 1C: the workspace mounts only after sign-in, so no organizer/converter
  // requests run before authentication and signing out clears in-memory workspace state.
  return (
    <AuthProvider>
      <AuthGate>
        <WorkspaceProvider>
          <CloudOrganizerBoundary>
            <IntroExperience>
              <WorkspaceRouter />
            </IntroExperience>
          </CloudOrganizerBoundary>
        </WorkspaceProvider>
      </AuthGate>
    </AuthProvider>
  );
}
