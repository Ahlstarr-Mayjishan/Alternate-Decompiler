"""Long native-console input soak with resize and focus events, isolated from user tabs."""
import argparse
import ctypes
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
import native_tui_probe as native
from ctypes import wintypes


class FontInfo(ctypes.Structure):
    _fields_ = [('index', wintypes.DWORD), ('size', native.COORD)]


class PixelRect(ctypes.Structure):
    _fields_ = [('left', wintypes.LONG), ('top', wintypes.LONG), ('right', wintypes.LONG), ('bottom', wintypes.LONG)]


def resize(width, height):
    # CONOUT$ follows the active alternate buffer. GetStdHandle still refers to
    # the worker's original buffer after the TUI switches screen buffers.
    out = native.k.CreateFileW('CONOUT$', 0x80000000 | 0x40000000, 3, None, 3, 0, None)
    try:
        info = native.INFO(); assert native.k.GetConsoleScreenBufferInfo(out, ctypes.byref(info))
        current_width = info.window.right - info.window.left + 1; current_height = info.window.bottom - info.window.top + 1
        if current_width == width and current_height == height: return
        small = native.RECT(0, 0, 79, 24)
        native.k.SetConsoleWindowInfo(out, True, ctypes.byref(small))
        resized = native.k.SetConsoleScreenBufferSize(out, native.COORD(width, height))
        window = native.RECT(0, 0, width - 1, height - 1)
        if resized: native.k.SetConsoleWindowInfo(out, True, ctypes.byref(window))
        native.k.GetConsoleScreenBufferInfo(out, ctypes.byref(info))
        if info.window.right - info.window.left + 1 != width or info.window.bottom - info.window.top + 1 != height:
            # Alternate buffers are tied to their host viewport and reject buffer
            # resizing. Resize only this worker's owned, hidden console window.
            user = ctypes.WinDLL('user32', use_last_error=True)
            native.k.GetConsoleWindow.restype = wintypes.HWND
            native.k.GetCurrentConsoleFont.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(FontInfo)]
            user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(PixelRect)]
            user.MoveWindow.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.BOOL]
            font = FontInfo(); assert native.k.GetCurrentConsoleFont(out, False, ctypes.byref(font))
            hwnd = native.k.GetConsoleWindow(); rect = PixelRect(); assert user.GetWindowRect(hwnd, ctypes.byref(rect))
            pixels_width = rect.right - rect.left + (width - current_width) * font.size.x
            pixels_height = rect.bottom - rect.top + (height - current_height) * font.size.y
            assert user.MoveWindow(hwnd, rect.left, rect.top, pixels_width, pixels_height, True), ctypes.get_last_error()
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                native.k.GetConsoleScreenBufferInfo(out, ctypes.byref(info))
                actual_width = info.window.right - info.window.left + 1; actual_height = info.window.bottom - info.window.top + 1
                if (actual_width, actual_height) != (current_width, current_height) and actual_width >= 110 and actual_height >= 30: break
                time.sleep(.005)
            else: raise AssertionError(('host viewport did not resize', width, height, info.window.right + 1, info.window.bottom + 1))
        return [info.window.right - info.window.left + 1, info.window.bottom - info.window.top + 1]
    finally: native.k.CloseHandle(out)


def focus(value):
    record = native.RECORD(); record.type = 0x10; record.event.padding[0] = int(value)
    return record


def send(records):
    # Win32 mouse positions are absolute screen-buffer cells. The viewport may
    # acquire a nonzero origin after the host shrinks/expands; our test requests
    # use visible-row coordinates, as a physical pointer would.
    out = native.k.CreateFileW('CONOUT$', 0x80000000 | 0x40000000, 3, None, 3, 0, None)
    try:
        info = native.INFO(); assert native.k.GetConsoleScreenBufferInfo(out, ctypes.byref(info))
        for record in records:
            if record.type == 2:
                record.event.mouse.position.x += info.window.left
                record.event.mouse.position.y += info.window.top
    finally: native.k.CloseHandle(out)
    native.send(records)


