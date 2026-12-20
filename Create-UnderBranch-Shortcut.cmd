@echo off
setlocal
set "UB_SHORTCUT_MENU="
if "%~1"=="" goto create
if /i not "%~1"=="--start-menu" goto usage
if not "%~2"=="" goto usage
set "UB_SHORTCUT_MENU=1"

:create
set "UB_SHORTCUT_ROOT=%~dp0"
powershell.exe -NoLogo -NoProfile -NonInteractive -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$root = [IO.Path]::GetFullPath($env:UB_SHORTCUT_ROOT);" ^
  "$launcher = Join-Path $root 'Start-UnderBranch.cmd'; $icon = Join-Path $root 'app/static/brand/underbranch.ico';" ^
  "if (!(Test-Path -LiteralPath $launcher -PathType Leaf) -or !(Test-Path -LiteralPath $icon -PathType Leaf)) { throw 'Extract all UnderBranch files before creating the shortcut.' }" ^
  "$folders = @([Environment]::GetFolderPath('DesktopDirectory'));" ^
  "if ($env:UB_SHORTCUT_MENU -eq '1') { $folders += [Environment]::GetFolderPath('Programs') }" ^
  "$shell = New-Object -ComObject WScript.Shell;" ^
  "foreach ($folder in $folders) {" ^
  "  if (!$folder -or !(Test-Path -LiteralPath $folder -PathType Container)) { throw 'The current Windows user folder could not be located.' }" ^
  "  $path = Join-Path $folder 'UnderBranch.lnk'; $link = $shell.CreateShortcut($path);" ^
  "  $link.TargetPath = $launcher; $link.Arguments = ''; $link.WorkingDirectory = $root;" ^
  "  $link.Description = 'Open UnderBranch'; $link.IconLocation = $icon + ',0'; $link.Save();" ^
  "  Write-Host ('Created: ' + $path)" ^
  "}"
if errorlevel 1 (
  pause
  exit /b 1
)
exit /b 0

:usage
echo Usage: Create-UnderBranch-Shortcut.cmd [--start-menu]
exit /b 2
