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

function WorkspaceRouter() {
  const { activeNav, organizerInitialTab } = useWorkspace();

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
  return (
    <WorkspaceProvider>
      <IntroExperience>
        <WorkspaceRouter />
      </IntroExperience>
    </WorkspaceProvider>
  );
}
