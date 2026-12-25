@echo off
setlocal EnableExtensions EnableDelayedExpansion

REM ============================================================================
REM run_abaqus_fortran.bat
REM Integrates Intel oneAPI Fortran (+ optional MSVC vcvars64.bat) with Abaqus
REM and runs an input deck (.inp) with an optional Fortran subroutine (.f/.f90)
REM inside the specified case directory.
REM
REM Usage:
REM   run_abaqus_fortran.bat <case_dir> <inp_file> [user_subroutine] [cpus] [extra_args...]
REM
REM Optional environment overrides (used by abaqus_runner.py):
REM   ABAQUS_EXE         - Full path to abaqus.bat (default: abaqus.bat in PATH)
REM   FORTRAN_ENV_SCRIPT - Full path to Intel oneAPI setvars.bat or vars.bat
REM   MSVC_ENV_SCRIPT    - Full path to Visual Studio vcvars64.bat (if needed)
REM   FORTRAN_COMPILER   - Optional compiler path (for logging / diagnostics)
REM   DRY_RUN            - Set to 1 to print the resolved command without running
REM ============================================================================

if "%~1"=="" goto :usage
if "%~2"=="" goto :usage

set "CASE_DIR=%~1"
set "INP_FILE=%~2"
set "USER_SUB=%~3"
set "CPUS=%~4"
if "%CPUS%"=="" set "CPUS=1"

REM Optional extra args may be passed via EXTRA_ARGS env var (preferred, preserves key=value)
REM or as remaining command-line arguments starting at arg 5.
if defined EXTRA_ARGS goto :args_done
set "EXTRA_ARGS="
shift
shift
shift
shift
:collect_args
if "%~1"=="" goto :args_done
set "EXTRA_ARGS=!EXTRA_ARGS! %~1"
shift
goto :collect_args
:args_done
if not defined EXTRA_ARGS set "EXTRA_ARGS=interactive ask_delete=OFF"
if not defined ABAQUS_EXE set "ABAQUS_EXE=abaqus.bat"

REM Auto-detect Intel oneAPI setvars.bat only when a Fortran subroutine is provided
if "!USER_SUB!"=="" goto :skip_auto_fortran
if not defined FORTRAN_ENV_SCRIPT (
    if exist "C:\Program Files (x86)\Intel\oneAPI\setvars.bat" (
        set "FORTRAN_ENV_SCRIPT=C:\Program Files (x86)\Intel\oneAPI\setvars.bat"
    ) else if exist "C:\Program Files\Intel\oneAPI\setvars.bat" (
        set "FORTRAN_ENV_SCRIPT=C:\Program Files\Intel\oneAPI\setvars.bat"
    )
)
:skip_auto_fortran

REM Derive job name from input filename (without extension)
for %%F in ("%INP_FILE%") do set "JOB_NAME=%%~nF"

echo [INFO] Case directory : !CASE_DIR!
echo [INFO] Input file     : !INP_FILE!
echo [INFO] Job name       : !JOB_NAME!
if not "!USER_SUB!"=="" goto :log_sub
echo [INFO] User subroutine: ^(none^)
goto :log_solver
:log_sub
echo [INFO] User subroutine: !USER_SUB!
:log_solver
echo [INFO] Abaqus solver  : !ABAQUS_EXE!
if "!USER_SUB!"=="" goto :log_resources
if defined FORTRAN_COMPILER echo [INFO] Fortran comp   : !FORTRAN_COMPILER!
if defined FORTRAN_ENV_SCRIPT echo [INFO] Fortran env    : !FORTRAN_ENV_SCRIPT!
if defined MSVC_ENV_SCRIPT echo [INFO] MSVC env       : !MSVC_ENV_SCRIPT!
:log_resources
echo [INFO] CPUs           : !CPUS!
echo [INFO] Extra args     : !EXTRA_ARGS!

if not exist "!CASE_DIR!" (
    echo [ERROR] Case directory does not exist: !CASE_DIR!
    exit /b 1
)

REM Build Abaqus command line
set "ABQ_CMD=call "!ABAQUS_EXE!" job="!JOB_NAME!" input="!INP_FILE!""
if not "!USER_SUB!"=="" set "ABQ_CMD=!ABQ_CMD! user="!USER_SUB!""
set "ABQ_CMD=!ABQ_CMD! cpus=!CPUS! !EXTRA_ARGS!"

if "!DRY_RUN!"=="1" goto :dry_run

REM Only initialize MSVC / Intel Fortran environments when a user subroutine is provided
if "!USER_SUB!"=="" goto :run_abq

if not defined MSVC_ENV_SCRIPT goto :after_msvc
if not exist "!MSVC_ENV_SCRIPT!" (
    echo [WARN] MSVC env script not found: !MSVC_ENV_SCRIPT!
    goto :after_msvc
)
echo [INFO] Initializing MSVC environment...
call "!MSVC_ENV_SCRIPT!" >nul
if errorlevel 1 echo [WARN] MSVC env script returned errorlevel !errorlevel!. Continuing...
:after_msvc

if not defined FORTRAN_ENV_SCRIPT goto :run_abq
if not exist "!FORTRAN_ENV_SCRIPT!" (
    echo [WARN] Fortran env script not found: !FORTRAN_ENV_SCRIPT!
    goto :run_abq
)
echo [INFO] Initializing Intel Fortran environment...
call "!FORTRAN_ENV_SCRIPT!" intel64 >nul
if errorlevel 1 echo [WARN] Fortran env script returned errorlevel !errorlevel!. Continuing...

:run_abq
pushd "!CASE_DIR!"
if errorlevel 1 (
    echo [ERROR] Failed to enter case directory: !CASE_DIR!
    exit /b 1
)

echo [INFO] Executing: !ABQ_CMD!
!ABQ_CMD!
set "EXIT_CODE=!errorlevel!"
popd

if not "!EXIT_CODE!"=="0" (
    echo [ERROR] Abaqus exited with code !EXIT_CODE!.
    exit /b !EXIT_CODE!
)

echo [INFO] Job "!JOB_NAME!" finished successfully.
exit /b 0

:dry_run
echo [DRY-RUN] pushd "!CASE_DIR!"
if "!USER_SUB!"=="" goto :dry_run_abq
if defined MSVC_ENV_SCRIPT echo [DRY-RUN] call "!MSVC_ENV_SCRIPT!"
if defined FORTRAN_ENV_SCRIPT echo [DRY-RUN] call "!FORTRAN_ENV_SCRIPT!" intel64
:dry_run_abq
echo [DRY-RUN] !ABQ_CMD!
echo [DRY-RUN] popd
exit /b 0

:usage
echo Usage:
echo   %~nx0 ^<case_dir^> ^<inp_file^> [user_subroutine] [cpus] [extra_args...]
echo.
echo Example:
echo   %~nx0 "E:\cases\model1" model1.inp umat.f 4 interactive ask_delete=OFF
exit /b 2
