"""Full automatic reference pipeline in our own hidden Windows console only."""
import argparse
import ctypes as c
from ctypes import wintypes as w
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import native_tui_probe as native


class Process(c.Structure):
    _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD),
                ("heap", c.c_size_t), ("module", w.DWORD), ("threads", w.DWORD),
                ("parent", w.DWORD), ("priority", w.LONG), ("flags", w.DWORD),
                ("exe", w.WCHAR * 260)]


k = native.k
k.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
k.CreateToolhelp32Snapshot.restype = w.HANDLE
k.Process32FirstW.argtypes = [w.HANDLE, c.POINTER(Process)]
k.Process32NextW.argtypes = [w.HANDLE, c.POINTER(Process)]
k.GetConsoleProcessList.argtypes = [c.POINTER(w.DWORD), w.DWORD]
k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
k.OpenProcess.restype = w.HANDLE
k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
u = c.WinDLL("user32", use_last_error=True)
Callback = c.WINFUNCTYPE(w.BOOL, w.HWND, c.c_ssize_t)
u.EnumWindows.argtypes = [Callback, c.c_ssize_t]
u.IsWindowVisible.argtypes = [w.HWND]
u.GetWindowThreadProcessId.argtypes = [w.HWND, c.POINTER(w.DWORD)]


def children(pid):
    handle = k.CreateToolhelp32Snapshot(2, 0)
    assert handle not in (None, c.c_void_p(-1).value)
    result = {}
    try:
        item = Process(); item.size = c.sizeof(item)
        more = k.Process32FirstW(handle, c.byref(item))
        while more:
            if item.parent == pid:
                result[item.pid] = item.exe
            more = k.Process32NextW(handle, c.byref(item))
    finally:
        k.CloseHandle(handle)
    return result


def no_child_console(pids):
    values = (w.DWORD * 256)()
    count = k.GetConsoleProcessList(values, 256)
    assert count > 0 and count <= 256
    assert not set(values[:count]).intersection(pids), "Python inherited the interactive terminal"
    visible = []
    @Callback
    def visit(hwnd, _):
        pid = w.DWORD()
        u.GetWindowThreadProcessId(hwnd, c.byref(pid))
        if pid.value in pids and u.IsWindowVisible(hwnd):
            visible.append(pid.value)
        return True
    u.EnumWindows(visit, 0)
    assert not visible, "Background analysis opened another visible window"


def packet(changed=False, count=1200):
    source = 'local base=require(script.Parent.Base)\nlocal r=game.ReplicatedStorage.Action\nlocal t={}\nfunction t.Step() r:FireServer() end\nreturn t\n'
    nodes = [dict(id="root", name="ReplicatedStorage", className="ReplicatedStorage"),
             dict(id="modules", parentId="root", name="Modules", className="Folder"),
             dict(id="remote", parentId="root", name="Action", className="RemoteEvent"),
             dict(id="base", parentId="modules", name="Base", className="ModuleScript", sourceId="base")]
    for index in range(count):
        nodes.append(dict(id=f"s{index:05}", parentId="modules", name=f"Item{index:04}", className="ModuleScript", sourceId="changed" if changed and index == 0 else "common"))
    return dict(format="potassium-ahl", formatVersion=1, schemaVersion=2, hierarchyFormat="potassium-nodes-v2", nodes=nodes,
                sources=[dict(id="base", source="return {}\n"), dict(id="common", source=source), dict(id="changed", source=source.replace("t.Step", "t.Jump"))])


