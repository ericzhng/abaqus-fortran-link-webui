# Abaqus + Fortran Runner & Web UI

Cross-platform toolset to pair Abaqus input decks (`.inp`) with Fortran subroutines (`.f`, `.for`, `.f90`, `.f95`, `.f03`, `.f08`), scan and configure Abaqus/Intel oneAPI Fortran paths in `config/config.json`, run batches across subfolders, and manage everything via a zero-dependency web UI.

## Folder Structure

```text
.
├── .gitignore
├── README.md
├── start_web_ui.bat          # Windows launcher for the Web UI
├── app/
│   ├── abaqus_runner.py      # Cross-platform CLI, scanner, config & runner backend
│   ├── web_app.py            # Zero-dependency HTTP + SSE server
│   ├── run_abaqus_fortran.bat # Windows batch wrapper (MSVC + Intel oneAPI + Abaqus)
│   └── static/
│       └── index.html        # Single-page Web UI
├── config/
│   └── config.json           # Saved solver, compiler, env scripts & default options
└── examples/
    ├── inp/
    │   └── b31_cantilever.inp
    └── inp_fortran/
        ├── DDT-compressible-biaxial.inp
        └── uhyper_ddt.f
```

> `app/run_abaqus_fortran.bat` is actively used by `app/abaqus_runner.py` on Windows to initialize MSVC/Intel oneAPI environments only when a Fortran subroutine is present, safely handle paths containing `(x86)`, and invoke Abaqus.

## Usage

### 1. Web UI (Recommended)

- **Windows**: Double-click `start_web_ui.bat` (forwards extra flags such as `--port 9000` or `--no-browser`).
- **Cross-platform**:
  ```bash
  python app/web_app.py
  ```
  Optional flags: `--host 127.0.0.1`, `--port 8765`, `--no-browser`.

In the browser (`http://127.0.0.1:8765`):
1. **Theme**: Click the sun/moon icon in the top-right header to switch between dark and light mode.
2. **Solver & Compiler Config**: Click **Scan PC for Solvers & Compilers** to detect Abaqus solvers, Fortran compilers (`ifx`, `ifort`, `gfortran`, `flang`), Intel oneAPI env scripts, MSVC `vcvars64.bat`, and physical CPU core count. Pick your choices and click **Save Config** (persisted to `config/config.json`).
3. **Default CPUs**: Type a number or click the `▾` arrow in the editable combobox. Values above the PC's physical core count are clamped to the maximum with a warning.
4. **Load Cases**: Click **Browse...** to pick a folder via your OS dialog (or paste a path and press `Enter`). Cases and the collapsible file tree load automatically.
5. **View ASCII Files**: Click any ASCII file (`.inp`, `.f`, `.f90`, `.dat`, `.msg`, `.sta`, `.log`, etc.) in the tree to view it with line numbers and copy support.
6. **Run & Monitor**: Use **Dry Run (Preview)** to inspect resolved commands without running Abaqus, or **Execute Selected** to run cases with live progress and streaming console logs. Cases without a Fortran subroutine skip Intel/MSVC initialization automatically.

### 2. Command Line (Cross-Platform)

```bash
# Scan PC for Abaqus solvers, Fortran compilers, and physical CPU cores
python app/abaqus_runner.py --scan

# Discover cases in a folder (and subfolders) without running
python app/abaqus_runner.py examples --list

# Preview exact commands without executing Abaqus
python app/abaqus_runner.py examples --dry-run

# Run all discovered cases using config/config.json settings
python app/abaqus_runner.py /path/to/cases --cpus 4

# Override extra Abaqus arguments or config path
python app/abaqus_runner.py /path/to/cases --config config/config.json --extra "interactive ask_delete=OFF"
```

### 3. Windows Batch Wrapper Directly

```bat
app\run_abaqus_fortran.bat "E:\cases\model1" model1.inp umat.f 4
```

Optional environment variable overrides:
- `ABAQUS_EXE` — Full path to `abaqus.bat`
- `FORTRAN_ENV_SCRIPT` — Full path to Intel oneAPI `setvars.bat` or `vars.bat`
- `MSVC_ENV_SCRIPT` — Full path to Visual Studio `vcvars64.bat`
- `EXTRA_ARGS` — Extra Abaqus flags (default: `interactive ask_delete=OFF`; preserves `key=value` flags)
- `DRY_RUN=1` — Print the resolved command sequence without running Abaqus

## Notes

- **Intel oneAPI 2025+ (`ifx`) on Windows**: Newer oneAPI releases ship `ifx.exe` instead of classic `ifort.exe`. If your Abaqus version expects `ifort`, point to a classic `ifort` install or configure `compile_fortran` in `abaqus_v6.env`.
- **Examples**:
  - `examples/inp/b31_cantilever.inp` — Standalone cantilever beam (no Fortran subroutine).
  - `examples/inp_fortran/DDT-compressible-biaxial.inp` + `uhyper_ddt.f` — Compressible DDT hyperelastic `UHYPER` subroutine (`*Hyperelastic, user, type=COMPRESSIBLE, properties=5`).
- **Lint & Type Check**:
  ```bash
  uvx ruff check app/abaqus_runner.py app/web_app.py
  uvx ruff format --check app/abaqus_runner.py app/web_app.py
  uvx mypy app/abaqus_runner.py app/web_app.py
  ```
