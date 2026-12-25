#!/usr/bin/env python3
"""Cross-platform Abaqus + Fortran runner, system scanner, and config manager."""

from __future__ import annotations

import argparse
import contextlib
import glob
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TypedDict


class CommandSpec(TypedDict):
    argv: list[str]
    env: dict[str, str]
    cwd: str
    preview: str
    cpu_warning: str


BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "config.json"
DEFAULT_BAT_PATH = BASE_DIR / "run_abaqus_fortran.bat"

FORTRAN_EXTENSIONS = {".f", ".for", ".f90", ".f95", ".f03", ".f08"}
INP_EXTENSION = ".inp"

DEFAULT_CONFIG: dict[str, object] = {
    "abaqus_path": "",
    "fortran_compiler_path": "",
    "fortran_env_script": "",
    "msvc_env_script": "",
    "default_cpus": 1,
    "default_extra_args": "interactive ask_delete=OFF",
    "default_work_dir": "",
}


@dataclass
class SimulationCase:
    case_id: str
    case_dir: str
    rel_dir: str
    inp_file: str
    fortran_file: str = ""
    extra_fortran_files: list[str] = field(default_factory=list)
    status: str = "pending"  # pending | running | completed | failed | cancelled
    exit_code: int | None = None
    command_preview: str = ""
    started_at: float | None = None
    finished_at: float | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def is_windows() -> bool:
    return os.name == "nt" or platform.system().lower().startswith("win")