def worker(args):
    exe = Path(args.exe).resolve()
    root = Path(args.fixture)
    report = dict(passed=False, binarySha256=hashlib.sha256(exe.read_bytes()).hexdigest(), sourceExecuted=False, cases={})
    app = None
    children_handles = []
    try:
        out = k.GetStdHandle(-11)
        k.SetConsoleWindowInfo(out, True, c.byref(native.RECT(0, 0, 79, 24)))
        assert k.SetConsoleScreenBufferSize(out, native.COORD(160, 40))
        assert k.SetConsoleWindowInfo(out, True, c.byref(native.RECT(0, 0, 159, 39)))

        def screen():
            rows, active = native.read_screen()
            assert len(active) <= 1, "Double selection during background links"
            assert app.poll() is None, "TUI unexpectedly exited"
            return rows, active

        def wait(predicate, reason, timeout=45):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                rows, active = screen()
                if predicate(rows, active):
                    return rows, active
                time.sleep(.005)
            raise AssertionError(reason)

        def key(letter):
            native.send(native.press(ord(letter.upper()), ord(letter)))

        def launch(case, *, changed=False, missing_python=False, previous=None, watch=None):
            nonlocal app
            input_file = root / "source" / f"Trò chơi {case}.ahl"
            input_file.write_text(json.dumps(packet(changed), ensure_ascii=False), encoding="utf-8")
            target = root / f"result-{case}"
            config = dict(manifestPath=str(input_file), sourceBrowserDir=str(root / "source"), outputDir=str(target))
            if previous is not None: config["referencePrevious"] = previous
            if watch is not None: config["referenceWatch"] = watch
            (root / "potassium-rojo-tui.json").write_text(json.dumps(config), encoding="utf-8")
            environment = os.environ.copy()
            environment["PYTHONPATH"] = str(root / "source")
            if missing_python:
                environment["PATH"] = str(root / "empty-path")
                environment["SystemRoot"] = str(root / "empty-path")
            app = subprocess.Popen([str(exe), "--workspace", str(root)], cwd=exe.parent, env=environment)
            wait(lambda rows, _: any("All scripts 1201" in row for row in rows), "Preview counts did not load")
            original = hashlib.sha256(input_file.read_bytes()).hexdigest()
            key("c")
            wait(lambda rows, _: any("Confirm Potassium" in row for row in rows), "Confirmation missing")
            native.send(native.press(0x0D))
            return input_file, target, original

        def quit():
            nonlocal app
            key("q"); app.wait(timeout=10)
            assert app.returncode == 0
            app = None

        source, target, original = launch("success")
        wait(lambda rows, _: any("Mapping script links" in row for row in rows), "No background-link stage")
        deadline = time.monotonic() + 5
        python = {}
        while time.monotonic() < deadline:
            python = {pid: name for pid, name in children(app.pid).items() if name.lower().startswith(("python", "py."))}
            if python: break
            time.sleep(.005)
        assert python, "Analysis child process was never observed"
        no_child_console(python)
        bars = set()
        hovered = False
        for index in range(12):
            rows, _ = screen()
            if not any("Mapping script links" in row for row in rows): break
            bars.update(row for row in rows if "━" in row)
            header = next(row for row in rows if " SOURCE" in row)
            x, y = header.index("SOURCE") - 1, 7 + index % 2
            native.send([native.move(x + 4, y)])
            deadline = time.monotonic() + .3
            while time.monotonic() < deadline:
                rows, active = screen()
                if [x, y] in active:
                    hovered = True; break
                time.sleep(.002)
            time.sleep(.025)
        assert hovered, "Hover was blocked during source-link analysis"
        rows, _ = wait(lambda rows, _: any("links ready" in row for row in rows), "References did not complete")
        graph = json.loads((target / "_ref/graph.json").read_text(encoding="utf-8"))
        assert graph["stats"]["files"] == 1201
        assert graph["stats"]["require"]["resolved"] == 1200
        assert graph["stats"]["remote"]["resolved"] == 1200
        assert original == hashlib.sha256(source.read_bytes()).hexdigest()
        key("i")
        wait(lambda rows, _: any("Source map:" in row for row in rows), "Details do not show the generated source map")
        native.send(native.press(0x1B))
        report["cases"]["automatic"] = dict(complete=True, pythonHidden=True, hoverResponsive=True, loadingFrames=len(bars), inputUnchanged=True)
        quit()

        source, target, original = launch("cancel")
        wait(lambda rows, _: any("Mapping script links" in row for row in rows) and any((target / "_ref").glob(".stage-*")), "Analyzer never reached owned staging")
        for pid in children(app.pid):
            handle = k.OpenProcess(0x100000 | 0x1000, False, pid)
            if handle: children_handles.append(handle)
        assert children_handles, "No analysis child to supervise during cancellation"
        native.send(native.press(0x1B))
        rows, _ = wait(lambda rows, _: any("link analysis cancelled" in row for row in rows), "Cancel did not finish analysis", 10)
        for handle in children_handles:
            assert k.WaitForSingleObject(handle, 5000) == 0, "Cancelled analysis child survived"
            k.CloseHandle(handle)
        children_handles.clear()
        assert (target / "default.project.json").is_file()
        assert (target / "studio-import-manifest.json").is_file()
        assert original == hashlib.sha256(source.read_bytes()).hexdigest()
        assert not any("Output was not published" in row or "Export failed:" in row for row in rows)
        report["cases"]["cancel"] = dict(childStopped=True, convertedWorkspacePreserved=True, statusHonest=True, inputUnchanged=True)
        quit()

        source, target, original = launch("missing-python", missing_python=True)
        wait(lambda rows, _: any("links incomplete" in row for row in rows), "Missing dependency was not reported")
        assert (target / "default.project.json").is_file() and not (target / "_ref/graph.json").exists()
        key("i")
        wait(lambda rows, _: any("Python 3.11+" in row for row in rows), "Full dependency error not in details")
        native.send(native.press(0x1B))
        assert original == hashlib.sha256(source.read_bytes()).hexdigest()
        report["cases"]["missingPython"] = dict(errorVisible=True, convertedWorkspacePreserved=True, inputUnchanged=True)
        quit()

        (root / "watch list.txt").write_text("Modules/Item0000\n", encoding="utf-8")
        source, target, original = launch("comparison", changed=True, previous="result-success", watch="watch list.txt")
        wait(lambda rows, _: any("links ready" in row for row in rows), "Configured comparison did not finish")
        graph = json.loads((target / "_ref/graph.json").read_text(encoding="utf-8"))
        watched = [entry for entry in graph["changes"] if entry["watch"] and entry["kind"] == "exports"]
        assert watched and watched[0]["detail"] == dict(removed=["Step"], added=["Jump"])
        assert "CẢNH BÁO WATCH" in (target / "_ref/CHANGES.md").read_text(encoding="utf-8")
        assert original == hashlib.sha256(source.read_bytes()).hexdigest()
        report["cases"]["comparison"] = dict(previousAndWatchRunInBackground=True, removedStepAddedJump=True, warningFirst=True)
        quit()
        report["passed"] = True
    except Exception as error:
        report["error"] = str(error)
        try: report["failureFrame"], _ = native.read_screen()
        except Exception: pass
        raise
    finally:
        for handle in children_handles: k.CloseHandle(handle)
        if app is not None and app.poll() is None: app.kill(); app.wait()
        Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--fixture")
    args = parser.parse_args()
    if args.worker: return worker(args)
    assert not Path(args.report).exists()
    with tempfile.TemporaryDirectory(prefix="potassium-background-") as name:
        root = Path(name)
        (root / "source").mkdir(); (root / "empty-path").mkdir()
        for index in range(12): (root / "source" / f"folder{index:02}").mkdir()
        (root / "source/json.py").write_text('raise RuntimeError("Export directory must never be imported")\n', encoding="utf-8")
        startup = subprocess.STARTUPINFO(); startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW; startup.wShowWindow = 0
        subprocess.run([sys.executable, "-B", __file__, *sys.argv[1:], "--worker", "--fixture", str(root)],
                       creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup, timeout=160, check=True)
    report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    print(json.dumps({key: report[key] for key in ["passed", "cases", "binarySha256"]}))


if __name__ == "__main__": main()
