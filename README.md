# Abaqus + Fortran Runner & Web UI

Cross-platform toolset to pair Abaqus input decks (`.inp`) with Fortran subroutines (`.f`, `.for`, `.f90`, `.f95`, `.f03`, `.f08`), configure Intel oneAPI Fortran and Abaqus solver paths in `config.json`, run batches across subfolders, and manage everything via a zero-dependency web UI.

## Files

- `run_abaqus_fortran.bat` — Windows batch wrapper integrating Intel oneAPI Fortran (`setvars.bat` / `vars.bat`), optional MSVC (`vcvars64.bat`), and Abaqus.
- `abaqus_runner.py` — Cross-platform Python CLI & backend module (scanner, config loader/saver, case discovery, runner with live log streaming and `--dry-run`).
- `web_app.py` — Zero-dependency Python HTTP + SSE server backing the web UI.
- `static/index.html` — Single-page web UI with compiler/solver scanner, case execution progress, collapsible folder tree, and ASCII file viewer.
- `config.json` — Saved Abaqus solver, Fortran compiler, environment script paths, and default run options.

## Quick Start

### 1. Start the Web UI (Windows / Linux / macOS)

On Windows, double-click `start_web_ui.bat` (or run it from a terminal), or cross-platform:

```bash
python web_app.py
```

Open `http://127.0.0.1:8765` in your browser:
1. Click **Scan PC for Solvers & Compilers** to detect installed Abaqus solvers, Fortran compilers (`ifx`, `ifort`, `gfortran`), Intel oneAPI env scripts, and MSVC `vcvars64.bat`.
2. Choose the desired solver/compiler and click **Save Config** (persisted to `config.json`).
3. Enter a simulation root folder and click **Load Folder** to populate the discovered cases and the collapsible file tree.
4. Click any ASCII file (`.inp`, `.f`, `.f90`, `.dat`, `.msg`, `.sta`, `.log`, etc.) to view it with line numbers.
5. Use **Dry Run (Preview)** to inspect resolved commands without running Abaqus, or **Execute Selected** to run them with live progress and streaming logs.

### 2. Run from Command Line (Cross-Platform)

```bash
# Scan PC for installed Abaqus and Fortran compilers
python abaqus_runner.py --scan

# Discover cases in a folder (and subfolders)
python abaqus_runner.py /path/to/cases --list

# Preview exact commands without executing Abaqus
python abaqus_runner.py /path/to/cases --dry-run

# Run all discovered cases using config.json settings
python abaqus_runner.py /path/to/cases --cpus 4
```

### 3. Run the Windows Batch File Directly

```bat
run_abaqus_fortran.bat "E:\cases\model1" model1.inp umat.f 4 interactive ask_delete=OFF
```

You can also set `DRY_RUN=1` to print the exact command sequence without launching Abaqus.

> **Note for Intel oneAPI 2025+ (`ifx`) on Windows**: Newer oneAPI releases ship `ifx.exe` instead of `ifort.exe`. If your Abaqus version expects `ifort`, either install/point to the classic `ifort` compiler or configure `compile_fortran` in your `abaqus_v6.env`.
