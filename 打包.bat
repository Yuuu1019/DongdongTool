@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ========================================
echo   咚咚游戏助手 1.0.0 - 打包脚本
echo ========================================
echo.

where py >nul 2>nul
if errorlevel 1 (
    echo [错误] 找不到 py 启动器，请先安装 Python 3.10+ 并勾选 Add to PATH
    pause
    exit /b 1
)

echo [1/4] 安装依赖...
py -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto fail
py -m pip install -q --disable-pip-version-check pyinstaller
if errorlevel 1 goto fail

echo [2/4] 清理旧产物...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist
if exist "咚咚游戏助手.spec" del /q "咚咚游戏助手.spec"
if exist "冬雨游戏助手.spec" del /q "冬雨游戏助手.spec" 2>nul

for /f "delims=" %%i in ('py -c "from PySide6.QtCore import QLibraryInfo;print(QLibraryInfo.path(QLibraryInfo.TranslationsPath))"') do set QMDIR=%%i

echo [3/4] 打包（单文件，耐心等）...
rem --add-data "core;core" 保留 runner 导出功能所需的同源 .py
rem --add-data "res;res"   保留图标与复选框贴图
rem --windowed 不加控制台窗口
py -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "咚咚游戏助手" ^
  --icon "res\dongdong.ico" ^
  --add-data "styles.qss;." ^
  --add-data "res;res" ^
  --add-data "core;core" ^
  --exclude-module tkinter ^
  --add-data "%QMDIR%\qtbase_zh_CN.qm;translations" ^
  --exclude-module PySide6.QtWebEngineCore ^
  --exclude-module PySide6.QtWebEngineWidgets ^
  --exclude-module PySide6.QtQuick ^
  --exclude-module PySide6.QtQml ^
  --exclude-module PySide6.Qt3DCore ^
  --exclude-module PySide6.QtMultimedia ^
  --exclude-module PySide6.QtCharts ^
  --exclude-module PySide6.QtPdf ^
  main.py
if errorlevel 1 goto fail

echo.
echo ========================================
echo   [完成] dist\咚咚游戏助手.exe
echo ========================================
echo.
pause
exit /b 0

:fail
echo.
echo [失败] 打包出错，看上面的日志
pause
exit /b 1
