"""Atomic staging, lockfile management, crash recovery, and CLI entrypoint for potassium_ref."""
import argparse
import contextlib
import json
import msvcrt
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import time
import uuid
from .graph import build_graph, load_previous, load_spy_log, load_watch
from .model import FORMAT, VERSION, Export, RefError, json_bytes, no_links, read_json, regular, reparse
from .render import rate, render, write_file

def validate_owned_tree(directory):
    no_links(directory)
    if not directory.is_dir():
        raise RefError("_ref must be a directory, not a file")
    pending = [directory]
    while pending:
        parent = pending.pop()
        for item in parent.iterdir():
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise RefError(f"Refusing to follow link/junction in _ref: {item.name}")
            if stat.S_ISDIR(info.st_mode):
                pending.append(item)
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise RefError(f"Refusing special/hard-linked file in _ref: {item.name}")


def remove_owned(path, root):
    root = root.resolve(strict=True)
    no_links(path)
    target = path.resolve(strict=True)
    if target == root or not target.is_relative_to(root):
        raise RefError("Refusing to remove a path outside _ref")
    if path.is_dir():
        validate_owned_tree(path)
        shutil.rmtree(path)
    else:
        path.unlink()


def atomic_json(path, value):
    temporary = path.with_name(path.name + ".tmp")
    if temporary.exists():
        no_links(temporary)
        temporary.unlink()
    write_file(path.parent, temporary.name, json_bytes(value))
    os.replace(temporary, path)


@contextlib.contextmanager
def reference_lock(root):
    if root.exists():
        validate_owned_tree(root)
        marker = root / ".potassium-ref.json"
        if not marker.is_file() or read_json(marker) != {"format": FORMAT, "formatVersion": 1}:
            raise RefError("Existing _ref is not owned by this tool; it will not be deleted")
    else:
        root.mkdir()
        write_file(root, ".potassium-ref.json", json_bytes({"format": FORMAT, "formatVersion": 1}))
    lock = root / ".lock"
    with lock.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RefError("Another reference analysis is using this _ref directory") from error
        if lock.stat().st_size == 0:
            handle.write(b"0")
            handle.flush()
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def recover(root):
    journal_path = root / ".journal.json"
    temporary = root / ".journal.json.tmp"
    if temporary.exists():
        if journal_path.exists():
            temporary.unlink()  # Last durable journal wins; recover its complete generation.
        else:
            try:
                read_json(temporary)
            except RefError:
                backups = [item for item in root.iterdir() if re.fullmatch(r"\.backup-[a-f0-9]{32}", item.name)]
                if any(any(item.iterdir()) for item in backups):
                    raise RefError("Incomplete recovery journal with a nonempty backup; preserving all results")
                temporary.unlink()
            else:
                os.replace(temporary, journal_path)
    if not journal_path.exists():
        return
    journal = read_json(journal_path)
    if not isinstance(journal, dict) or journal.get("format") != FORMAT or journal.get("state") not in {"publishing", "committed"}:
        raise RefError("Invalid recovery journal in _ref; previous results are preserved")
    for key, prefix in (("stage", ".stage-"), ("backup", ".backup-")):
        value = journal.get(key)
        if not isinstance(value, str) or not re.fullmatch(re.escape(prefix) + r"[a-f0-9]{32}", value):
            raise RefError("Invalid recovery directory name")
    old, new = journal.get("old"), journal.get("new")
    if not isinstance(old, list) or not isinstance(new, list) or any(not isinstance(name, str) or name in {"", ".", "..", ".lock", ".potassium-ref.json", ".journal.json"} or "/" in name or "\\" in name or ":" in name for name in old + new):
        raise RefError("Invalid recovery entry names")
    backup, stage = root / journal["backup"], root / journal["stage"]
    if journal["state"] == "publishing":
        for name in new:
            path = root / name
            if path.exists() and (name not in old or (backup / name).exists()):
                remove_owned(path, root)
        for name in old:
            saved = backup / name
            if saved.exists():
                if (root / name).exists():
                    raise RefError("Recovery would overwrite an existing result")
                os.replace(saved, root / name)
            elif not (root / name).exists():
                raise RefError("Recovery is incomplete; backup is preserved")
    for directory in (stage, backup):
        if directory.exists():
            remove_owned(directory, root)
    journal_path.unlink()


def publish(root, stage):
    validate_owned_tree(root)
    backup = root / (".backup-" + uuid.uuid4().hex)
    controls = {".lock", ".potassium-ref.json", stage.name}
    old = sorted(item.name for item in root.iterdir() if item.name not in controls)
    if any(name.startswith((".stage-", ".backup-")) or name.startswith(".journal") for name in old):
        raise RefError("Unfinished staging directory found; previous results are preserved")
    new = sorted(item.name for item in stage.iterdir())
    journal = {"format": FORMAT, "state": "publishing", "stage": stage.name, "backup": backup.name, "old": old, "new": new}
    backup.mkdir()
    atomic_json(root / ".journal.json", journal)
    try:
        for name in old:
            os.replace(root / name, backup / name)
        for name in new:
            os.replace(stage / name, root / name)
        journal["state"] = "committed"
        atomic_json(root / ".journal.json", journal)
    except BaseException:
        recover(root)
        raise
    recover(root)


def _place_id(export):
    place = export.manifest.get("placeId") if isinstance(export.manifest, dict) else None
    return place if isinstance(place, int) and not isinstance(place, bool) and place > 0 else None


