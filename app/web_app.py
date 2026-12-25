#!/usr/bin/env python3
"""Zero-dependency cross-platform web UI backend for Abaqus + Fortran runner."""

from __future__ import annotations

import argparse
import contextlib
import json
import mimetypes
import os
import platform
import queue
import subprocess
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import abaqus_runner as runner

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
MAX_FILE_BYTES = 512 * 1024  # 512 KB preview limit
MAX_TREE_ENTRIES = 2000

ASCII_EXTENSIONS = {
    ".inp",
    ".f",
    ".for",
    ".f90",
    ".f95",
    ".f03",
    ".f08",
    ".inc",
    ".dat",
    ".msg",
    ".sta",
    ".log",
    ".com",
    ".prt",
    ".env",
    ".simlog",
    ".txt",
    ".md",
    ".csv",
    ".json",
    ".yaml",
    ".yml",
    ".xml",
    ".ini",
    ".cfg",
    ".py",
    ".bat",
    ".cmd",
    ".sh",
    ".ps1",
    ".out",
    ".err",
    ".c",
    ".cpp",
    ".h",
}

BINARY_EXTENSIONS = {
    ".odb",
    ".cae",
    ".res",
    ".stt",
    ".mdl",
    ".pac",
    ".abq",
    ".sel",
    ".fil",
    ".exe",
    ".dll",
    ".obj",
    ".lib",
    ".o",
    ".so",
    ".dylib",
    ".zip",
    ".7z",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".pdf",
    ".xlsx",
    ".docx",
}


