"""Exercise only our own hidden Windows console, never the user's open terminal."""
import argparse
import ctypes as c
from ctypes import wintypes as w
import json
from pathlib import Path
import statistics
import subprocess
import sys
import time

class COORD(c.Structure):
    _fields_ = [('x', c.c_short), ('y', c.c_short)]
class RECT(c.Structure):
    _fields_ = [('left', c.c_short), ('top', c.c_short), ('right', c.c_short), ('bottom', c.c_short)]
class INFO(c.Structure):
    _fields_ = [('size', COORD), ('cursor', COORD), ('attributes', w.WORD), ('window', RECT), ('maximum', COORD)]
class CELL(c.Structure):
    _fields_ = [('char', c.c_uint16), ('attributes', w.WORD)]
class MOUSE(c.Structure):
    _fields_ = [('position', COORD), ('buttons', w.DWORD), ('modifiers', w.DWORD), ('flags', w.DWORD)]
class KEY(c.Structure):
    _fields_ = [('down', w.BOOL), ('repeat', w.WORD), ('code', w.WORD), ('scan', w.WORD), ('char', c.c_uint16), ('modifiers', w.DWORD)]
class EVENT(c.Union):
    _fields_ = [('mouse', MOUSE), ('key', KEY), ('padding', w.DWORD * 4)]
class RECORD(c.Structure):
    _fields_ = [('type', w.WORD), ('event', EVENT)]

k = c.WinDLL('kernel32', use_last_error=True)
k.GetStdHandle.argtypes = [w.DWORD]
k.GetStdHandle.restype = w.HANDLE
k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
k.CreateFileW.restype = w.HANDLE
k.GetConsoleScreenBufferInfo.argtypes = [w.HANDLE, c.POINTER(INFO)]
k.ReadConsoleOutputW.argtypes = [w.HANDLE, c.POINTER(CELL), COORD, COORD, c.POINTER(RECT)]
k.WriteConsoleInputW.argtypes = [w.HANDLE, c.POINTER(RECORD), w.DWORD, c.POINTER(w.DWORD)]
k.GetNumberOfConsoleInputEvents.argtypes = [w.HANDLE, c.POINTER(w.DWORD)]
k.GetProcessTimes.argtypes = [w.HANDLE, c.POINTER(w.FILETIME), c.POINTER(w.FILETIME), c.POINTER(w.FILETIME), c.POINTER(w.FILETIME)]
k.SetConsoleScreenBufferSize.argtypes = [w.HANDLE, COORD]
k.SetConsoleWindowInfo.argtypes = [w.HANDLE, w.BOOL, c.POINTER(RECT)]
k.CloseHandle.argtypes = [w.HANDLE]

def read_screen():
    handle = k.CreateFileW('CONOUT$', 0x80000000 | 0x40000000, 3, None, 3, 0, None)
    try:
        info = INFO()
        assert k.GetConsoleScreenBufferInfo(handle, c.byref(info)), c.get_last_error()
        width, height = info.window.right - info.window.left + 1, info.window.bottom - info.window.top + 1
        cells = (CELL * (width * height))()
        region = info.window
        assert k.ReadConsoleOutputW(handle, cells, COORD(width, height), COORD(0, 0), c.byref(region)), c.get_last_error()
        rows = []
        selected = []
        for y in range(height):
            row = ''.join(chr(cells[y * width + x].char) for x in range(width))
            rows.append(row)
            # A leading marker plus cyan background is an actual active row.
            for x in range(width):
                if cells[y * width + x].char == ord('›') and cells[y * width + x].attributes & 0xf0 == 0x30:
                    selected.append([x, y])
        return rows, selected
    finally:
        k.CloseHandle(handle)

def send(records):
    batch = (RECORD * len(records))(*records)
    written = w.DWORD()
    assert k.WriteConsoleInputW(k.GetStdHandle(-10), batch, len(batch), c.byref(written)), c.get_last_error()
    assert written.value == len(batch)

def move(x, y):
    r = RECORD(); r.type = 2; r.event.mouse = MOUSE(COORD(x, y), 0, 0, 1); return r
def wheel(x, y, delta):
    r = RECORD(); r.type = 2; r.event.mouse = MOUSE(COORD(x, y), (delta & 0xffff) << 16, 0, 4); return r
def click(x, y):
    r = RECORD(); r.type = 2; r.event.mouse = MOUSE(COORD(x, y), 1, 0, 0)
    release = RECORD(); release.type = 2; release.event.mouse = MOUSE(COORD(x, y), 0, 0, 0)
    return [r, release]
def press(code, char=0):
    records = []
    for down in [1, 0]:
        r = RECORD(); r.type = 1; r.event.key = KEY(down, 1, code, 0, char, 0); records.append(r)
    return records

