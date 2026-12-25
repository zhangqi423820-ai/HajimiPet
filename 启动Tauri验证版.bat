@echo off
chcp 65001 >nul
setlocal
set "ROOT=%~dp0"
set "EXE=%ROOT%src-tauri\target\release\hajimi-pet-tauri.exe"
set "BE_PYW=%ROOT%..\HajimiPet\backend\.venv\Scripts\pythonw.exe"
set "BE_RUN=%ROOT%..\HajimiPet\backend\run_silent.py"

if not exist "%EXE%" goto missing_exe

powershell -NoProfile -Command "try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8765/api/health' -TimeoutSec 2 -UseBasicParsing; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }"
if errorlevel 1 goto start_backend
goto launch_tauri

:start_backend
if exist "%BE_PYW%" if exist "%BE_RUN%" (
  echo [信息] 正在后台静默启动 HajimiPet 本地后端 127.0.0.1:8765 ...
  start "" /D "%ROOT%..\HajimiPet\backend" "%BE_PYW%" "%BE_RUN%"
  timeout /t 2 /nobreak >nul
) else (
  echo [警告] 未检测到 8765 后端且未找到现役 pythonw.exe，请先手动启动后端。
)

:launch_tauri
echo [信息] 正在启动 HajimiPet-Tauri 阶段 1 验证版...
start "" /D "%ROOT%" "%EXE%"
endlocal
exit /b 0

:missing_exe
echo [错误] 未找到编译产物: %EXE%
echo 请先在 src-tauri 目录执行 cargo build --release
pause
exit /b 1
