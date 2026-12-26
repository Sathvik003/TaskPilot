import {
  useState,
  useEffect,
  useMemo,
  useCallback,
  useRef,
} from 'react';
import {
  WorkspaceContext,
  ACTIVE_EXEC_JOB_STORAGE_KEY,
  DISMISSED_ROLLBACK_STORAGE_KEY,
  USER_PROFILE_STORAGE_KEY,
} from './workspaceStore';
import {
  openFolderPicker,
  getQuickFolders,
  scanFolderWithProgress,
  getSessionHistory,
  previewDuplicateReviewPlan,
  executeNormalOrganizationWithProgress,
  executeDuplicateReviewWithProgress,
  getExecutionJobStatus,
  listExecutionJobs,
  pollExecutionJobUntilDone,
  resumeExecutionJob,
  rollbackSessionWithProgress,
  previewEmptyReviewPlan,
  executeEmptyReviewPlan,
  previewQuarantineRecovery,
  checkBackendHealth,
  getAuthToken,
} from '../services/organizerApi';
import {
  inspectConversionFiles,
  listConversionHistory,
} from '../services/conversionApi';
import {
  DEFAULT_CONVERTER_SHORTCUT,
  doesEventMatchShortcut,
  isEditableTarget,
  loadSavedConverterShortcut,
  saveConverterShortcut,
  validateConverterShortcut,
} from '../utils/conversionShortcuts';
import { useCloudMode } from './authStore';