def get_max_cpus() -> int:
    """Return physical CPU core count (excluding SMT/hyper-threading logical threads)."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        if is_windows():
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "(Get-CimInstance Win32_Processor | Measure-Object -Property NumberOfCores -Sum).Sum",
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
            val = proc.stdout.strip()
            if proc.returncode == 0 and val.isdigit() and int(val) > 0:
                return int(val)
        elif platform.system().lower() == "darwin":
            proc = subprocess.run(
                ["sysctl", "-n", "hw.physicalcpu"],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
            val = proc.stdout.strip()
            if proc.returncode == 0 and val.isdigit() and int(val) > 0:
                return int(val)
        else:
            # Linux: count unique (physical id, core id) pairs from /proc/cpuinfo
            cpuinfo = Path("/proc/cpuinfo")
            if cpuinfo.exists():
                cores = set()
                phys_id = "0"
                for line in cpuinfo.read_text(
                    encoding="utf-8", errors="ignore"
                ).splitlines():
                    if line.startswith("physical id"):
                        phys_id = line.split(":", 1)[1].strip()
                    elif line.startswith("core id"):
                        core_id = line.split(":", 1)[1].strip()
                        cores.add((phys_id, core_id))
                if cores:
                    return len(cores)
    return max(1, os.cpu_count() or 1)


def clamp_cpus(
    value: object, on_log: Callable[[str], None] | None = None
) -> tuple[int, str]:
    max_cpus = get_max_cpus()
    warning = ""
    try:
        if isinstance(value, bool):
            raise TypeError("Boolean is not a valid CPU count.")
        cpus = int(value) if isinstance(value, (int, float, str)) else int(str(value))
    except (TypeError, ValueError):
        cpus = 1
        warning = f"Invalid CPU count '{value}'; defaulting to 1."
    if cpus < 1:
        cpus = 1
        warning = "CPU count must be at least 1; set to 1."
    elif cpus > max_cpus:
        warning = f"Requested CPU count ({cpus}) exceeds PC physical cores ({max_cpus}); reduced to {max_cpus}."
        cpus = max_cpus
    if warning and on_log:
        on_log(f"[WARN] {warning}")
    return cpus, warning


def load_config(config_path: Path | None = None) -> dict[str, object]:
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    cfg = dict(DEFAULT_CONFIG)
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception as exc:
            raise RuntimeError(f"Failed to read config {path}: {exc}") from exc
    return cfg


def save_config(
    cfg: dict[str, object], config_path: Path | None = None
) -> dict[str, object]:
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    merged = dict(DEFAULT_CONFIG)
    for k in DEFAULT_CONFIG:
        if k in cfg:
            merged[k] = cfg[k]
    merged["default_cpus"], _ = clamp_cpus(merged.get("default_cpus", 1))
    path.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    return merged


def _dedupe_paths(paths: list[str]) -> list[str]:
    seen = set()
    result = []
    for p in paths:
        if not p:
            continue
        norm = (
            os.path.normcase(os.path.normpath(p))
            if is_windows()
            else os.path.normpath(p)
        )
        if norm not in seen:
            seen.add(norm)
            result.append(os.path.normpath(p))
    return result


def _safe_glob(pattern: str) -> list[str]:
    try:
        return glob.glob(pattern, recursive=True)
    except OSError:
        return []


def scan_abaqus_installations() -> list[dict[str, str]]:
    found: list[str] = []
    candidates = ["abaqus.bat", "abaqus"] if is_windows() else ["abaqus"]
    for name in candidates:
        w = shutil.which(name)
        if w:
            found.append(w)

    if is_windows():
        roots = [
            r"C:\SIMULIA\Commands",
            r"D:\SIMULIA\Commands",
            r"E:\SIMULIA\Commands",
            r"C:\Program Files\Dassault Systemes\SIMULIA\Commands",
            r"C:\Program Files\SIMULIA\Commands",
        ]
        for r in roots:
            if os.path.isdir(r):
                found.extend(_safe_glob(os.path.join(r, "abaqus.bat")))
                found.extend(_safe_glob(os.path.join(r, "abq*.bat")))
                # Exclude CAE/ODB opener helpers
        found = [
            p
            for p in found
            if not re.search(
                r"abq_(cae|odb)_open\.bat$", os.path.basename(p), re.IGNORECASE
            )
        ]
    else:
        search_globs = [
            "/opt/SIMULIA/Commands/abaqus",
            "/opt/SIMULIA/Commands/abq*",
            "/usr/local/SIMULIA/Commands/abaqus",
            "/usr/local/bin/abaqus",
            "/opt/abaqus*/Commands/abaqus",
            os.path.expanduser("~/SIMULIA/Commands/abaqus"),
        ]
        for pattern in search_globs:
            for p in _safe_glob(pattern):
                if os.path.isfile(p) and os.access(p, os.X_OK):
                    found.append(p)

    results = []
    for p in _dedupe_paths(found):
        if os.path.isfile(p):
            label = f"{os.path.basename(p)} ({os.path.dirname(p)})"
            results.append({"name": os.path.basename(p), "path": p, "label": label})
    return results


def scan_fortran_compilers() -> list[dict[str, str]]:
    found: list[str] = []
    compiler_names = (
        ["ifx.exe", "ifort.exe", "gfortran.exe", "flang.exe"]
        if is_windows()
        else ["ifx", "ifort", "gfortran", "flang"]
    )
    for name in compiler_names:
        w = shutil.which(name)
        if w:
            found.append(w)

    if is_windows():
        patterns = [
            r"C:\Program Files (x86)\Intel\oneAPI\compiler\*\bin\ifx.exe",
            r"C:\Program Files (x86)\Intel\oneAPI\compiler\*\bin\ifort.exe",
            r"C:\Program Files (x86)\Intel\oneAPI\compiler\*\bin\intel64\ifort.exe",
            r"C:\Program Files\Intel\oneAPI\compiler\*\bin\ifx.exe",
            r"C:\Program Files\Intel\oneAPI\compiler\*\bin\ifort.exe",
            r"C:\Program Files (x86)\IntelSWTools\compilers_and_libraries_*\windows\bin\intel64\ifort.exe",
            r"C:\mingw64\bin\gfortran.exe",
            r"C:\msys64\mingw64\bin\gfortran.exe",
            r"C:\msys64\ucrt64\bin\gfortran.exe",
            r"C:\Strawberry\c\bin\gfortran.exe",
        ]
        for pat in patterns:
            found.extend(_safe_glob(pat))
    else:
        patterns = [
            "/opt/intel/oneapi/compiler/*/bin/ifx",
            "/opt/intel/oneapi/compiler/*/bin/ifort",
            "/opt/intel/oneapi/compiler/*/linux/bin/intel64/ifort",
            "/usr/bin/gfortran*",
            "/usr/local/bin/gfortran*",
            "/opt/homebrew/bin/gfortran*",
            os.path.expanduser("~/intel/oneapi/compiler/*/bin/ifx"),
            os.path.expanduser("~/intel/oneapi/compiler/*/bin/ifort"),
        ]
        for pat in patterns:
            for p in _safe_glob(pat):
                if os.path.isfile(p) and os.access(p, os.X_OK):
                    found.append(p)

    results = []
    for p in _dedupe_paths(found):
        if os.path.isfile(p):
            kind = (
                "intel"
                if any(k in os.path.basename(p).lower() for k in ("ifort", "ifx"))
                else "gnu/other"
            )
            # Try extracting version/folder hint without executing slow binaries
            parent_hint = os.path.dirname(p)
            results.append(
                {
                    "name": os.path.basename(p),
                    "path": p,
                    "kind": kind,
                    "label": f"{os.path.basename(p)} [{kind}] ({parent_hint})",
                }
            )
    return results


def scan_env_scripts() -> list[dict[str, str]]:
    found: list[str] = []
    if is_windows():
        patterns = [
            r"C:\Program Files (x86)\Intel\oneAPI\setvars.bat",
            r"C:\Program Files\Intel\oneAPI\setvars.bat",
            r"C:\Program Files (x86)\Intel\oneAPI\compiler\*\env\vars.bat",
            r"C:\Program Files\Intel\oneAPI\compiler\*\env\vars.bat",
            r"C:\Program Files (x86)\IntelSWTools\compilers_and_libraries_*\windows\bin\ifortvars.bat",
        ]
    else:
        patterns = [
            "/opt/intel/oneapi/setvars.sh",
            "/opt/intel/oneapi/compiler/*/env/vars.sh",
            os.path.expanduser("~/intel/oneapi/setvars.sh"),
            os.path.expanduser("~/intel/oneapi/compiler/*/env/vars.sh"),
        ]
    for pat in patterns:
        found.extend(_safe_glob(pat))

    results = []
    for p in _dedupe_paths(found):
        if os.path.isfile(p):
            results.append({"name": os.path.basename(p), "path": p, "label": p})
    return results


def scan_msvc_scripts() -> list[dict[str, str]]:
    if not is_windows():
        return []
    found: list[str] = []
    patterns = [
        r"C:\Program Files\Microsoft Visual Studio\*\*\VC\Auxiliary\Build\vcvars64.bat",
        r"C:\Program Files (x86)\Microsoft Visual Studio\*\*\VC\Auxiliary\Build\vcvars64.bat",
    ]
    for pat in patterns:
        found.extend(_safe_glob(pat))
    return [
        {"name": os.path.basename(p), "path": p, "label": p}
        for p in _dedupe_paths(found)
        if os.path.isfile(p)
    ]


def scan_system() -> dict[str, object]:
    return {
        "platform": platform.platform(),
        "is_windows": is_windows(),
        "max_cpus": get_max_cpus(),
        "abaqus": scan_abaqus_installations(),
        "fortran": scan_fortran_compilers(),
        "fortran_env_scripts": scan_env_scripts(),
        "msvc_env_scripts": scan_msvc_scripts(),
    }


def discover_cases(root_dir: str | Path) -> list[SimulationCase]:
    root = Path(root_dir).resolve()
    if not root.exists() or not root.is_dir():
        raise FileNotFoundError(f"Directory not found: {root}")

    cases: list[SimulationCase] = []
    idx = 1
    for current_root, dirs, files in os.walk(root):
        # Skip hidden dirs and common noise dirs
        dirs[:] = sorted(
            d
            for d in dirs
            if not d.startswith(".") and d not in {"__pycache__", "node_modules"}
        )
        cur_path = Path(current_root)
        inp_files = sorted(f for f in files if Path(f).suffix.lower() == INP_EXTENSION)
        if not inp_files:
            continue
        fortran_files = sorted(
            f for f in files if Path(f).suffix.lower() in FORTRAN_EXTENSIONS
        )
        rel_dir = os.path.relpath(cur_path, root)
        for inp in inp_files:
            primary_f = fortran_files[0] if fortran_files else ""
            extras = fortran_files[1:] if len(fortran_files) > 1 else []
            cases.append(
                SimulationCase(
                    case_id=f"case-{idx}",
                    case_dir=str(cur_path),
                    rel_dir="." if rel_dir == "." else rel_dir.replace("\\", "/"),
                    inp_file=inp,
                    fortran_file=primary_f,
                    extra_fortran_files=extras,
                )
            )
            idx += 1
    return cases


def build_command_spec(
    case: SimulationCase,
    config: dict[str, object],
    cpus: int | None = None,
    extra_args: str | None = None,
    dry_run: bool = False,
) -> CommandSpec:
    """Build subprocess argv, env, cwd, and a human-readable preview string."""
    abaqus_exe = str(
        config.get("abaqus_path") or ("abaqus.bat" if is_windows() else "abaqus")
    ).strip()
    fortran_compiler = str(config.get("fortran_compiler_path") or "").strip()
    fortran_env_script = str(config.get("fortran_env_script") or "").strip()
    msvc_env_script = str(config.get("msvc_env_script") or "").strip()
    eff_cpus, cpu_warning = clamp_cpus(
        cpus if cpus is not None else config.get("default_cpus", 1)
    )
    eff_extra = str(
        extra_args
        if extra_args is not None
        else config.get("default_extra_args", "interactive ask_delete=OFF")
    ).strip()

    has_fortran = bool(case.fortran_file.strip())
    job_name = Path(case.inp_file).stem
    env = os.environ.copy()
    env["ABAQUS_EXE"] = abaqus_exe
    if has_fortran:
        env["FORTRAN_COMPILER"] = fortran_compiler
        env["FORTRAN_ENV_SCRIPT"] = fortran_env_script
        env["MSVC_ENV_SCRIPT"] = msvc_env_script
    else:
        env.pop("FORTRAN_COMPILER", None)
        env.pop("FORTRAN_ENV_SCRIPT", None)
        env.pop("MSVC_ENV_SCRIPT", None)
    env["EXTRA_ARGS"] = eff_extra
    if dry_run:
        env["DRY_RUN"] = "1"
    else:
        env.pop("DRY_RUN", None)

    if is_windows():
        if DEFAULT_BAT_PATH.exists():
            argv = [
                "cmd.exe",
                "/c",
                str(DEFAULT_BAT_PATH),
                case.case_dir,
                case.inp_file,
                case.fortran_file,
                str(eff_cpus),
            ]
            preview_parts = [
                f'"{DEFAULT_BAT_PATH}"',
                f'"{case.case_dir}"',
                f'"{case.inp_file}"',
                f'"{case.fortran_file}"',
                str(eff_cpus),
            ]
            if eff_extra:
                preview_parts.append(f"(EXTRA_ARGS={eff_extra})")
            preview = " ".join(preview_parts)
        else:
            abq_cmd = f'"{abaqus_exe}" job="{job_name}" input="{case.inp_file}"'
            if case.fortran_file:
                abq_cmd += f' user="{case.fortran_file}"'
            abq_cmd += f" cpus={eff_cpus}"
            if eff_extra:
                abq_cmd += f" {eff_extra}"
            steps = []
            if msvc_env_script:
                steps.append(f'call "{msvc_env_script}" >nul')
            if fortran_env_script:
                steps.append(f'call "{fortran_env_script}" intel64 >nul')
            steps.append(abq_cmd)
            joined = " && ".join(steps)
            argv = ["cmd.exe", "/c", joined]
            preview = joined
    else:
        abq_parts = [
            shlex.quote(abaqus_exe),
            f"job={shlex.quote(job_name)}",
            f"input={shlex.quote(case.inp_file)}",
        ]
        if case.fortran_file:
            abq_parts.append(f"user={shlex.quote(case.fortran_file)}")
        abq_parts.append(f"cpus={eff_cpus}")
        if eff_extra:
            abq_parts.append(eff_extra)
        abq_cmd = " ".join(abq_parts)

        shell_steps = []
        if has_fortran and fortran_env_script:
            shell_steps.append(
                f"source {shlex.quote(fortran_env_script)} >/dev/null 2>&1 || true"
            )
        if has_fortran and fortran_compiler:
            comp_dir = str(Path(fortran_compiler).parent)
            shell_steps.append(f"export PATH={shlex.quote(comp_dir)}:$PATH")
        if dry_run:
            shell_steps.append(f"echo {shlex.quote('[DRY-RUN] ' + abq_cmd)}")
        else:
            shell_steps.append(abq_cmd)
        full_script = " && ".join(shell_steps)
        argv = ["bash", "-lc", full_script]
        preview = full_script

    return {
        "argv": argv,
        "env": env,
        "cwd": case.case_dir,
        "preview": preview,
        "cpu_warning": cpu_warning,
    }


def run_case(
    case: SimulationCase,
    config: dict[str, object],
    on_log: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
    cpus: int | None = None,
    extra_args: str | None = None,
    dry_run: bool = False,
    process_holder: dict[str, subprocess.Popen[str] | None] | None = None,
) -> SimulationCase:
    def log(msg: str) -> None:
        if on_log:
            on_log(msg)

    spec = build_command_spec(
        case, config, cpus=cpus, extra_args=extra_args, dry_run=dry_run
    )
    case.command_preview = str(spec["preview"])
    case.status = "running"
    case.started_at = time.time()
    case.finished_at = None
    case.exit_code = None

    mode_tag = " [DRY-RUN]" if dry_run else ""
    log(f"=== Starting {case.case_id}{mode_tag}: {case.rel_dir}/{case.inp_file} ===")
    if spec.get("cpu_warning"):
        log(f"[WARN] {spec['cpu_warning']}")
    if case.extra_fortran_files:
        log(
            f"[WARN] Multiple Fortran files found in {case.rel_dir}; using {case.fortran_file} (others: {', '.join(case.extra_fortran_files)})"
        )
    log(f"[CMD] {case.command_preview}")

    if cancel_event and cancel_event.is_set():
        case.status = "cancelled"
        case.finished_at = time.time()
        log(f"[CANCELLED] {case.case_id}")
        return case

    try:
        proc = subprocess.Popen(
            spec["argv"],
            cwd=spec["cwd"],
            env=spec["env"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            errors="replace",
        )
        if process_holder is not None:
            process_holder["proc"] = proc

        assert proc.stdout is not None
        for line in proc.stdout:
            log(line.rstrip("\r\n"))
            if cancel_event and cancel_event.is_set():
                proc.terminate()
                break

        ret = proc.wait()
        if cancel_event and cancel_event.is_set():
            case.status = "cancelled"
            case.exit_code = ret
            log(f"[CANCELLED] {case.case_id} terminated (code {ret})")
        elif ret == 0:
            case.status = "completed"
            case.exit_code = 0
            log(f"[DONE] {case.case_id} completed successfully.")
        else:
            case.status = "failed"
            case.exit_code = ret
            log(f"[FAILED] {case.case_id} exited with code {ret}.")
    except Exception as exc:  # noqa: BLE001
        case.status = "failed"
        case.exit_code = -1
        log(f"[ERROR] {case.case_id}: {exc}")
    finally:
        if process_holder is not None:
            process_holder["proc"] = None
        case.finished_at = time.time()

    return case


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Cross-platform Abaqus + Fortran batch runner"
    )
    parser.add_argument(
        "folder",
        nargs="?",
        help="Root folder containing Abaqus cases (and optional subfolders)",
    )
    parser.add_argument(
        "--config", default=str(DEFAULT_CONFIG_PATH), help="Path to config.json"
    )
    parser.add_argument(
        "--scan",
        action="store_true",
        help="Scan system for Abaqus solvers and Fortran compilers",
    )
    parser.add_argument(
        "--list", action="store_true", help="List discovered cases without running them"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Print commands without executing Abaqus"
    )
    parser.add_argument("--cpus", type=int, default=None, help="Override CPU count")
    parser.add_argument("--extra", default=None, help="Override extra Abaqus arguments")
    args = parser.parse_args(argv)

    if args.scan:
        print(json.dumps(scan_system(), indent=2))
        return 0

    cfg = load_config(Path(args.config))
    target_dir = args.folder or str(cfg.get("default_work_dir") or "")
    if not target_dir:
        parser.error(
            "Please provide a folder path or set default_work_dir in config.json (or use --scan)."
        )

    cases = discover_cases(target_dir)
    if args.list:
        print(json.dumps([c.to_dict() for c in cases], indent=2))
        return 0

    if not cases:
        print(f"No .inp cases found under: {target_dir}")
        return 0

    failures = 0
    for c in cases:
        res = run_case(
            c,
            cfg,
            on_log=print,
            cpus=args.cpus,
            extra_args=args.extra,
            dry_run=args.dry_run,
        )
        if res.status == "failed":
            failures += 1

    print(f"\nSummary: {len(cases)} case(s) processed, {failures} failed.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
