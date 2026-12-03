; Installer hooks. The big files (model, ClamAV, Chromium, job database) live in %LOCALAPPDATA%\Auto-Downloader, outside the
; install folder. Remove them only when the user ticks "Delete the application data" in the uninstaller.
; Files in the downloads folder are never touched.
!macro NSIS_HOOK_POSTUNINSTALL
  ${If} $DeleteAppDataCheckboxState = 1
  ${AndIfNot} $UpdateMode = 1
    RMDir /r "$LOCALAPPDATA\Auto-Downloader"
  ${EndIf}
!macroend
