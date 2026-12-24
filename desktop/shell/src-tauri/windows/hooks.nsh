; Installer hooks (bundle.windows.nsis.installerHooks), included by Tauri's installer.nsi.
;
; Claude (and any other MCP client) starts `resink-catalog-engine.exe mcp` from the installed engine folder and keeps
; it running. While it runs, the upgrade cannot replace the engine's files. So before anything is copied, and before
; Tauri's own step closes the running app, the installer looks for engine processes started from this install
; folder by something other than this install's app. It never stops them: it asks the person to quit Claude and click
; Retry, or Cancel. A silent install (/S) cannot ask: it writes the reason to the console and stops with an error,
; changing nothing. Engines of another install folder do not count, and neither does the app's own engine, which ends
; with the app when Tauri's step closes it.
;
; The search runs in PowerShell (Win32_Process gives each process's program and parent). The install folder reaches
; it through the environment, so no quote in a folder name can break the command. If PowerShell cannot run, the
; installer goes on as before.

!macro RESINK_ENGINES_IN_USE
  System::Call 'kernel32::SetEnvironmentVariable(t "RESINK_INSTDIR", t "$INSTDIR")'
  System::Call 'kernel32::SetEnvironmentVariable(t "RESINK_APP_EXE", t "${MAINBINARYNAME}.exe")'
  nsExec::ExecToStack `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "$$d = $$env:RESINK_INSTDIR.TrimEnd('\') + '\'; $$app = $$d + $$env:RESINK_APP_EXE; $$all = @(Get-CimInstance Win32_Process); $$n = 0; foreach ($$p in $$all) { if ($$p.Name -eq 'resink-catalog-engine.exe' -and $$p.ExecutablePath -and $$p.ExecutablePath.StartsWith($$d, [StringComparison]::OrdinalIgnoreCase)) { $$par = @($$all | Where-Object { $$_.ProcessId -eq $$p.ParentProcessId }); if (-not ($$par.Count -gt 0 -and $$par[0].ExecutablePath -eq $$app)) { $$n++ } } }; Write-Output $$n"`
  Pop $0 ; the exit code, or "error" / "timeout"
  Pop $1 ; the output: the number of engines in use
  ; one line per look, for support and the desktop checks
  FileOpen $2 "$TEMP\resink-catalog-install-check.log" a
  FileSeek $2 0 END
  FileWrite $2 "engines in use under $INSTDIR: exit $0, output $1$\r$\n"
  FileClose $2
  ${If} $0 != 0
    StrCpy $1 0
  ${EndIf}
  IntOp $1 $1 + 0
!macroend

!macro NSIS_HOOK_PREINSTALL
  resink_engine_check:
    !insertmacro RESINK_ENGINES_IN_USE
    ${If} $1 > 0
      IfSilent 0 resink_engine_ask
        !insertmacro WriteErrorToConsole "Claude is using Resink Catalog ($1 engine process(es) from $INSTDIR). Quit Claude completely, then run the installer again.$\n"
        SetErrorLevel 5
        Abort
      resink_engine_ask:
        MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "Claude is using Resink Catalog. Quit Claude completely (also from the taskbar), then click Retry." IDRETRY resink_engine_check
        Abort "Claude is using Resink Catalog. Nothing was changed."
    ${EndIf}
!macroend