export function WorkspaceProvider({ children }) {
  // Phase 3: in cloud mode (web) nothing here talks to a backend on this computer; the
  // cloud views use /api/cloud with uploaded files instead.
  const cloudMode = useCloudMode();
  const cloudModeRef = useRef(cloudMode);
  useEffect(() => {
    cloudModeRef.current = cloudMode;
  }, [cloudMode]);
  // Navigation & Top-level desktop state
  const [activeNav, setActiveNav] = useState('dashboard');
  const [organizerInitialTab, setOrganizerInitialTab] = useState('preview');
  const [globalSearchQuery, setGlobalSearchQuery] = useState('');
  const [selectedCategoryBrowse, setSelectedCategoryBrowse] = useState(null);
  const [inspectedFile, setInspectedFile] = useState(null);
  const [backendOnline, setBackendOnline] = useState(null);

  // Reduced-motion preference (tracks OS setting + optional explicit toggle)
  const [reducedMotion, setReducedMotion] = useState(() => {
    if (typeof window !== 'undefined' && window.matchMedia) {
      return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    }
    return false;
  });

  // Frontend-only local user profile (never fabricates backend auth/identity)
  const [userProfile, setUserProfile] = useState(() => {
    const fallback = {
      displayName: 'Sathvik',
      initials: 'S',
      username: '',
      email: '',
      description: '',
    };
    try {
      const raw = window.localStorage.getItem(USER_PROFILE_STORAGE_KEY);
      if (!raw) return fallback;
      const parsed = JSON.parse(raw);
      return {
        displayName:
          typeof parsed?.displayName === 'string' && parsed.displayName.trim()
            ? parsed.displayName.trim()
            : fallback.displayName,
        initials:
          typeof parsed?.initials === 'string' && parsed.initials.trim()
            ? parsed.initials.trim().slice(0, 2).toUpperCase()
            : fallback.initials,
        username: typeof parsed?.username === 'string' ? parsed.username.trim() : '',
        email: typeof parsed?.email === 'string' ? parsed.email.trim() : '',
        description: typeof parsed?.description === 'string' ? parsed.description.trim() : '',
      };
    } catch {
      return fallback;
    }
  });

  const updateUserProfile = useCallback((updates) => {
    setUserProfile((prev) => {
      const nextName =
        typeof updates.displayName === 'string' ? updates.displayName.trim() : prev.displayName;
      const computedInitial = (nextName || 'T').charAt(0).toUpperCase();
      const rawInitials =
        typeof updates.initials === 'string' ? updates.initials.trim().slice(0, 2).toUpperCase() : prev.initials;
      const next = {
        displayName: nextName || 'TaskPilot User',
        initials: rawInitials || computedInitial,
        username: typeof updates.username === 'string' ? updates.username.trim() : prev.username,
        email: typeof updates.email === 'string' ? updates.email.trim() : prev.email,
        description:
          typeof updates.description === 'string' ? updates.description.trim() : (prev.description || ''),
      };
      try {
        window.localStorage.setItem(USER_PROFILE_STORAGE_KEY, JSON.stringify(next));
      } catch {
        // Ignore storage errors cleanly
      }
      return next;
    });
  }, []);

  // Folder & Scanning State
  const [selectedFolder, setSelectedFolder] = useState('');
  const [quickFolders, setQuickFolders] = useState([]);
  const [includeSubfolders, setIncludeSubfolders] = useState(true);
  const [openingPicker, setOpeningPicker] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [scanSeconds, setScanSeconds] = useState(0);
  const [scanProgress, setScanProgress] = useState(null);
  const [scanResult, setScanResult] = useState(null);
  const [lastScanAt, setLastScanAt] = useState(null);
  const [error, setError] = useState(null);

  // Selections for Organization, Duplicate Review & Empty Section
  const [selectedMoves, setSelectedMoves] = useState({});
  const [selectedReviewDuplicates, setSelectedReviewDuplicates] = useState({});
  const [selectedEmptyFiles, setSelectedEmptyFiles] = useState({});
  const [selectedEmptyFolders, setSelectedEmptyFolders] = useState({});

  // Execution, Rollback & Persistent Background Job State
  const [executing, setExecuting] = useState(false);
  const [executingReview, setExecutingReview] = useState(false);
  const [executingEmptyReview, setExecutingEmptyReview] = useState(false);
  const [executionResult, setExecutionResult] = useState(null);
  const [activeExecJob, setActiveExecJob] = useState(null);
  const [resumingJobId, setResumingJobId] = useState(null);
  const [rollingBackId, setRollingBackId] = useState(null);
  const [rollbackResult, setRollbackResult] = useState(null);

  // History, Jobs & Quarantine Recovery
  const [sessionsList, setSessionsList] = useState([]);
  const [executionJobsList, setExecutionJobsList] = useState([]);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [historyError, setHistoryError] = useState(null);
  const [recoveryPreview, setRecoveryPreview] = useState(null);
  const [loadingRecovery, setLoadingRecovery] = useState(false);

  // Scroll container registration for external smooth navigation
  const mainScrollRef = useRef(null);

  // Isolated File Converter & Global Radial Wheel State
  const [converterPaths, setConverterPaths] = useState([]);
  const [converterInspection, setConverterInspection] = useState(null);
  const [converterInspecting, setConverterInspecting] = useState(false);
  const [converterDestination, setConverterDestinationState] = useState(() => {
    try {
      return localStorage.getItem('taskpilot_converter_default_dest') || '';
    } catch {
      return '';
    }
  });
  const setConverterDestination = useCallback((nextDest) => {
    const clean = typeof nextDest === 'string' ? nextDest : '';
    setConverterDestinationState(clean);
    try {
      if (clean.trim()) {
        localStorage.setItem('taskpilot_converter_default_dest', clean);
      } else {
        localStorage.removeItem('taskpilot_converter_default_dest');
      }
    } catch {
      // Ignore storage errors
    }
  }, []);
  const resetConverterDestination = useCallback(() => {
    setConverterDestination('');
  }, [setConverterDestination]);
  const [activeConversionJob, setActiveConversionJob] = useState(null);
  const [conversionHistory, setConversionHistory] = useState([]);
  const [loadingConversionHistory, setLoadingConversionHistory] = useState(false);

  const [converterShortcut, setConverterShortcut] = useState(() => loadSavedConverterShortcut());
  const [isCapturingShortcut, setIsCapturingShortcut] = useState(false);

  const [wheelModalOpen, setWheelModalOpen] = useState(false);
  const [wheelModalKey, setWheelModalKey] = useState(0);
  const [wheelInspection, setWheelInspection] = useState(null);
  const [wheelLoading, setWheelLoading] = useState(false);
  const [wheelError, setWheelError] = useState(null);

  const refreshConversionHistory = useCallback(async () => {
    if (cloudModeRef.current) return;
    setLoadingConversionHistory(true);
    try {
      const rows = await listConversionHistory(50);
      setConversionHistory(rows);
    } catch {
      // Keep prior history cleanly if offline
    } finally {
      setLoadingConversionHistory(false);
    }
  }, []);

  const inspectConverterSelection = useCallback(async (pathsList) => {
    if (!pathsList || pathsList.length === 0) {
      setConverterInspection(null);
      return null;
    }
    setConverterInspecting(true);
    try {
      const res = await inspectConversionFiles(pathsList);
      setConverterInspection(res);
      return res;
    } catch (err) {
      setError(err.message || 'Failed to inspect selected files for conversion.');
      return null;
    } finally {
      setConverterInspecting(false);
    }
  }, []);

  const addConverterFilePaths = useCallback(
    async (newPaths = []) => {
      const cleaned = newPaths.map((p) => (typeof p === 'string' ? p.trim() : '')).filter(Boolean);
      if (cleaned.length === 0) return null;
      const merged = Array.from(new Set([...converterPaths, ...cleaned]));
      setConverterPaths(merged);
      return inspectConverterSelection(merged);
    },
    [converterPaths, inspectConverterSelection],
  );

  const removeConverterFilePath = useCallback(
    async (targetPath) => {
      const next = converterPaths.filter((p) => p !== targetPath);
      setConverterPaths(next);
      return inspectConverterSelection(next);
    },
    [converterPaths, inspectConverterSelection],
  );

  // Reorders the selected files (drag and drop). Only the list order changes: the order is
  // what a merge uses, and no file is touched. No re-inspection is needed (same files).
  const reorderConverterFiles = useCallback((from, to) => {
    if (from === to) return;
    const move = (list) => {
      const next = [...list];
      if (from < 0 || from >= next.length || to < 0 || to >= next.length) return list;
      const [item] = next.splice(from, 1);
      next.splice(to, 0, item);
      return next;
    };
    setConverterInspection((prev) => (prev?.files ? { ...prev, files: move(prev.files) } : prev));
    setConverterPaths((prev) => move(prev));
  }, []);

  // Undo of "remove from list": puts the path back at its old position and inspects again.
  const restoreConverterFilePath = useCallback(
    async (path, index) => {
      if (!path || converterPaths.includes(path)) return null;
      const next = [...converterPaths];
      next.splice(Math.max(0, Math.min(index, next.length)), 0, path);
      setConverterPaths(next);
      return inspectConverterSelection(next);
    },
    [converterPaths, inspectConverterSelection],
  );

  const clearConverterFiles = useCallback(() => {
    setConverterPaths([]);
    setConverterInspection(null);
  }, []);

  const openRadialWheelForFiles = useCallback(async (filePaths = []) => {
    const cleaned = filePaths.map((p) => (typeof p === 'string' ? p.trim() : '')).filter(Boolean);
    if (cleaned.length === 0) return;
    setWheelModalKey((k) => k + 1);
    setWheelModalOpen(true);
    setWheelLoading(true);
    setWheelError(null);
    setWheelInspection(null);
    try {
      const res = await inspectConversionFiles(cleaned);
      setWheelInspection(res);
    } catch (err) {
      setWheelError(err.message || 'Failed to inspect files for conversion.');
    } finally {
      setWheelLoading(false);
    }
  }, []);

  const closeRadialWheelModal = useCallback(() => {
    setWheelModalOpen(false);
  }, []);

  const updateConverterShortcut = useCallback((nextShortcut) => {
    const check = validateConverterShortcut(nextShortcut);
    if (!check.valid) return check;
    saveConverterShortcut(nextShortcut);
    setConverterShortcut(nextShortcut);
    return { valid: true, reason: null };
  }, []);

  const resetConverterShortcut = useCallback(() => {
    saveConverterShortcut(DEFAULT_CONVERTER_SHORTCUT);
    setConverterShortcut(DEFAULT_CONVERTER_SHORTCUT);
  }, []);

  // Global keyboard shortcut listener (Ctrl+Shift+Space by default)
  useEffect(() => {
    const onGlobalKeyDown = (event) => {
      if (isCapturingShortcut || wheelModalOpen) return;
      if (isEditableTarget(event.target)) return;
      // Ignore if another fixed overlay dialog is active
      if (document.querySelector('[role="dialog"], .fixed.inset-0.z-50.bg-black\\/40')) return;

      if (!doesEventMatchShortcut(event, converterShortcut)) return;

      event.preventDefault();

      if (cloudMode) {
        setActiveNav('file-converter'); // cloud files are chosen in the converter, never by path
        return;
      }

      if (inspectedFile && !inspectedFile.isDemo && inspectedFile.path) {
        openRadialWheelForFiles([inspectedFile.path]);
        return;
      }

      if (activeNav === 'file-converter' && converterPaths.length > 0) {
        openRadialWheelForFiles(converterPaths);
        return;
      }

      const selectedOrgPaths = Object.values(selectedMoves)
        .map((m) => m.original_path)
        .filter(Boolean);
      if (activeNav === 'file-organizer' && selectedOrgPaths.length > 0) {
        openRadialWheelForFiles(selectedOrgPaths.slice(0, 25));
        return;
      }

      setActiveNav('file-converter');
    };

    window.addEventListener('keydown', onGlobalKeyDown);
    return () => window.removeEventListener('keydown', onGlobalKeyDown);
  }, [
    activeNav,
    cloudMode,
    converterPaths,
    converterShortcut,
    inspectedFile,
    isCapturingShortcut,
    openRadialWheelForFiles,
    selectedMoves,
    wheelModalOpen,
  ]);

  // Frontend-only rollback notification dismissal + 5-second Undo toast
  const [dismissedRollbackIds, setDismissedRollbackIds] = useState(() => {
    try {
      const raw = window.localStorage.getItem(DISMISSED_ROLLBACK_STORAGE_KEY);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed.filter((id) => typeof id === 'string') : [];
    } catch {
      return [];
    }
  });
  const [dismissUndoToast, setDismissUndoToast] = useState(null);
  const undoTimerRef = useRef(null);
  const undoTargetIdRef = useRef(null);

  useEffect(() => {
    try {
      if (dismissedRollbackIds.length > 0) {
        window.localStorage.setItem(
          DISMISSED_ROLLBACK_STORAGE_KEY,
          JSON.stringify(dismissedRollbackIds)
        );
      } else {
        window.localStorage.removeItem(DISMISSED_ROLLBACK_STORAGE_KEY);
      }
    } catch {
      // Ignore storage errors cleanly
    }
  }, [dismissedRollbackIds]);

  useEffect(() => {
    return () => {
      if (undoTimerRef.current) {
        window.clearTimeout(undoTimerRef.current);
      }
    };
  }, []);

  const dismissRollbackNotification = useCallback((notificationId) => {
    if (!notificationId) return;
    setDismissedRollbackIds((prev) =>
      prev.includes(notificationId) ? prev : [...prev, notificationId]
    );
    if (undoTimerRef.current) {
      window.clearTimeout(undoTimerRef.current);
    }
    undoTargetIdRef.current = notificationId;
    setDismissUndoToast({
      id: notificationId,
      message: 'Rollback notification dismissed.',
    });
    undoTimerRef.current = window.setTimeout(() => {
      undoTargetIdRef.current = null;
      setDismissUndoToast(null);
      undoTimerRef.current = null;
    }, 5000);
  }, []);

  const undoDismissRollbackNotification = useCallback(() => {
    const targetId = undoTargetIdRef.current;
    undoTargetIdRef.current = null;
    setDismissUndoToast(null);
    if (undoTimerRef.current) {
      window.clearTimeout(undoTimerRef.current);
      undoTimerRef.current = null;
    }
    if (targetId) {
      setDismissedRollbackIds((prev) => prev.filter((item) => item !== targetId));
    }
  }, []);

  const clearDismissUndoToast = useCallback(() => {
    undoTargetIdRef.current = null;
    setDismissUndoToast(null);
    if (undoTimerRef.current) {
      window.clearTimeout(undoTimerRef.current);
      undoTimerRef.current = null;
    }
  }, []);

  const restoreAllDismissedRollbackNotifications = useCallback(() => {
    undoTargetIdRef.current = null;
    setDismissedRollbackIds([]);
    setDismissUndoToast(null);
    if (undoTimerRef.current) {
      window.clearTimeout(undoTimerRef.current);
      undoTimerRef.current = null;
    }
  }, []);

  // Sync reduced-motion class on document root
  useEffect(() => {
    if (typeof document !== 'undefined') {
      document.documentElement.classList.toggle('reduced-motion', reducedMotion);
    }
  }, [reducedMotion]);

  // Elapsed timer while scanning
  useEffect(() => {
    if (!scanning) return undefined;
    const interval = setInterval(() => {
      setScanSeconds((prev) => prev + 1);
    }, 1000);
    return () => clearInterval(interval);
  }, [scanning]);

  const refreshHistory = useCallback(async () => {
    if (cloudModeRef.current) return;
    setLoadingHistory(true);
    setHistoryError(null);
    try {
      const [sessions, jobs] = await Promise.all([
        getSessionHistory(30),
        listExecutionJobs(20).catch(() => []),
      ]);
      setSessionsList(sessions);
      setExecutionJobsList(jobs);
    } catch (err) {
      setHistoryError(err.message || 'Failed to load session history.');
    } finally {
      setLoadingHistory(false);
    }
  }, []);

  // Initial mount bootstrap: backend health, quick folders, recent sessions, active job reconnect
  useEffect(() => {
    let isMounted = true;

    async function bootstrap() {
      if (cloudModeRef.current) {
        setBackendOnline(true); // the cloud service already answered sign-in and capabilities
        return;
      }
      const healthy = await checkBackendHealth();
      if (isMounted) setBackendOnline(healthy);
      if (!healthy) return;

      // Eagerly synchronize the session authorization token with the active backend
      getAuthToken(true).catch(() => {});

      try {
        const folders = await getQuickFolders();
        if (isMounted) {
          setQuickFolders(folders.filter((f) => f.exists));
        }
      } catch (err) {
        console.warn('Could not load quick folders:', err.message);
      }

      try {
        const [sessions, jobs] = await Promise.all([
          getSessionHistory(20).catch(() => []),
          listExecutionJobs(10).catch(() => []),
        ]);
        if (isMounted) {
          setSessionsList(sessions);
          setExecutionJobsList(jobs);
        }

        let targetJobId = null;
        const savedRaw = sessionStorage.getItem(ACTIVE_EXEC_JOB_STORAGE_KEY);
        if (savedRaw) {
          try {
            targetJobId = JSON.parse(savedRaw)?.job_id || null;
          } catch {
            sessionStorage.removeItem(ACTIVE_EXEC_JOB_STORAGE_KEY);
          }
        }

        let jobSnapshot = null;
        if (targetJobId) {
          try {
            jobSnapshot = await getExecutionJobStatus(targetJobId);
          } catch {
            sessionStorage.removeItem(ACTIVE_EXEC_JOB_STORAGE_KEY);
          }
        }

        if (!jobSnapshot && jobs.length > 0) {
          jobSnapshot =
            jobs.find((j) => j.status === 'RUNNING') ||
            jobs.find(
              (j) =>
                j.can_resume &&
                (j.status === 'INTERRUPTED' ||
                  j.status === 'PARTIALLY_ROLLED_BACK' ||
                  (j.job_type === 'ROLLBACK' && j.status === 'FAILED'))
            ) ||
            null;
        }

        if (!isMounted || !jobSnapshot) return;

        setActiveExecJob(jobSnapshot);
        if (jobSnapshot.status === 'RUNNING') {
          if (jobSnapshot.job_type === 'DUPLICATE_REVIEW') {
            setExecutingReview(true);
          } else if (jobSnapshot.job_type === 'ROLLBACK') {
            setRollingBackId(jobSnapshot.session_id);
          } else {
            setExecuting(true);
          }

          const finalSnap = await pollExecutionJobUntilDone({
            jobId: jobSnapshot.job_id,
            onProgress: (prog) => {
              if (isMounted) setActiveExecJob(prog);
            },
          });

          if (!isMounted) return;
          sessionStorage.removeItem(ACTIVE_EXEC_JOB_STORAGE_KEY);
          setActiveExecJob(finalSnap);
          setExecuting(false);
          setExecutingReview(false);
          setRollingBackId(null);

          if (finalSnap.job_type === 'ROLLBACK') {
            const rbRes = finalSnap.rollback_result || {
              session_id: finalSnap.session_id,
              status: finalSnap.status,
              restored_count: finalSnap.completed_count,
              skipped_count: finalSnap.skipped_count,
              failed_count: finalSnap.failed_count,
              cumulative_rolled_back_count: finalSnap.completed_count,
              message: finalSnap.phase_label || '',
            };
            setRollbackResult({ ...rbRes, _job: finalSnap });
          } else {
            const baseResult = finalSnap.result || {
              session_id: finalSnap.session_id,
              root_path: finalSnap.folder_path,
              status: finalSnap.status,
              total_requested: finalSnap.total_requested,
              completed_count: finalSnap.completed_count,
              skipped_count: finalSnap.skipped_count,
              failed_count: finalSnap.failed_count,
              operations: [],
              message: finalSnap.phase_label || '',
            };
            setExecutionResult({ ...baseResult, _job: finalSnap });
          }
          getSessionHistory(20)
            .then((s) => isMounted && setSessionsList(s))
            .catch(() => {});
        } else {
          sessionStorage.removeItem(ACTIVE_EXEC_JOB_STORAGE_KEY);
        }
      } catch (err) {
        console.warn('Workspace bootstrap check failed:', err.message);
      }
    }

    bootstrap();
    return () => {
      isMounted = false;
    };
  }, []);

  const populateSelectionsFromScan = useCallback((result) => {
    const initialMoves = {};
    if (result?.organization_plan?.entries) {
      result.organization_plan.entries.forEach((e) => {
        if (e.proposed_action === 'MOVE') {
          initialMoves[e.original_path] = e;
        }
      });
    }
    setSelectedMoves(initialMoves);

    const initialReviewDuplicates = {};
    if (result?.duplicates?.groups) {
      result.duplicates.groups.forEach((g) => {
        g.files.forEach((f) => {
          if (!f.is_suggested_retained) {
            initialReviewDuplicates[f.path] = {
              original_path: f.path,
              filename: f.name,
              expected_hash: g.file_hash,
              expected_size_bytes: f.size_bytes,
              retained_copy_path: g.suggested_retained_path,
              group_id: g.group_id,
            };
          }
        });
      });
    }
    setSelectedReviewDuplicates(initialReviewDuplicates);

    const initEmptyFiles = {};
    (result?.empty_items?.empty_files || []).forEach((ef) => {
      initEmptyFiles[ef.path] = {
        original_path: ef.path,
        expected_size_bytes: ef.size_bytes ?? 0,
        expected_modified_date: ef.modified_date,
      };
    });
    const initEmptyFolders = {};
    (result?.empty_items?.empty_folders || []).forEach((ed) => {
      initEmptyFolders[ed.path] = {
        original_path: ed.path,
        relative_path: ed.relative_path,
      };
    });
    setSelectedEmptyFiles(initEmptyFiles);
    setSelectedEmptyFolders(initEmptyFolders);
  }, []);

  const handleOpenPicker = useCallback(async () => {
    setError(null);
    if (cloudModeRef.current) {
      setActiveNav('file-organizer'); // cloud: files are uploaded there, never picked by path
      return;
    }
    setOpeningPicker(true);
    try {
      const res = await openFolderPicker();
      if (res.selected && res.folder_path) {
        setSelectedFolder(res.folder_path);
      }
    } catch (err) {
      setError(err.message || 'Failed to open folder picker.');
    } finally {
      setOpeningPicker(false);
    }
  }, []);

  const handleSelectQuickFolder = useCallback((folderPath) => {
    setError(null);
    setSelectedFolder(folderPath);
  }, []);

  const handleScan = useCallback(
    async (overrideFolderPath = null) => {
      if (cloudModeRef.current) {
        setActiveNav('file-organizer');
        return null;
      }
      const target = (typeof overrideFolderPath === 'string' ? overrideFolderPath : selectedFolder).trim();
      if (!target) {
        setError('Please select or enter a folder path to scan.');
        return null;
      }
      if (typeof overrideFolderPath === 'string') {
        setSelectedFolder(target);
      }

      setError(null);
      setScanning(true);
      setScanSeconds(0);
      setScanProgress(null);
      try {
        const result = await scanFolderWithProgress({
          folderPath: target,
          includeSubfolders,
          detectDuplicates: true,
          generatePlan: true,
          onProgress: (prog) => setScanProgress(prog),
        });
        setExecutionResult(null);
        setScanResult(result);
        setLastScanAt(new Date().toISOString());
        setBackendOnline(true);
        setSelectedCategoryBrowse(null);
        setInspectedFile(null);
        populateSelectionsFromScan(result);
        return result;
      } catch (err) {
        // Preserve previous valid scanResult cleanly if a new scan fails
        setError(err.message || 'Failed to scan folder.');
        return null;
      } finally {
        setScanning(false);
      }
    },
    [selectedFolder, includeSubfolders, populateSelectionsFromScan]
  );

  const handleClear = useCallback(() => {
    setSelectedFolder('');
    setScanResult(null);
    setLastScanAt(null);
    setError(null);
    setSelectedMoves({});
    setSelectedReviewDuplicates({});
    setSelectedEmptyFiles({});
    setSelectedEmptyFolders({});
    setSelectedCategoryBrowse(null);
    setInspectedFile(null);
    setExecutionResult(null);
    setActiveExecJob((prev) => (prev?.status === 'RUNNING' ? prev : null));
  }, []);

  const handleExecuteNormalOrganization = useCallback(async () => {
    const moves = Object.values(selectedMoves).map((e) => ({
      original_path: e.original_path,
      category: e.category,
      expected_size_bytes: e.size_bytes,
    }));
    if (moves.length === 0) {
      throw new Error('No category moves selected.');
    }

    setExecuting(true);
    setError(null);
    setExecutionResult(null);
    setActiveExecJob(null);
    try {
      const finalStatus = await executeNormalOrganizationWithProgress({
        folderPath: selectedFolder,
        approvedMoves: moves,
        onJobStarted: (jobStart) => {
          sessionStorage.setItem(
            ACTIVE_EXEC_JOB_STORAGE_KEY,
            JSON.stringify({
              job_id: jobStart.job_id,
              job_type: jobStart.job_type,
              folder_path: jobStart.folder_path,
            })
          );
        },
        onProgress: (prog) => setActiveExecJob(prog),
      });

      sessionStorage.removeItem(ACTIVE_EXEC_JOB_STORAGE_KEY);
      setActiveExecJob(finalStatus);
      const resPayload = finalStatus.result || {
        session_id: finalStatus.session_id,
        root_path: finalStatus.folder_path,
        status: finalStatus.status,
        total_requested: finalStatus.total_requested,
        completed_count: finalStatus.completed_count,
        skipped_count: finalStatus.skipped_count,
        failed_count: finalStatus.failed_count,
        operations: [],
        message: finalStatus.phase_label || '',
      };
      setExecutionResult({ ...resPayload, _job: finalStatus });
      if (finalStatus.completed_count > 0) {
        setSelectedMoves({});
      }
      if (finalStatus.status === 'FAILED' && finalStatus.error) {
        setError(finalStatus.error);
      }
      refreshHistory();
      return finalStatus;
    } catch (err) {
      sessionStorage.removeItem(ACTIVE_EXEC_JOB_STORAGE_KEY);
      setError(err.message || 'Organization execution failed.');
      throw err;
    } finally {
      setExecuting(false);
    }
  }, [selectedMoves, selectedFolder, refreshHistory]);

  const handlePreviewDuplicateReview = useCallback(async () => {
    return await previewDuplicateReviewPlan({
      folderPath: selectedFolder,
      selectedDuplicates: Object.values(selectedReviewDuplicates),
      reviewFolderName: 'Duplicates',
    });
  }, [selectedFolder, selectedReviewDuplicates]);

  const handleExecuteDuplicateReview = useCallback(
    async (reviewPreviewData) => {
      if (!reviewPreviewData?.entries) return null;
      setExecutingReview(true);
      setError(null);
      setExecutionResult(null);
      setActiveExecJob(null);
      try {
        const approvedItems = reviewPreviewData.entries
          .filter((e) => e.can_move)
          .map((e) => ({
            original_path: e.original_path,
            expected_hash: e.file_hash,
            expected_size_bytes: e.size_bytes,
            retained_copy_path: e.retained_copy_path,
          }));

        const finalStatus = await executeDuplicateReviewWithProgress({
          folderPath: selectedFolder,
          approvedDuplicates: approvedItems,
          reviewFolderName: 'Duplicates',
          onJobStarted: (jobStart) => {
            sessionStorage.setItem(
              ACTIVE_EXEC_JOB_STORAGE_KEY,
              JSON.stringify({
                job_id: jobStart.job_id,
                job_type: jobStart.job_type,
                folder_path: jobStart.folder_path,
              })
            );
          },
          onProgress: (prog) => setActiveExecJob(prog),
        });

        sessionStorage.removeItem(ACTIVE_EXEC_JOB_STORAGE_KEY);
        setActiveExecJob(finalStatus);
        const resPayload = finalStatus.result || {
          session_id: finalStatus.session_id,
          root_path: finalStatus.folder_path,
          status: finalStatus.status,
          total_requested: finalStatus.total_requested,
          completed_count: finalStatus.completed_count,
          skipped_count: finalStatus.skipped_count,
          failed_count: finalStatus.failed_count,
          operations: [],
          message: finalStatus.phase_label || '',
        };
        setExecutionResult({ ...resPayload, _job: finalStatus });
        if (finalStatus.completed_count > 0) {
          setSelectedReviewDuplicates({});
        }
        if (finalStatus.status === 'FAILED' && finalStatus.error) {
          setError(finalStatus.error);
        }
        refreshHistory();
        return finalStatus;
      } catch (err) {
        sessionStorage.removeItem(ACTIVE_EXEC_JOB_STORAGE_KEY);
        setError(err.message || 'Failed to move duplicates to Desktop\\Duplicates.');
        throw err;
      } finally {
        setExecutingReview(false);
      }
    },
    [selectedFolder, refreshHistory]
  );

  const handlePreviewEmptyReview = useCallback(async () => {
    return await previewEmptyReviewPlan({
      folderPath: selectedFolder,
      selectedEmptyFiles: Object.values(selectedEmptyFiles),
      selectedEmptyFolders: Object.values(selectedEmptyFolders),
    });
  }, [selectedFolder, selectedEmptyFiles, selectedEmptyFolders]);

  const handleExecuteEmptyReview = useCallback(
    async (emptyPreviewData) => {
      if (!emptyPreviewData?.entries) return null;
      setExecutingEmptyReview(true);
      setError(null);
      try {
        const approvedFiles = emptyPreviewData.entries
          .filter((e) => e.can_move && e.item_type === 'EMPTY_FILE')
          .map((e) => ({
            original_path: e.original_path,
            expected_size_bytes: 0,
            expected_modified_date: selectedEmptyFiles[e.original_path]?.expected_modified_date || null,
          }));
        const approvedFolders = emptyPreviewData.entries
          .filter((e) => e.can_move && e.item_type === 'EMPTY_FOLDER')
          .map((e) => ({
            original_path: e.original_path,
            relative_path: e.relative_path,
          }));

        const res = await executeEmptyReviewPlan({
          folderPath: selectedFolder,
          approvedEmptyFiles: approvedFiles,
          approvedEmptyFolders: approvedFolders,
        });
        setSelectedEmptyFiles({});
        setSelectedEmptyFolders({});
        setExecutionResult(res);
        refreshHistory();
        return res;
      } catch (err) {
        setError(err.message || 'Failed to move empty items to Desktop.');
        throw err;
      } finally {
        setExecutingEmptyReview(false);
      }
    },
    [selectedFolder, selectedEmptyFiles, refreshHistory]
  );

  const handleRollback = useCallback(
    async (sessionId, skipConfirm = false) => {
      if (
        !skipConfirm &&
        !window.confirm(
          `Restore files from session '${sessionId}' back to their original locations? Existing files will never be overwritten.`
        )
      ) {
        return null;
      }

      setRollingBackId(sessionId);
      setError(null);
      setRollbackResult(null);
      try {
        const finalStatus = await rollbackSessionWithProgress({
          sessionId,
          onJobStarted: (jobStart) => {
            sessionStorage.setItem(
              ACTIVE_EXEC_JOB_STORAGE_KEY,
              JSON.stringify({
                job_id: jobStart.job_id,
                job_type: jobStart.job_type,
                session_id: jobStart.session_id,
                folder_path: jobStart.folder_path,
              })
            );
          },
          onProgress: (prog) => setActiveExecJob(prog),
        });

        sessionStorage.removeItem(ACTIVE_EXEC_JOB_STORAGE_KEY);
        setActiveExecJob(finalStatus);
        const rbRes = finalStatus.rollback_result || {
          session_id: finalStatus.session_id,
          status: finalStatus.status,
          restored_count: finalStatus.completed_count,
          skipped_count: finalStatus.skipped_count,
          failed_count: finalStatus.failed_count,
          cumulative_rolled_back_count: finalStatus.completed_count,
          message: finalStatus.phase_label || '',
        };
        setRollbackResult({ ...rbRes, _job: finalStatus });
        if (finalStatus.status === 'FAILED' && finalStatus.error) {
          setError(finalStatus.error);
        }
        refreshHistory();
        return finalStatus;
      } catch (err) {
        sessionStorage.removeItem(ACTIVE_EXEC_JOB_STORAGE_KEY);
        setError(err.message || 'Rollback failed.');
        throw err;
      } finally {
        setRollingBackId(null);
      }
    },
    [refreshHistory]
  );

  const handleResumeJob = useCallback(
    async (jobId) => {
      if (!jobId) return null;
      setResumingJobId(jobId);
      setError(null);
      setExecutionResult(null);
      try {
        const jobStart = await resumeExecutionJob(jobId);
        sessionStorage.setItem(
          ACTIVE_EXEC_JOB_STORAGE_KEY,
          JSON.stringify({
            job_id: jobStart.job_id,
            job_type: jobStart.job_type,
            session_id: jobStart.session_id,
            folder_path: jobStart.folder_path,
          })
        );
        if (jobStart.job_type === 'DUPLICATE_REVIEW') {
          setExecutingReview(true);
        } else if (jobStart.job_type === 'ROLLBACK') {
          setRollingBackId(jobStart.session_id);
        } else {
          setExecuting(true);
        }

        const finalStatus = await pollExecutionJobUntilDone({
          jobId: jobStart.job_id,
          onProgress: (prog) => setActiveExecJob(prog),
        });

        sessionStorage.removeItem(ACTIVE_EXEC_JOB_STORAGE_KEY);
        setActiveExecJob(finalStatus);
        if (finalStatus.job_type === 'ROLLBACK') {
          const rbRes = finalStatus.rollback_result || {
            session_id: finalStatus.session_id,
            status: finalStatus.status,
            restored_count: finalStatus.completed_count,
            skipped_count: finalStatus.skipped_count,
            failed_count: finalStatus.failed_count,
            cumulative_rolled_back_count: finalStatus.completed_count,
            message: finalStatus.phase_label || '',
          };
          setRollbackResult({ ...rbRes, _job: finalStatus });
        } else {
          const resPayload = finalStatus.result || {
            session_id: finalStatus.session_id,
            root_path: finalStatus.folder_path,
            status: finalStatus.status,
            total_requested: finalStatus.total_requested,
            completed_count: finalStatus.completed_count,
            skipped_count: finalStatus.skipped_count,
            failed_count: finalStatus.failed_count,
            operations: [],
            message: finalStatus.phase_label || '',
          };
          setExecutionResult({ ...resPayload, _job: finalStatus });
        }
        if (finalStatus.status === 'FAILED' && finalStatus.error) {
          setError(finalStatus.error);
        }
        refreshHistory();
        return finalStatus;
      } catch (err) {
        sessionStorage.removeItem(ACTIVE_EXEC_JOB_STORAGE_KEY);
        setError(err.message || 'Failed to resume remaining job items.');
        throw err;
      } finally {
        setResumingJobId(null);
        setExecuting(false);
        setExecutingReview(false);
        setRollingBackId(null);
      }
    },
    [refreshHistory]
  );

  const handleLoadQuarantineRecoveryPreview = useCallback(async (sessionId) => {
    if (!sessionId?.trim()) return null;
    setLoadingRecovery(true);
    setError(null);
    try {
      const data = await previewQuarantineRecovery({ sessionId });
      setRecoveryPreview(data);
      return data;
    } catch (err) {
      setError(err.message || 'Failed to inspect quarantine recovery.');
      return null;
    } finally {
      setLoadingRecovery(false);
    }
  }, []);

  const navigateToSection = useCallback((navId, tab = null) => {
    if (tab) {
      setOrganizerInitialTab(tab);
    }
    setActiveNav(navId);
    if (mainScrollRef.current) {
      mainScrollRef.current.scrollTop = 0;
    }
  }, []);

  const value = useMemo(
    () => ({
      activeNav,
      setActiveNav,
      organizerInitialTab,
      setOrganizerInitialTab,
      navigateToSection,
      globalSearchQuery,
      setGlobalSearchQuery,
      selectedCategoryBrowse,
      setSelectedCategoryBrowse,
      inspectedFile,
      setInspectedFile,
      backendOnline,
      setBackendOnline,
      cloudMode,
      reducedMotion,
      setReducedMotion,
      userProfile,
      updateUserProfile,
      selectedFolder,
      setSelectedFolder,
      quickFolders,
      includeSubfolders,
      setIncludeSubfolders,
      openingPicker,
      scanning,
      scanSeconds,
      scanProgress,
      scanResult,
      lastScanAt,
      error,
      setError,
      selectedMoves,
      setSelectedMoves,
      selectedReviewDuplicates,
      setSelectedReviewDuplicates,
      selectedEmptyFiles,
      setSelectedEmptyFiles,
      selectedEmptyFolders,
      setSelectedEmptyFolders,
      executing,
      executingReview,
      executingEmptyReview,
      executionResult,
      setExecutionResult,
      activeExecJob,
      resumingJobId,
      rollingBackId,
      rollbackResult,
      setRollbackResult,
      sessionsList,
      executionJobsList,
      loadingHistory,
      historyError,
      recoveryPreview,
      loadingRecovery,
      mainScrollRef,
      converterPaths,
      converterInspection,
      converterInspecting,
      converterDestination,
      setConverterDestination,
      resetConverterDestination,
      activeConversionJob,
      setActiveConversionJob,
      conversionHistory,
      loadingConversionHistory,
      refreshConversionHistory,
      addConverterFilePaths,
      removeConverterFilePath,
      reorderConverterFiles,
      restoreConverterFilePath,
      clearConverterFiles,
      converterShortcut,
      isCapturingShortcut,
      setIsCapturingShortcut,
      updateConverterShortcut,
      resetConverterShortcut,
      wheelModalOpen,
      wheelModalKey,
      wheelInspection,
      wheelLoading,
      wheelError,
      openRadialWheelForFiles,
      closeRadialWheelModal,
      dismissedRollbackIds,
      dismissUndoToast,
      dismissRollbackNotification,
      undoDismissRollbackNotification,
      clearDismissUndoToast,
      restoreAllDismissedRollbackNotifications,
      refreshHistory,
      handleOpenPicker,
      handleSelectQuickFolder,
      handleScan,
      handleClear,
      handleExecuteNormalOrganization,
      handlePreviewDuplicateReview,
      handleExecuteDuplicateReview,
      handlePreviewEmptyReview,
      handleExecuteEmptyReview,
      handleRollback,
      handleResumeJob,
      handleLoadQuarantineRecoveryPreview,
    }),
    [
      activeNav,
      organizerInitialTab,
      navigateToSection,
      globalSearchQuery,
      selectedCategoryBrowse,
      inspectedFile,
      backendOnline,
      cloudMode,
      reducedMotion,
      userProfile,
      updateUserProfile,
      selectedFolder,
      quickFolders,
      includeSubfolders,
      openingPicker,
      scanning,
      scanSeconds,
      scanProgress,
      scanResult,
      lastScanAt,
      error,
      selectedMoves,
      selectedReviewDuplicates,
      selectedEmptyFiles,
      selectedEmptyFolders,
      executing,
      executingReview,
      executingEmptyReview,
      executionResult,
      activeExecJob,
      resumingJobId,
      rollingBackId,
      rollbackResult,
      sessionsList,
      executionJobsList,
      loadingHistory,
      historyError,
      recoveryPreview,
      loadingRecovery,
      converterPaths,
      converterInspection,
      converterInspecting,
      converterDestination,
      setConverterDestination,
      resetConverterDestination,
      activeConversionJob,
      conversionHistory,
      loadingConversionHistory,
      refreshConversionHistory,
      addConverterFilePaths,
      removeConverterFilePath,
      reorderConverterFiles,
      restoreConverterFilePath,
      clearConverterFiles,
      converterShortcut,
      isCapturingShortcut,
      updateConverterShortcut,
      resetConverterShortcut,
      wheelModalOpen,
      wheelModalKey,
      wheelInspection,
      wheelLoading,
      wheelError,
      openRadialWheelForFiles,
      closeRadialWheelModal,
      dismissedRollbackIds,
      dismissUndoToast,
      dismissRollbackNotification,
      undoDismissRollbackNotification,
      clearDismissUndoToast,
      restoreAllDismissedRollbackNotifications,
      refreshHistory,
      handleOpenPicker,
      handleSelectQuickFolder,
      handleScan,
      handleClear,
      handleExecuteNormalOrganization,
      handlePreviewDuplicateReview,
      handleExecuteDuplicateReview,
      handlePreviewEmptyReview,
      handleExecuteEmptyReview,
      handleRollback,
      handleResumeJob,
      handleLoadQuarantineRecoveryPreview,
    ]
  );

  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>;
}
