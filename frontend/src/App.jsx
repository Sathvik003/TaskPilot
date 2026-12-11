import { WorkspaceProvider } from './context/WorkspaceContext';
import { useWorkspace } from './context/workspaceStore';
import IntroExperience from './components/intro/IntroExperience';
import FileHolderScene from './components/workspace/FileHolderScene';
import FileOrganizer from './components/FileOrganizer';
import HistoryAndRecoveryView from './components/workspace/HistoryAndRecoveryView';
import SettingsView from './components/workspace/SettingsView';
import ProfileView from './components/workspace/ProfileView';
import FileConverterView from './components/converter/FileConverterView';
import CodeOptimizer from './components/CodeOptimizer';
import { AuthProvider } from './context/AuthContext';
import AuthGate from './components/auth/AuthGate';
import { useCloudMode } from './context/authStore';
import CloudOrganizerView from './components/cloud/CloudOrganizerView';
import CloudConverterView from './components/cloud/CloudConverterView';
import CloudJobsView from './components/cloud/CloudJobsView';

// Phase 3: in cloud runtime mode (web), file work uses uploaded files on the TaskPilot
// server; the local organizer/converter views (which act on folders of this computer) are
// not shown.
function cloudView(activeNav, organizerInitialTab) {
  switch (activeNav) {
    case 'file-organizer':
      return <CloudOrganizerView key="cloud-org" defaultTab={organizerInitialTab || 'preview'} />;
    case 'duplicate-review':
      return <CloudOrganizerView key="cloud-dups" defaultTab="duplicates" />;
    case 'empty-section':
      return <CloudOrganizerView key="cloud-empty" defaultTab="empty" />;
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

function WorkspaceRouter() {
  const { activeNav, organizerInitialTab } = useWorkspace();
  const cloudMode = useCloudMode();

  if (cloudMode) {
    const view = cloudView(activeNav, organizerInitialTab);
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

export default function App() {
  // Phase 1C: the workspace mounts only after sign-in, so no organizer/converter
  // requests run before authentication and signing out clears in-memory workspace state.
  return (
    <AuthProvider>
      <AuthGate>
        <WorkspaceProvider>
          <IntroExperience>
            <WorkspaceRouter />
          </IntroExperience>
        </WorkspaceProvider>
      </AuthGate>
    </AuthProvider>
  );
}