class RunManager:
    """Thread-safe manager for simulation execution, progress, and SSE logs."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.running: bool = False
        self.dry_run: bool = False
        self.root_dir: str = ""
        self.cases: list[dict[str, object]] = []
        self.logs: list[str] = []
        self.current_case_id: str | None = None
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self.cancel_event = threading.Event()
        self.process_holder: dict[str, subprocess.Popen[str] | None] = {"proc": None}
        self.subscribers: list[queue.Queue[dict[str, object]]] = []

    def _broadcast(self, event_type: str, data: object) -> None:
        payload = {"type": event_type, "data": data}
        with self.lock:
            dead: list[queue.Queue] = []
            for q in self.subscribers:
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                if q in self.subscribers:
                    self.subscribers.remove(q)

    def append_log(self, line: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        formatted = f"[{stamp}] {line}"
        with self.lock:
            self.logs.append(formatted)
            if len(self.logs) > 5000:
                self.logs = self.logs[-4000:]
        self._broadcast("log", formatted)

    def get_status(self) -> dict[str, object]:
        with self.lock:
            total = len(self.cases)
            completed = sum(1 for c in self.cases if c["status"] == "completed")
            failed = sum(1 for c in self.cases if c["status"] == "failed")
            cancelled = sum(1 for c in self.cases if c["status"] == "cancelled")
            done = completed + failed + cancelled
            return {
                "running": self.running,
                "dry_run": self.dry_run,
                "root_dir": self.root_dir,
                "current_case_id": self.current_case_id,
                "total": total,
                "completed": completed,
                "failed": failed,
                "cancelled": cancelled,
                "progress": (done / total * 100.0) if total else 0.0,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "cases": list(self.cases),
                "logs": self.logs[-400:],
            }

    def start_run(
        self,
        root_dir: str,
        selected_ids: list[str] | None = None,
        cpus: int | None = None,
        extra_args: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, object]:
        with self.lock:
            if self.running:
                raise RuntimeError("A simulation run is already in progress.")

        discovered = runner.discover_cases(root_dir)
        if selected_ids:
            selected_set = set(selected_ids)
            target_cases = [c for c in discovered if c.case_id in selected_set]
        else:
            target_cases = discovered

        if not target_cases:
            raise ValueError("No matching cases found to run.")

        cfg = runner.load_config()
        with self.lock:
            self.running = True
            self.dry_run = dry_run
            self.root_dir = str(Path(root_dir).resolve())
            self.cases = [c.to_dict() for c in target_cases]
            self.logs = []
            self.current_case_id = None
            self.started_at = time.time()
            self.finished_at = None
            self.cancel_event = threading.Event()
            self.process_holder = {"proc": None}

        self._broadcast("status", self.get_status())
        mode = "DRY-RUN" if dry_run else "SIMULATION"
        self.append_log(
            f"Starting {mode} batch for {len(target_cases)} case(s) in {self.root_dir}"
        )

        def worker() -> None:
            try:
                for idx, case_obj in enumerate(target_cases):
                    with self.lock:
                        self.current_case_id = case_obj.case_id
                        self.cases[idx]["status"] = "running"
                    self._broadcast("status", self.get_status())

                    updated = runner.run_case(
                        case_obj,
                        cfg,
                        on_log=self.append_log,
                        cancel_event=self.cancel_event,
                        cpus=cpus,
                        extra_args=extra_args,
                        dry_run=dry_run,
                        process_holder=self.process_holder,
                    )
                    with self.lock:
                        self.cases[idx] = updated.to_dict()
                    self._broadcast("status", self.get_status())

                    if self.cancel_event.is_set():
                        for rem in range(idx + 1, len(target_cases)):
                            with self.lock:
                                if self.cases[rem]["status"] == "pending":
                                    self.cases[rem]["status"] = "cancelled"
                        break
            finally:
                with self.lock:
                    self.running = False
                    self.current_case_id = None
                    self.finished_at = time.time()
                self.append_log("Batch finished.")
                self._broadcast("status", self.get_status())

        threading.Thread(target=worker, daemon=True).start()
        return self.get_status()

    def stop_run(self) -> dict[str, object]:
        with self.lock:
            self.cancel_event.set()
            proc = self.process_holder.get("proc")
        if proc is not None:
            with contextlib.suppress(OSError):
                proc.terminate()
        self.append_log("[WARN] Stop requested by user.")
        return self.get_status()

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=1000)
        with self.lock:
            self.subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self.lock:
            if q in self.subscribers:
                self.subscribers.remove(q)


RUN_MANAGER = RunManager()


def is_likely_ascii(path: Path) -> bool:
    ext = path.suffix.lower()
    if ext in BINARY_EXTENSIONS:
        return False
    if ext in ASCII_EXTENSIONS:
        return True
    try:
        with path.open("rb") as fh:
            chunk = fh.read(2048)
        if b"\x00" in chunk:
            return False
        chunk.decode("utf-8", errors="strict")
        return True
    except (OSError, UnicodeDecodeError):
        return False


def build_tree(root_dir: str, max_depth: int = 5) -> dict[str, object]:
    root = Path(root_dir).resolve()
    if not root.exists() or not root.is_dir():
        raise FileNotFoundError(f"Directory not found: {root}")

    counter = {"entries": 0, "truncated": False}

    def walk_node(path: Path, depth: int) -> dict[str, object]:
        node: dict[str, object] = {
            "name": path.name or str(path),
            "path": str(path),
            "rel_path": "."
            if path == root
            else os.path.relpath(path, root).replace("\\", "/"),
            "is_dir": path.is_dir(),
        }
        if not path.is_dir():
            try:
                stat = path.stat()
                node["size"] = stat.st_size
                node["ascii"] = is_likely_ascii(path)
            except OSError:
                node["size"] = 0
                node["ascii"] = False
            return node

        children: list[dict[str, object]] = []
        if depth >= max_depth:
            node["children"] = children
            node["depth_limited"] = True
            return node

        try:
            items = sorted(
                path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())
            )
        except PermissionError:
            node["children"] = []
            node["error"] = "Permission denied"
            return node

        for item in items:
            if item.name.startswith(".") and item.name != ".gitignore":
                continue
            if item.name in {"__pycache__", "node_modules"}:
                continue
            if counter["entries"] >= MAX_TREE_ENTRIES:
                counter["truncated"] = True
                break
            counter["entries"] += 1
            children.append(walk_node(item, depth + 1))

        node["children"] = children
        return node

    tree = walk_node(root, 0)
    return {
        "root": str(root),
        "truncated": counter["truncated"],
        "tree": tree,
    }


def pick_directory_dialog(
    initial_dir: str = "", title: str = "Select Simulation Folder"
) -> str:
    """Open a native OS folder picker dialog and return the chosen path (or '' if cancelled)."""
    init = (
        str(Path(initial_dir).resolve())
        if initial_dir and Path(initial_dir).exists()
        else ""
    )

    # 1. Cross-platform tkinter dialog (standard library on Windows/macOS and most Linux setups)
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        with contextlib.suppress(tk.TclError):
            root.attributes("-topmost", True)
        selected = filedialog.askdirectory(
            title=title, initialdir=init or None, mustexist=True
        )
        root.destroy()
        return os.path.normpath(selected) if selected else ""
    except (ImportError, OSError, RuntimeError):
        pass

    sys_name = platform.system().lower()
    # 2. Windows fallback via PowerShell FolderBrowserDialog
    if sys_name.startswith("win"):
        escaped_title = title.replace("'", "''")
        escaped_init = init.replace("'", "''")
        ps_script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$dlg = New-Object System.Windows.Forms.FolderBrowserDialog; "
            f"$dlg.Description = '{escaped_title}'; "
            + (f"$dlg.SelectedPath = '{escaped_init}'; " if escaped_init else "")
            + "if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) "
            "{ [Console]::Out.Write($dlg.SelectedPath) }"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
            check=False,
            capture_output=True,
            text=True,
            timeout=300,
        )
        return (
            os.path.normpath(proc.stdout.strip())
            if proc.returncode == 0 and proc.stdout.strip()
            else ""
        )

    # 3. macOS fallback via osascript
    if sys_name == "darwin":
        script = f'POSIX path of (choose folder with prompt "{title}")'
        proc = subprocess.run(
            ["osascript", "-e", script],
            check=False,
            capture_output=True,
            text=True,
            timeout=300,
        )
        return proc.stdout.strip() if proc.returncode == 0 else ""

    # 4. Linux fallback via zenity
    proc = subprocess.run(
        ["zenity", "--file-selection", "--directory", f"--title={title}"],
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def read_ascii_file(file_path: str, root_dir: str | None = None) -> dict[str, object]:
    target = Path(file_path).resolve()
    if root_dir:
        root = Path(root_dir).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise PermissionError(
                "Access denied: file is outside the selected root folder."
            ) from exc

    if not target.exists() or not target.is_file():
        raise FileNotFoundError(f"File not found: {target}")

    size = target.stat().st_size
    if target.suffix.lower() in BINARY_EXTENSIONS:
        raise ValueError(f"Binary file ({target.suffix}) cannot be previewed as ASCII.")

    truncated = size > MAX_FILE_BYTES
    with target.open("rb") as fh:
        raw = fh.read(MAX_FILE_BYTES)

    if b"\x00" in raw[:4096]:
        raise ValueError("File appears to be binary and cannot be previewed as ASCII.")

    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError:
        content = raw.decode("latin-1", errors="replace")

    return {
        "path": str(target),
        "name": target.name,
        "size": size,
        "truncated": truncated,
        "max_bytes": MAX_FILE_BYTES,
        "content": content,
    }


class AbaqusWebHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        # Keep console output quiet and readable
        pass

    def _send_json(self, payload: object, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, object]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise TypeError("Expected JSON object.")
        return data

    def _serve_static(self, rel_path: str) -> None:
        if rel_path in ("", "/"):
            file_path = STATIC_DIR / "index.html"
        else:
            file_path = (STATIC_DIR / rel_path.lstrip("/")).resolve()
            try:
                file_path.relative_to(STATIC_DIR.resolve())
            except ValueError:
                self._send_json({"error": "Forbidden"}, status=HTTPStatus.FORBIDDEN)
                return

        if not file_path.exists() or not file_path.is_file():
            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
            return

        content = file_path.read_bytes()
        ctype, _ = mimetypes.guess_type(str(file_path))
        self.send_response(HTTPStatus.OK)
        self.send_header(
            "Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8"
        )
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _handle_sse(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        q = RUN_MANAGER.subscribe()
        try:
            # Send initial status snapshot immediately
            init_payload = json.dumps(
                {"type": "status", "data": RUN_MANAGER.get_status()}
            )
            self.wfile.write(f"data: {init_payload}\n\n".encode())
            self.wfile.flush()

            while True:
                try:
                    msg = q.get(timeout=15)
                    line = f"data: {json.dumps(msg)}\n\n".encode()
                    self.wfile.write(line)
                    self.wfile.flush()
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            RUN_MANAGER.unsubscribe(q)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)

        try:
            if parsed.path == "/api/config":
                cfg = runner.load_config()
                cfg["max_cpus"] = runner.get_max_cpus()
                self._send_json(cfg)
                return

            if parsed.path == "/api/status":
                self._send_json(RUN_MANAGER.get_status())
                return

            if parsed.path == "/api/logs/stream":
                self._handle_sse()
                return

            if parsed.path == "/api/cases":
                folder = (qs.get("dir") or [""])[0]
                if not folder:
                    self._send_json(
                        {"error": "Missing 'dir' query parameter."},
                        HTTPStatus.BAD_REQUEST,
                    )
                    return
                cases = [c.to_dict() for c in runner.discover_cases(folder)]
                self._send_json({"dir": str(Path(folder).resolve()), "cases": cases})
                return

            if parsed.path == "/api/tree":
                folder = (qs.get("dir") or [""])[0]
                depth_raw = (qs.get("depth") or ["5"])[0]
                if not folder:
                    self._send_json(
                        {"error": "Missing 'dir' query parameter."},
                        HTTPStatus.BAD_REQUEST,
                    )
                    return
                try:
                    depth = max(1, min(10, int(depth_raw)))
                except ValueError:
                    depth = 5
                self._send_json(build_tree(folder, max_depth=depth))
                return

            if parsed.path == "/api/file":
                fpath = (qs.get("path") or [""])[0]
                root = (qs.get("root") or [""])[0] or None
                if not fpath:
                    self._send_json(
                        {"error": "Missing 'path' query parameter."},
                        HTTPStatus.BAD_REQUEST,
                    )
                    return
                self._send_json(read_ascii_file(fpath, root_dir=root))
                return

            self._serve_static(parsed.path)
        except FileNotFoundError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
        except PermissionError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.FORBIDDEN)
        except (ValueError, TypeError) as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:  # noqa: BLE001
            self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/api/config":
                body = self._read_json_body()
                warning = ""
                if "default_cpus" in body:
                    clamped, warning = runner.clamp_cpus(body.get("default_cpus"))
                    body["default_cpus"] = clamped
                saved = runner.save_config(body)
                saved["max_cpus"] = runner.get_max_cpus()
                if warning:
                    saved["warning"] = warning
                self._send_json(saved)
                return

            if parsed.path == "/api/scan":
                self._send_json(runner.scan_system())
                return

            if parsed.path == "/api/browse":
                body = self._read_json_body()
                initial_dir = str(body.get("initial_dir") or "").strip()
                title = str(body.get("title") or "Select Simulation Folder").strip()
                selected = pick_directory_dialog(initial_dir=initial_dir, title=title)
                self._send_json({"path": selected, "cancelled": not bool(selected)})
                return

            if parsed.path == "/api/run":
                body = self._read_json_body()
                root_dir = str(body.get("dir") or "").strip()
                if not root_dir:
                    self._send_json(
                        {"error": "Missing 'dir' field."}, HTTPStatus.BAD_REQUEST
                    )
                    return
                selected_ids = body.get("case_ids")
                if selected_ids is not None and not isinstance(selected_ids, list):
                    self._send_json(
                        {"error": "'case_ids' must be a list."}, HTTPStatus.BAD_REQUEST
                    )
                    return
                cpus = body.get("cpus")
                cpu_warning = ""
                if cpus not in (None, ""):
                    cpus_val, cpu_warning = runner.clamp_cpus(cpus)
                else:
                    cpus_val = None
                extra_args = body.get("extra_args")
                extra_val = str(extra_args) if extra_args is not None else None
                dry_run = bool(body.get("dry_run", False))
                status = RUN_MANAGER.start_run(
                    root_dir=root_dir,
                    selected_ids=selected_ids,
                    cpus=cpus_val,
                    extra_args=extra_val,
                    dry_run=dry_run,
                )
                if cpu_warning:
                    RUN_MANAGER.append_log(f"[WARN] {cpu_warning}")
                    status["warning"] = cpu_warning
                    status["effective_cpus"] = cpus_val
                self._send_json(status)
                return

            if parsed.path == "/api/stop":
                self._send_json(RUN_MANAGER.stop_run())
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except RuntimeError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.CONFLICT)
        except FileNotFoundError as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
        except (ValueError, TypeError) as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:  # noqa: BLE001
            self._send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Start the Abaqus + Fortran Runner Web UI"
    )
    parser.add_argument(
        "--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1)"
    )
    parser.add_argument(
        "--port", type=int, default=8765, help="Port to bind (default: 8765)"
    )
    parser.add_argument(
        "--no-browser", action="store_true", help="Do not open browser automatically"
    )
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    server = ThreadingHTTPServer((args.host, args.port), AbaqusWebHandler)
    print(f"Abaqus + Fortran Runner Web UI listening on {url}")
    print("Press Ctrl+C to stop.")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
