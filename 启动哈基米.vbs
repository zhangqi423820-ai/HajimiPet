Option Explicit

Dim fso, shell, rootDir, logsDir, ts
Dim pythonwExe, runSilentPy, electronExe, frontendDir

Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

rootDir = fso.GetParentFolderName(WScript.ScriptFullName)
logsDir = rootDir & "\logs"
If Not fso.FolderExists(logsDir) Then
  fso.CreateFolder(logsDir)
End If

Sub WriteLog(msg)
  On Error Resume Next
  Set ts = fso.OpenTextFile(logsDir & "\launcher.log", 8, True, 0)
  ts.WriteLine Now & " [INFO] " & msg
  ts.Close
End Sub

Sub KillExistingHajimiElectron(targetExePath)
  On Error Resume Next
  Dim wmi, procs, p, exePath
  Set wmi = GetObject("winmgmts:\\.\root\cimv2")
  Set procs = wmi.ExecQuery("SELECT ProcessId, ExecutablePath FROM Win32_Process WHERE Name = 'electron.exe'")
  For Each p In procs
    exePath = ""
    If Not IsNull(p.ExecutablePath) Then exePath = LCase(CStr(p.ExecutablePath))
    If exePath = LCase(targetExePath) Then
      p.Terminate()
      WriteLog "Terminated stale HajimiPet electron.exe PID=" & p.ProcessId
    End If
  Next
End Sub

pythonwExe = rootDir & "\backend\.venv\Scripts\pythonw.exe"
runSilentPy = rootDir & "\backend\run_silent.py"
frontendDir = rootDir & "\frontend"
electronExe = frontendDir & "\node_modules\electron\dist\electron.exe"

WriteLog "=== Silent Launch HajimiPet ==="

' 启动前先精准清理当前项目残留的旧 Electron 实例（绝不误杀其他 Electron 软件）
KillExistingHajimiElectron electronExe
WScript.Sleep 600

If fso.FileExists(pythonwExe) And fso.FileExists(runSilentPy) Then
  shell.CurrentDirectory = rootDir & "\backend"
  shell.Run """" & pythonwExe & """ """ & runSilentPy & """", 0, False
  WriteLog "Started hidden backend: pythonw.exe run_silent.py"
Else
  WriteLog "Missing backend executable: " & pythonwExe
End If

WScript.Sleep 1200

If fso.FileExists(electronExe) Then
  shell.CurrentDirectory = frontendDir
  shell.Run """" & electronExe & """ .", 1, False
  WriteLog "Started Electron GUI frontend"
Else
  WriteLog "Missing Electron executable: " & electronExe
End If