def auto_previous(export):
    """Same-folder baseline when no --previous is given: the last complete _ref of this export folder, used only when
    both runs carry the same PlaceId. Returns (hashes or None, reason it was skipped or None)."""
    place = _place_id(export)
    ref_dir = export.ref
    if place is None or not (ref_dir / "hashes.json").is_file() or not (ref_dir / "graph.json").is_file():
        return None, None
    try:
        stored = read_json(ref_dir / "hashes.json")
    except Exception:
        return None, "earlier snapshot unreadable"
    if not isinstance(stored, dict) or stored.get("placeId") != place:
        return None, "earlier snapshot is from another or an unknown place"
    try:
        return load_previous(ref_dir), None
    except RefError as error:
        return None, str(error)


def run(directory, previous=None, watch=None, progress=None, spy_log=None, render_fn=None, tui_exe=None):
    progress = progress or (lambda text: None)
    start = time.perf_counter()
    progress("Kiểm tra export và source...")
    spy_path = Path(os.path.abspath(spy_log)) if spy_log is not None else None
    spy_events = load_spy_log(spy_path)  # read first: spy-log accounts must be learned before nodes are renamed and paths allocated
    export = Export(directory, spy_events=spy_events)
    export.tui_exe = tui_exe
    watch_path = Path(os.path.abspath(watch)) if watch is not None else None
    if watch_path is not None and watch_path.is_relative_to(export.ref):
        raise RefError("Keep the editable watchlist outside _ref; --watch is read-only")
    watchlist = load_watch(watch_path)
    if spy_path is not None and spy_path.is_relative_to(export.ref):
        raise RefError("Keep the remote spy log outside _ref; --spy-log is read-only")
    export.privacy.learn_obj(spy_events)
    spy_events = export.privacy.scrub_obj(spy_events)
    # A same-folder --previous must see the last complete generation after a crash.
    if export.ref.exists() and any((export.ref / name).exists() for name in (".journal.json", ".journal.json.tmp")):
        with reference_lock(export.ref):
            recover(export.ref)
    # Load comparison before any generated files can be replaced, including same-folder baselines.
    skipped = None
    if previous is not None:
        previous_hashes, source = load_previous(previous), "explicit"
    else:
        previous_hashes, skipped = auto_previous(export)
        source = "auto-same-place" if previous_hashes is not None else None
    progress(f"Phân tích {len(export.scripts)} file; không thực thi Luau...")
    graph, hashes = build_graph(export, watchlist, previous_hashes, spy_events=spy_events)
    if source is not None:
        graph["comparisonSource"] = source
    if skipped is not None:
        graph["comparisonSkipped"] = skipped
    if _place_id(export) is not None:
        hashes["placeId"] = _place_id(export)  # lets the next same-folder run check it compares the same place
    export.unchanged()
    with reference_lock(export.ref):
        recover(export.ref)
        # Leftovers from an interrupted pre-publication render are owned, never inputs.
        for item in export.ref.iterdir():
            if re.fullmatch(r"\.stage-[a-f0-9]{32}", item.name):
                remove_owned(item, export.ref)
            elif re.fullmatch(r"\.backup-[a-f0-9]{32}", item.name):
                if any(item.iterdir()):
                    raise RefError("Untracked nonempty backup is preserved; no results will be replaced")
                remove_owned(item, export.ref)
        stage = export.ref / (".stage-" + uuid.uuid4().hex)
        stage.mkdir()
        try:
            progress("Tạo bản sao, chỉ mục, đồ thị và báo cáo thay đổi...")
            (render_fn or render)(stage, export, graph, hashes)
            export.unchanged()
            publish(export.ref, stage)
        except BaseException:
            if stage.exists() and not (export.ref / ".journal.json").exists():
                remove_owned(stage, export.ref)
            raise
    return {"output": str(export.ref), "elapsedSeconds": round(time.perf_counter() - start, 4), "stats": graph["stats"], "changes": len(graph["changes"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Tạo _ref đọc được và bản đồ require/remote, không chạy source.")
    parser.add_argument("export", type=Path, help="Thư mục có default.project.json, studio-import-manifest.json và src/")
    parser.add_argument("--previous", type=Path, help="Export cũ hoặc _ref cũ, chỉ đọc")
    parser.add_argument("--watch", type=Path, help="Watchlist UTF-8 bên ngoài _ref, mỗi dòng một đường dẫn gốc")
    parser.add_argument("--spy-log", type=Path, help="Optional JSON/JSONL Remote Spy capture log to correlate [observed-runtime] payloads")
    parser.add_argument("--tui-exe", type=str, default=None, help="Optional absolute path to potassium-rojo-tui.exe for ready-to-use MCP configs")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        report = run(args.export, args.previous, args.watch, lambda text: print(text, flush=True), spy_log=args.spy_log, tui_exe=args.tui_exe)
    except (RefError, OSError, UnicodeError, ValueError, RecursionError) as error:
        print(f"DỪNG: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Đã hủy; source gốc không thay đổi. Kết quả cũ được giữ hoặc có journal để phục hồi.", file=sys.stderr)
        return 130
    print(f"Hoàn tất: {report['output']}")
    print(f"Require: {rate(report['stats']['require'])}; remote usage: {rate(report['stats']['remote'])}")
    print(f"Source thiếu: {report['stats']['missingSources']}; file một phần/không hỗ trợ: {report['stats']['partialOrUnsupportedFiles']}; thay đổi: {report['changes']}")
    print(f"Thời gian: {report['elapsedSeconds']:.3f}s. Chi tiết: INDEX.md / CHANGES.md / UNRESOLVED.md")
    return 0