def cpu_ms(app):
    times = [w.FILETIME() for _ in range(4)]
    assert k.GetProcessTimes(int(app._handle), *(c.byref(t) for t in times)), c.get_last_error()
    return sum((t.dwHighDateTime << 32) + t.dwLowDateTime for t in times[2:]) / 10000

def await_drain(timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        count = w.DWORD()
        assert k.GetNumberOfConsoleInputEvents(k.GetStdHandle(-10), c.byref(count)), c.get_last_error()
        if count.value == 0: return
        time.sleep(.001)
    raise RuntimeError('input queue did not drain')

def test_export(args, report):
    # Counts now load asynchronously; observe readiness rather than assuming
    # the first rendered frame has already finished filesystem validation.
    started = time.monotonic()
    deadline = started + 8
    preview_hover = False
    hover_target = None
    hover_attempts = 0
    while True:
        rows, active = read_screen()
        pending = args.expected_counts not in rows[2]
        if not pending or time.monotonic() >= deadline: break
        if args.verify_preview_hover:
            # Observe the response to the previous event, while preview is
            # still pending. Empty startup rows and repeated coordinates are
            # not a responsiveness test: the app deliberately ignores them.
            if hover_target is not None and active == [[hover_target[0],hover_target[1]]]:
                preview_hover = True
            header=next((row for row in rows if ' SOURCE' in row),None)
            if header is not None:
                source_x=header.index('SOURCE')
                candidates=[y for y in (7,8) if 'folder' in rows[y][source_x:source_x+40]]
                if candidates:
                    y=candidates[hover_attempts%len(candidates)]
                    # The row marker is just inside the pane's left border.
                    hover_target=(source_x-1,y)
                    send([move(source_x+2,y)])
                    hover_attempts+=1
        time.sleep(.002)
    report['counts_ready_ms'] = round((time.monotonic()-started)*1000,3)
    report['overview_screen'] = rows
    report['checks']['overview_visible'] = any('EXPORT OVERVIEW' in row for row in rows)
    report['checks']['class_counts_correct'] = args.expected_counts in rows[2]
    if args.verify_preview_hover:
        report['checks']['preview_hover_events_on_populated_rows'] = hover_attempts
        report['checks']['hover_responsive_while_reading'] = preview_hover
        assert preview_hover, 'input preview blocked hover'
    assert report['checks']['class_counts_correct'], 'incorrect class counts on actual console'
    report['overview_screen'] = rows
    send(press(0x43, ord('c')))
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        rows, active = read_screen()
        if any('Confirm Potassium' in row for row in rows): break
        time.sleep(.002)
    else: raise RuntimeError('confirmation did not appear')
    # Locate the drawn button; a real Terminal window may clamp requested size.
    buttons=[(row.find('[ CONFIRM ]')+2,y) for y,row in enumerate(rows) if '[ CONFIRM ]' in row]
    assert len(buttons)==1, 'confirm button was not visible'
    send(click(*buttons[0]))
    bars = set(); saw_loading = False; hover_responsive = False
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        rows, active = read_screen()
        loading = any(any(stage in row for stage in ['Preparing export', 'Validating manifest', 'Building the Rojo', 'Reading and validating', 'Writing script and remote', 'Mapping script links']) for row in rows)
        if loading:
            saw_loading = True
            bars.update(row for row in rows if '━' in row)
            send([move(24, 8)])
            if len(active) == 1 and active[0][1] == 8: hover_responsive = True
        if any('Export failed:' in row for row in rows): break
        if args.export_mode == 'success' and (Path(args.fixture)/'destination/default.project.json').exists() and not loading: break
        time.sleep(.002)
    else: raise RuntimeError('export did not finish')
    report['checks'].update({'loading_visible': saw_loading, 'distinct_loading_frames': len(bars), 'hover_responsive_while_exporting': hover_responsive,
                            'expected_export_result': args.export_mode, 'failure_visible': any('Export failed:' in row for row in rows),
                            'project_created': (Path(args.fixture)/'destination/default.project.json').exists()})
    report['final_screen'] = rows
    assert saw_loading, 'no loading frame'
    if args.export_mode == 'failure':
        assert len(bars) >= 2, 'loading did not animate'
        assert hover_responsive, 'export blocked hover'
        assert report['checks']['failure_visible'], 'converter failure was not shown'
    else: assert report['checks']['project_created'], 'project missing'

def worker(args):
    out = k.GetStdHandle(-11)
    # Resize our dedicated console before starting the app.
    small = RECT(0, 0, 79, 24)
    k.SetConsoleWindowInfo(out, True, c.byref(small))
    assert k.SetConsoleScreenBufferSize(out, COORD(160, 40)), c.get_last_error()
    large = RECT(0, 0, 159, 39)
    assert k.SetConsoleWindowInfo(out, True, c.byref(large)), c.get_last_error()
    app_args = ['--input', args.input_file] if args.input_file else ['--workspace', args.fixture]
    app = subprocess.Popen([args.exe, *app_args])
    report = {'exe': args.exe, 'console': 'hidden classic Windows console 160x40', 'checks': {}, 'latency_ms': []}
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            rows, active = read_screen()
            if any('SOURCE' in r for r in rows): break
            if app.poll() is not None: raise RuntimeError(f'app exited {app.returncode}')
            time.sleep(.01)
        else: raise RuntimeError('initial frame did not appear')
        report['checks']['initial_active_rows'] = len(active)
        if args.export_mode:
            test_export(args, report)
            send(press(0x51, ord('q'))); app.wait(timeout=10)
            report['checks']['exit_code'] = app.returncode
            return
        # Alternate two rows and wait for a complete visual update.
        for i in range(24):
            y = 7 + i % 2
            started = time.perf_counter()
            send([move(24, y)])
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                rows, active = read_screen()
                if len(active) == 1 and active[0][1] == y and active[0][0] < 70: break
                time.sleep(.001)
            else:
                report['checks']['hover_timeout'] = True
            report['latency_ms'].append(round((time.perf_counter()-started)*1000, 3))
        # Hundreds of redundant pointer events must not trigger filesystem work/redraws.
        await_drain(); cpu_before = cpu_ms(app); started = time.perf_counter()
        send([move(24, 8)] * 480); await_drain()
        report['redundant_move_burst_ms'] = round((time.perf_counter()-started)*1000, 3)
        time.sleep(.05)
        report['redundant_move_cpu_ms'] = round(cpu_ms(app)-cpu_before, 3)
        # Fast scroll interleaved with redundant moves at unchanged coordinates.
        records = []
        for i in range(120):
            records += [wheel(24, 8, -120), move(24, 8)]
        started = time.perf_counter(); send(records)
        maximum_active = 0
        while time.perf_counter() - started < 1.5:
            rows, active = read_screen(); maximum_active = max(maximum_active, len(active))
            time.sleep(.002)
        report['checks']['maximum_active_rows_during_scroll'] = maximum_active
        report['checks']['final_active_rows'] = len(active)
        report['final_screen'] = rows
        report['checks']['viewport_reached_end'] = any('folder0278/' in row for row in rows)
        # A deliberate pointer movement selects exactly one row again.
        send([move(24, 9)]); time.sleep(.1)
        rows, active = read_screen()
        report['checks']['active_rows_after_hover'] = len(active)
        report['checks']['hover_row_after_scroll'] = active[0][1] if len(active) == 1 else None
        send(press(0x51, ord('q')))
        app.wait(timeout=10)
        report['checks']['exit_code'] = app.returncode
        if args.verify:
            assert report['checks']['viewport_reached_end'], 'wheel plus redundant motion pulled viewport back'
            assert maximum_active <= 1, 'duplicate active rows'
            assert report['checks']['active_rows_after_hover'] == 1 and report['checks']['hover_row_after_scroll'] == 9
    except Exception as error:
        report['error'] = str(error)
        try:
            report['error_screen'], report['error_active_rows'] = read_screen()
        except Exception as screen_error:
            report['screen_error'] = str(screen_error)
        raise
    finally:
        if app.poll() is None:
            app.kill(); app.wait()
        report['p50_ms'] = round(statistics.median(report['latency_ms']), 3) if report['latency_ms'] else None
        report['p95_ms'] = sorted(report['latency_ms'])[int(len(report['latency_ms']) * .95)] if report['latency_ms'] else None
        Path(args.report).write_text(json.dumps(report, indent=2, ensure_ascii=True), encoding='utf-8')

def main():
    p = argparse.ArgumentParser(); p.add_argument('--exe', required=True); p.add_argument('--fixture', required=True); p.add_argument('--report', required=True); p.add_argument('--worker', action='store_true'); p.add_argument('--export-mode', choices=['success','failure']); p.add_argument('--verify', action='store_true')
    p.add_argument('--input-file')
    p.add_argument('--expected-counts', default='Remote 3 · Script 1 · Local 1 · Module 1 · All scripts 3')
    p.add_argument('--verify-preview-hover', action='store_true')
    args = p.parse_args()
    if args.worker: return worker(args)
    startup = subprocess.STARTUPINFO(); startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW; startup.wShowWindow = 0
    subprocess.run([sys.executable, __file__, *sys.argv[1:], '--worker'], creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup, check=True, timeout=80)
    data = json.loads(Path(args.report).read_text(encoding='utf-8'))
    print(json.dumps({key: data[key] for key in ['checks', 'p50_ms', 'p95_ms', 'redundant_move_burst_ms', 'redundant_move_cpu_ms'] if key in data}))

if __name__ == '__main__': main()
