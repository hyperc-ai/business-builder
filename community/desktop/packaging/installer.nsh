; What the Windows installer and uninstaller do beyond electron-builder's own scripts, which include this file.

; The builder leaves these two out when somebody brings a macro of their own for the running app.
!include "getProcessInfo.nsh"
Var pid

; Before files are replaced or removed. The builder's own way ends every program in the folder at once, robots in the
; middle of their work included. So the running app is asked first (src/main.js, --quit): it stops its robots and ends,
; and the call returns then, or after 40 seconds. What is left after that is ended the builder's way.
!macro customCheckAppRunning
  ${nsProcess::FindProcess} "${APP_EXECUTABLE_FILENAME}" $R0
  ${if} $R0 == 0 ; found
    ${ifNot} ${isUpdated}
      MessageBox MB_OKCANCEL|MB_ICONEXCLAMATION "${PRODUCT_NAME} is running.$\r$\nClick OK to stop its robots and close it." /SD IDOK IDOK askToQuit
      Quit
      askToQuit:
    ${endIf}
    DetailPrint "$(appClosing)"
    ExecWait '"$INSTDIR\${APP_EXECUTABLE_FILENAME}" --quit'
  ${endIf}
  !insertmacro IS_POWERSHELL_AVAILABLE
  !insertmacro _CHECK_APP_RUNNING
!macroend

; The builder's script keeps a copy of every installer, 600 MB, for an updater that this app does not have (src/updater.js).
!macro customInstall
  !ifdef APP_INSTALLER_STORE_FILE
    Delete "$LOCALAPPDATA\${APP_INSTALLER_STORE_FILE}"
    ${GetParent} "$LOCALAPPDATA\${APP_INSTALLER_STORE_FILE}" $R0
    RMDir "$R0" ; only when nothing else is in it
  !endif
!macroend

; Not when a new version takes the place of the old one: that runs this uninstaller too.
!macro customUnInstall
  ${ifNot} ${isUpdated}
    ; "Start when I log in", which src/autostart.js sets
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "${APP_ID}"
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run" "${APP_ID}"
    ; (the builder makes every uninstall silent once the member has agreed: only /S itself says that nobody is there)
    ${GetParameters} $R0
    ClearErrors
    ${GetOptions} $R0 "/S" $R1
    ${if} ${Errors}
      MessageBox MB_OK|MB_ICONINFORMATION "Your businesses, settings and saved keys stay on this computer, in these folders:$\r$\n$\r$\n$PROFILE\hyperc-business$\r$\n$PROFILE\.hyperc-business$\r$\n$\r$\nDelete the folders yourself if you no longer want them."
    ${endIf}
  ${endIf}
!macroend
