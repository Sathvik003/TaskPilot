; TaskPilot NSIS additions (Phase 4 Step 6).
; The uninstaller removes the program folder only. User data is never deleted here:
; deleteAppDataOnUninstall is false, and nothing below touches %APPDATA%\TaskPilot,
; %LOCALAPPDATA%\TaskPilot (history, conversions, backups, public-key cache), Windows
; Credential/DPAPI-protected sign-in data, converted files or organized folders.

!macro customUnInstall
  DetailPrint "TaskPilot was removed. Your history, converted files, backups and sign-in data were kept."
!macroend
