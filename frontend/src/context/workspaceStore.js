import { createContext, useContext } from 'react';

export const ACTIVE_EXEC_JOB_STORAGE_KEY = 'taskpilot_active_exec_job';
export const DISMISSED_ROLLBACK_STORAGE_KEY = 'taskpilot_dismissed_rollback_notifications';
export const USER_PROFILE_STORAGE_KEY = 'taskpilot_user_profile';

export const WorkspaceContext = createContext(null);

export function useWorkspace() {
  const ctx = useContext(WorkspaceContext);
  if (!ctx) {
    throw new Error('useWorkspace must be used inside WorkspaceProvider.');
  }
  return ctx;
}