def worker(args):
    resize(160, 40)
    app = subprocess.Popen([args.exe, "--workspace", args.fixture])
    report = {"environment": "hidden classic Windows console, injected input/focus events", "events": 0, "resize_cycles": 0,
              "checks": {}, "maximum_active_rows": 0, "duration_seconds": 0, "observed_resize_grids": []}
    started = time.monotonic()
    try:
        deadline = started + 10
        while time.monotonic() < deadline:
            rows, active = native.read_screen()
            if any("SOURCE" in row for row in rows): break
            assert app.poll() is None, "App exited before first frame"
            time.sleep(.005)
        else: raise TimeoutError("Initial frame did not appear")
        batch = 0
        soak_started = time.monotonic()
        while batch < args.batches or time.monotonic() - soak_started < args.minimum_seconds:
            if batch % 10 == 0:
                grid = resize(132 if batch % 20 else 160, 34 if batch % 20 else 40)
                if grid: report['observed_resize_grids'].append(grid)
                report["resize_cycles"] += 1
                send([focus(False), focus(True)])
            records = []
            for i in range(120):
                x = 24 if (batch + i // 30) % 2 == 0 else 78
                y = 7 + i % 3
                records.extend([native.wheel(x, y, -120 if i % 16 < 8 else 120), native.move(x, y)])
            send(records); report["events"] += len(records)
            deadline = time.monotonic() + .02
            while time.monotonic() < deadline:
                rows, active = native.read_screen()
                report["maximum_active_rows"] = max(report["maximum_active_rows"], len(active))
                assert len(active) <= 1, "Duplicate active rows during soak"
                assert app.poll() is None, "App exited during soak"
                time.sleep(.001)
            batch += 1
        native.await_drain(timeout=15)
        resize(160, 40)
        assert len(report['observed_resize_grids']) >= 2, 'Soak did not observe two real viewport size changes'
        for x, y in ((24, 8), (80, 9), (24, 10)):
            send([native.move(x, y)])
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                rows, active = native.read_screen()
                if len(active) == 1 and active[0][1] == y: break
                time.sleep(.002)
            else:
                report['failed_hover_screen'] = rows
                raise AssertionError(f"Hover failed after soak at ({x},{y}): {active}")
        report["checks"].update(one_active_row=True, hover_both_columns_after_burst=True,
                                 resize_and_focus_events=True, no_unexpected_exit=True)
        native.send(native.press(0x51, ord("q"))); app.wait(timeout=10)
        assert app.returncode == 0, app.returncode
        report["checks"]["clean_exit"] = True; report["passed"] = True
    except Exception as error:
        report["passed"] = False; report["error"] = str(error)
        raise
    finally:
        if app.poll() is None: app.kill(); app.wait()
        report["duration_seconds"] = round(time.monotonic() - started, 3)
        Path(args.report).write_text(json.dumps(report, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--batches", type=int, default=125)
    parser.add_argument("--minimum-seconds", type=float, default=0)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--fixture")
    args = parser.parse_args()
    if args.batches < 21: parser.error('--batches must be at least 21 to cover shrink and expand')
    if args.minimum_seconds < 0: parser.error('--minimum-seconds must be nonnegative')
    if args.worker: return worker(args)
    report = Path(args.report).resolve(); report.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ahl-soak-") as folder:
        root = Path(folder); source = root / "source"; destination = root / "destination"
        source.mkdir(); destination.mkdir()
        for i in range(800): (source / f"folder{i:04d}").mkdir()
        # Destination selection accepts folders; populate actual selectable rows.
        for i in range(4000): (destination / f"folder{i:04d}").mkdir()
        (root / "potassium-rojo-tui.json").write_text(json.dumps({"outputDir": str(destination), "sourceBrowserDir": str(source)}), encoding="utf-8")
        startup = subprocess.STARTUPINFO(); startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW; startup.wShowWindow = 0
        subprocess.run([sys.executable, str(Path(__file__).resolve()), "--worker", "--exe", str(Path(args.exe).resolve()),
                        "--fixture", str(root), "--report", str(report), "--batches", str(args.batches),
                        "--minimum-seconds", str(args.minimum_seconds)],
                       creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup, check=True, timeout=max(150, args.minimum_seconds + 60))
    result = json.loads(report.read_text(encoding="utf-8")); assert result["passed"]
    print(f"PASS: {result['events']} wheel/move events, {result['resize_cycles']} resizes, focus changes, hover and clean exit")


if __name__ == "__main__": main()
