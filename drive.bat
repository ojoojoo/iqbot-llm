@echo off
rem ---------------------------------------------------------------
rem  Let the local model drive the robot.
rem
rem    drive.bat          120 rounds, about 20 minutes
rem    drive.bat 40       40 rounds
rem    drive.bat 20 --mock   no robot needed, prints what it would do
rem
rem  Ctrl-C stops it at any time; the robot is halted and tidied up
rem  on the way out, so it will not drive off while you are not looking.
rem ---------------------------------------------------------------
setlocal

cd /d "%~dp0"

rem Your robot's hostname lives in local.cmd, which git ignores, so a real
rem address on a home network never reaches the public repository.
rem local.cmd is one line:   set IQBOT_HOST=iqbot.yourdomain.local
if exist local.cmd call local.cmd
if "%IQBOT_HOST%"=="" set IQBOT_HOST=iqbot.local

set ROUNDS=%1
if "%ROUNDS%"=="" set ROUNDS=120

echo.
echo   robot  : %IQBOT_HOST%
echo   rounds : %ROUNDS%
echo.

rem --- is Ollama actually up? a clear message beats a stack trace -------
curl -s -m 5 -o nul http://localhost:11434/api/tags
if errorlevel 1 (
  echo   Ollama is not answering on localhost:11434.
  echo   Start it ^(or the Ollama app^) and run this again.
  echo.
  pause
  exit /b 1
)

rem llmdrive.py checks the bridge itself and says so plainly if the robot
rem is not linked, so there is no separate ping step here. The diagnostic
rem tools for the bridge live in the iqbot-bridge repository.

echo.
python -X utf8 -u llmdrive.py %ROUNDS% %2 %3

echo.
echo   done. close this window, or run drive.bat again.
pause
