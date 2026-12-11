:: Starts the MNE development setup (mne_setup.py) with the Python of your conda
:: installation, which is found automatically. Arguments are passed on, e.g.
::   mne_setup.bat update mnedev
:: Set MNE_SETUP_CONDA_ROOT to use a specific conda installation.
@echo off
setlocal
set "script_dir=%~dp0"
set "conda_root="

:: 1. Explicit choice
if defined MNE_SETUP_CONDA_ROOT call :try_root "%MNE_SETUP_CONDA_ROOT%"
:: 2. conda initialized in this shell (CONDA_EXE is <root>\Scripts\conda.exe)
if not defined conda_root if defined CONDA_EXE call :try_root "%CONDA_EXE%\..\.."
:: 3. conda on PATH (<root>\Scripts, <root>\condabin or <root>\Library\bin)
if not defined conda_root for /f "delims=" %%c in ('where conda 2^>nul') do (
    call :try_root "%%~dpc.."
    call :try_root "%%~dpc..\.."
)
:: 4. Environments known to conda (the list includes the base installation)
if not defined conda_root if exist "%USERPROFILE%\.conda\environments.txt" (
    for /f "usebackq delims=" %%e in ("%USERPROFILE%\.conda\environments.txt") do call :try_root "%%e"
)
:: 5. Default installation folders
if not defined conda_root for %%d in ("%USERPROFILE%" "%LOCALAPPDATA%" "%ProgramData%" "%SystemDrive%") do (
    for %%n in (miniforge3 miniconda3 anaconda3 mambaforge Miniconda Anaconda) do call :try_root "%%~d\%%n"
)
:: 6. Ask
if not defined conda_root (
    echo Could not find a conda installation automatically.
    set /p "conda_input=Folder of your conda installation (e.g. C:\Users\you\miniconda3): "
)
if not defined conda_root if defined conda_input call :try_root "%conda_input%"
if not defined conda_root (
    echo ERROR: No conda installation found. Install Miniforge or Miniconda first.
    pause
    exit /b 1
)

"%conda_root%\python.exe" "%script_dir%mne_setup.py" --conda-root "%conda_root%" %*
set "exit_code=%errorlevel%"
if not "%exit_code%"=="0" pause
exit /b %exit_code%

:: Usage: call :try_root <folder>; sets conda_root if <folder> is a conda base installation
:try_root
if defined conda_root exit /b 0
if exist "%~f1\python.exe" if exist "%~f1\condabin\conda.bat" set "conda_root=%~f1"
exit /b 0
