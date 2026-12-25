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
; installer goes on as before. Each look is one line in %TEMP%\resink-catalog-install-check.log.

!macro RESINK_ENGINES_IN_USE
  ; the answer comes back as the exit code, 100 + the number of engines in use (output text can arrive mangled);
  ; PowerShell itself appends one line to the log: what it counted, or the error it met
  System::Call 'kernel32::SetEnvironmentVariable(t "RESINK_INSTDIR", t "$INSTDIR")'
  System::Call 'kernel32::SetEnvironmentVariable(t "RESINK_APP_EXE", t "${MAINBINARYNAME}.exe")'
  System::Call 'kernel32::SetEnvironmentVariable(t "RESINK_CHECK_LOG", t "$TEMP\resink-catalog-install-check.log")'
  nsExec::ExecToStack `"$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "$$ProgressPreference = 'SilentlyContinue'; try { $$d = $$env:RESINK_INSTDIR.TrimEnd('\') + '\'; $$app = $$d + $$env:RESINK_APP_EXE; $$all = @(Get-CimInstance Win32_Process); $$n = 0; foreach ($$p in $$all) { if ($$p.Name -eq 'resink-catalog-engine.exe' -and $$p.ExecutablePath -and $$p.ExecutablePath.StartsWith($$d, [StringComparison]::OrdinalIgnoreCase)) { $$par = @($$all | Where-Object { $$_.ProcessId -eq $$p.ParentProcessId }); if (-not ($$par.Count -gt 0 -and $$par[0].ExecutablePath -eq $$app)) { $$n++ } } }; Add-Content -Encoding ascii $$env:RESINK_CHECK_LOG ('engines in use under ' + $$d + ': ' + $$n); exit (100 + [Math]::Min($$n, 99)) } catch { Add-Content -Encoding ascii $$env:RESINK_CHECK_LOG ('the look failed: ' + $$_); exit 1 }"`
  Pop $0 ; the exit code, or "error" / "timeout"
  Pop $1 ; the output (not used)
  StrCpy $1 0
  ${If} $0 >= 100
  ${AndIf} $0 < 200
    IntOp $1 $0 - 100
  ${EndIf}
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
