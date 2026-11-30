# SPDX-License-Identifier: Apache-2.0
"""Explicit, scene-scoped texture derivative actions.

Generated copies live in the ROP's Cache Folder (default ``$HIP/cycles_tx``), or in a ``cycles_tx``
folder beside each image when the field is empty. A copy is named after its image:
``<image name>.<version>-<fingerprint>.tx`` or ``<image name>.portable-<fingerprint>.tx``.

Original image paths are never deletion targets. Only renderer-created derivatives
with matching provenance and unchanged contents can be removed or replaced. Clear also
removes owned copies of the scene's images from the earlier per-revision layout
``<image folder>/cycles_houdini/<revision>/``; those copies are no longer read.
"""

from __future__ import annotations

from contextlib import nullcontext
import errno
import hashlib
import os
from pathlib import Path
import re
import stat

_REVISION = re.compile(r"[0-9a-fA-F]{32}")
_HEX = re.compile(r"[0-9a-fA-F]{32}")
_SUFFIX = re.compile(r"(?:\.[0-9]+-|\.portable-)[0-9a-fA-F]{32}\.tx")
_PRODUCER = "cycles_houdini.generated_texture/2"
# Marker field counts: version 1 belongs to the earlier per-revision layout.
_MARKERS = {"cycles_houdini.generated_texture/1": 4, _PRODUCER: 7}
_MAX_ENTRIES = 100_000
DEFAULT_FOLDER = "$HIP/cycles_tx"
BESIDE_FOLDER = "cycles_tx"
LEGACY_FOLDER = "cycles_houdini"


def resolve_folder(text, hip):
    """An evaluated Cache Folder as an absolute path with forward slashes; empty stays empty.

    A relative entry is taken relative to the scene folder ($HIP).
    """
    text = str(text).strip()
    if not text:
        return ""
    path = os.path.abspath(os.path.join(str(hip), text.replace("\\", "/")))
    return os.path.normpath(path).replace("\\", "/")


def cache_folder(rop, at_time=None):
    """The ROP's evaluated Cache Folder: one meaning for buttons, live and final rendering and SOHO."""
    import hou
    from .rop.rop_controls import value

    now = hou.time() if at_time is None else at_time
    return resolve_folder(value(rop, "texture_cache_folder", now), hou.text.expandString("$HIP"))


def default_folder():
    """The default Cache Folder of the current scene, for sessions that have no ROP."""
    import hou

    return resolve_folder(DEFAULT_FOLDER.replace("$HIP", ""), hou.text.expandString("$HIP"))


def _plain_path(path):
    """Reject symlinks, Windows junctions/reparse points and linked files."""
    path = Path(os.path.abspath(path))
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("Linked texture cache paths are not eligible: " + str(part))
        if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise ValueError("Hardlinked texture cache files are not eligible: " + str(part))
    return path


def _folder(source, folder=None):
    """The directory holding the copies of one image: the given cache folder or ``cycles_tx`` beside it."""
    return Path(os.path.abspath(folder)) if folder else Path(os.path.abspath(source)).parent / BESIDE_FOLDER


def _legacy(source, destination):
    """A copy in the earlier ``<image folder>/cycles_houdini/<revision>/`` layout."""
    return destination.parent.parent == source.parent / LEGACY_FOLDER and bool(
        _REVISION.fullmatch(destination.parent.name)
    )


def _destination(source, destination, folder=None, *, legacy=False):
    source = _plain_path(source)
    destination = _plain_path(destination)
    inside = destination.parent == _folder(source, folder) or (legacy and _legacy(source, destination))
    if destination == source or not inside:
        raise ValueError("Cache destination is outside the source's texture cache folder")
    suffix = destination.name.removeprefix(source.name)
    if suffix == destination.name or not _SUFFIX.fullmatch(suffix):
        raise ValueError("Unexpected generated texture cache filename")
    return destination


# Windows sharing and lock violations: another handle keeps the file open without delete sharing.
_WINDOWS_IN_USE = (32, 33)
_IN_USE = "in use and left in place"
_IN_USE_ACTION = "stop the render or close the program that uses these files, then press {button} again"


def _in_use_error(error):
    """True when an OS error means that the file is open elsewhere (a render, another program)."""
    if not isinstance(error, OSError):
        return False
    return getattr(error, "winerror", None) in _WINDOWS_IN_USE or error.errno in (errno.EBUSY, errno.ETXTBSY)


def _file_in_use(path):
    """True when an existing file cannot be replaced because another handle holds it (Windows only)."""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    delete, share_all, open_existing, reparse = 0x00010000, 0x7, 3, 0x00200000
    handle = kernel32.CreateFileW(str(path), delete, share_all, None, open_existing, reparse, None)
    if handle == wintypes.HANDLE(-1).value:
        return ctypes.get_last_error() in _WINDOWS_IN_USE
    kernel32.CloseHandle(handle)
    return False


def _reason(error):
    """A plain sentence for a report line: no exception class or repr text."""
    if isinstance(error, OSError) and error.strerror:
        return error.strerror
    return str(error)


def _digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "md5").hexdigest()


def _owned(source, destination, folder=None, *, legacy=False):
    """Require a small versioned marker and the original generated bytes."""
    destination = _destination(source, destination, folder, legacy=legacy)
    marker = _plain_path(str(destination) + ".ch-cache")
    if not marker.is_file() or marker.stat().st_size > 256:
        return False
    fields = marker.read_text(encoding="ascii").splitlines()
    if not fields or _MARKERS.get(fields[0]) != len(fields) or not _HEX.fullmatch(fields[2]):
        return False
    source_id = hashlib.md5(str(source).replace("\\", "/").encode("utf-8")).hexdigest()
    if fields[1].lower() != source_id or not fields[3].isdigit():
        return False
    return (
        destination.is_file()
        and destination.stat().st_size == int(fields[3])
        and _digest(destination) == fields[2].lower()
    )


def generate(items, generate_native, progress=None):
    """Generate exactly the native plans supplied; no renderer or output image."""
    report = dict(action="generate", generated=[], reused=[], skipped=[], in_use=[], errors=[])
    for index, item in enumerate(items):
        if progress:
            progress(index / max(len(items), 1), item["source"])
        source, target = item["source"], item["destination"]
        try:
            if not target or source.startswith("op:"):
                report["skipped"].append(source)
                continue
            destination = _destination(source, target, item.get("folder"))
            # Never overwrite an unowned image, even in a cache folder.
            existed = destination.exists()
            if existed and not _owned(source, destination, item.get("folder")):
                report["skipped"].append(str(destination))
                continue
            try:
                generate_native(item["handle"])
            except (OSError, RuntimeError) as error:
                # A copy that has to be replaced while a render or another program has it open.
                if _in_use_error(error) or (existed and _file_in_use(destination)):
                    report["in_use"].append(str(destination))
                    continue
                raise
            report["reused" if existed else "generated"].append(str(destination))
        except (OSError, ValueError, RuntimeError, UnicodeError) as error:
            report["errors"].append(dict(source=source, message=_reason(error)))
    if progress:
        progress(1.0, "Complete")
    return report


def _remove_empty(folder):
    """Remove a cache folder this renderer creates beside images once Clear has emptied it."""
    try:
        _plain_path(folder)
        os.rmdir(folder)
    except (OSError, ValueError):
        pass


def clear(items, progress=None):
    """Unlink positively identified derivatives for the scene's file sources.

    Looks in each image's current cache folder and in the earlier per-revision layout beside the image.
    In a shared folder, equally named images see each other's copies; a copy is reported as skipped once,
    and only when none of the scene's images owns it.
    """
    report = dict(action="clear", cleared=[], legacy=[], skipped=[], in_use=[], errors=[])
    left = {}  # Candidates no source has removed yet, in first-seen order.
    folders = {}
    for item in items:
        if not item["source"].startswith("op:"):
            folders.setdefault(item["source"], set()).add(item.get("folder") or "")
    sources = sorted(folders)
    original_paths = {os.path.normcase(os.path.abspath(source)) for source in sources}
    listings = {}
    inspected = 0

    def entries(directory):
        nonlocal inspected
        key = os.path.normcase(str(directory))
        if key not in listings:
            names = []
            for entry in os.scandir(directory):
                inspected += 1
                if inspected > _MAX_ENTRIES:
                    raise RuntimeError("Texture cache scan exceeded its bounded entry limit")
                names.append(entry.name)
            listings[key] = names
        return listings[key]

    for index, source_text in enumerate(sources):
        if progress:
            progress(index / max(len(sources), 1), source_text)
        try:
            source = _plain_path(source_text)
            current = [(_plain_path(_folder(source, folder)), folder, False) for folder in sorted(folders[source_text])]
            legacy_root = _plain_path(source.parent / LEGACY_FOLDER)
            legacy = []
            if legacy_root.is_dir():
                for name in entries(legacy_root):
                    revision = legacy_root / name
                    if _REVISION.fullmatch(name) and _plain_path(revision).is_dir():
                        legacy.append((revision, None, True))
            for directory, folder, is_legacy in current + legacy:
                if not directory.is_dir():
                    continue
                for name in entries(directory):
                    candidate = directory / name
                    suffix = name.removeprefix(source.name)
                    if suffix == name or not _SUFFIX.fullmatch(suffix):
                        continue
                    if progress:
                        progress(index / max(len(sources), 1), str(candidate))
                    key = os.path.normcase(os.path.abspath(candidate))
                    if key in original_paths:
                        left.setdefault(key, str(candidate))
                        continue
                    try:
                        if not _owned(source_text, candidate, folder, legacy=is_legacy):
                            left.setdefault(key, str(candidate))
                            continue
                        # Recheck path identity immediately before each unlink.
                        _destination(source, candidate, folder, legacy=is_legacy)
                        marker = _plain_path(str(candidate) + ".ch-cache")
                        try:
                            candidate.unlink()
                        except OSError as error:
                            if not _in_use_error(error):
                                raise
                            # Open in a render or another program: the copy and its marker stay.
                            left.pop(key, None)
                            if str(candidate) not in report["in_use"]:
                                report["in_use"].append(str(candidate))
                            continue
                        marker.unlink()
                        left.pop(key, None)
                        report["cleared"].append(str(candidate))
                        if is_legacy:
                            report["legacy"].append(str(candidate))
                    except (OSError, ValueError, UnicodeError) as error:
                        report["errors"].append(dict(source=str(candidate), message=_reason(error)))
                # Folders that exist only for generated copies beside the image; never a folder elsewhere.
                if is_legacy or directory == source.parent / BESIDE_FOLDER:
                    _remove_empty(directory)
            if legacy:
                _remove_empty(legacy_root)
        except (OSError, ValueError, RuntimeError) as error:
            report["errors"].append(dict(source=source_text, message=_reason(error)))
    cleared = {os.path.normcase(os.path.abspath(path)) for path in report["cleared"]}
    held = {os.path.normcase(os.path.abspath(path)) for path in report["in_use"]}
    report["skipped"] = [path for key, path in left.items() if key not in cleared and key not in held]
    if progress:
        progress(1.0, "Complete")
    return report


def _count(number, singular, plural=None):
    return f"{number} {singular if number == 1 else (plural or singular + 's')}"


def summary(report):
    """One plain sentence for the Generate or Clear message."""
    generate = report["action"] == "generate"
    button = "Generate" if generate else "Clear"
    parts = []
    if generate:
        parts += [
            f"{len(report.get('generated', ()))} generated",
            f"{len(report.get('reused', ()))} already there (kept, or refreshed when their image changed)",
        ]
    else:
        cleared = f"{len(report.get('cleared', ()))} cleared"
        if report.get("legacy"):
            cleared += f" (of these, {len(report['legacy'])} from the earlier cycles_houdini folders beside the images)"
        parts.append(cleared)
    if report.get("in_use"):
        parts.append(f"{len(report['in_use'])} {_IN_USE} ({_IN_USE_ACTION.format(button=button)})")
    parts.append(f"{len(report.get('skipped', ()))} unowned or ineligible")
    parts.append(_count(len(report.get("errors", ())), "error"))
    return "Texture cache: " + "; ".join(parts) + "."


def details(report):
    """Readable detail lines, grouped by reason: a heading, then one file per line."""
    lines = []

    def group(heading, paths):
        if paths:
            lines.append(heading)
            lines.extend("  " + Path(path).name + "  (" + str(Path(path).parent) + ")" for path in paths)

    group("In use by a render or another program, left in place:", report.get("in_use", ()))
    group("Not made by this renderer, or changed since, left in place:", report.get("skipped", ()))
    if report.get("errors"):
        lines.append("Errors:")
        for error in report["errors"]:
            source = error.get("source", "")
            # Files are named by their file name; a node path (a scene failure) stays whole.
            name = Path(source).name if Path(source).suffix else source
            lines.append("  " + (name + ": " if name else "") + str(error.get("message", "")))
    return lines


def plan_from_rop(rop):
    """Use standard scene extraction, including resolved linked Blender shaders."""
    import hou
    from . import load
    from .scene import native_scene
    from .blender.prototype_leases import PrototypeLeases, split_update

    class Owner:
        pass

    native = load()
    owner = Owner()
    leases = PrototypeLeases(owner)
    handle = native.create("CPU", 1, 1, 1, False, False, False, False, None, True, 1)
    try:
        payload, metadata = split_update(native_scene.capture(rop))
        submission = object()
        leases.begin(submission, metadata)
        snapshot = native.apply(handle, payload, hou.time(), False)
        leases.commit(submission)
        return native.texture_cache_plan(snapshot, cache_folder(rop))
    finally:
        try:
            native.close(handle)
        finally:
            leases.close()


class _ProgressError(Exception):
    """A failed progress update: a fault in this module, never a texture problem of the scene."""


def _from_rop(kwargs, action):
    import hou
    from . import load

    rop = kwargs["node"] if isinstance(kwargs, dict) else kwargs
    ui = hou.isUIAvailable()
    title = "Texture Cache " + action.title()
    # The second (long operation) bar carries the fraction and the current source.
    context = (
        hou.InterruptableOperation(title, long_operation_name=title, open_interrupt_dialog=True)
        if ui
        else nullcontext()
    )
    with context as operation:

        def progress(fraction, message):
            if operation is None:
                return
            try:
                operation.updateLongProgress(fraction, message)
            except hou.OperationInterrupted:
                raise
            except Exception as error:
                # Not an OSError/ValueError/RuntimeError: per-item handlers in
                # generate() and clear() cannot record it as a source error.
                raise _ProgressError(f"Texture cache progress update failed: {error!r}") from error

        try:
            progress(0, "Collecting scene texture sources")
            items = plan_from_rop(rop)
            report = (
                generate(items, load().texture_cache_generate, progress)
                if action == "generate"
                else clear(items, progress)
            )
        except (hou.OperationInterrupted, _ProgressError):
            raise
        except Exception as error:
            # Scene acquisition is all-or-nothing. In particular an invalid
            # world source must not turn a partial texture list into deletion.
            report = dict(
                action=action,
                generated=[],
                reused=[],
                cleared=[],
                legacy=[],
                skipped=[],
                in_use=[],
                errors=[dict(source=rop.path(), message=_reason(error))],
            )
    rop.setCachedUserData("cycles_houdini.texture_cache", report)
    message, lines = summary(report), details(report)
    if ui:
        hou.ui.displayMessage(message, details="\n".join(lines))
    else:
        print(message)
        for line in lines:
            print(line)
    return report


def generate_from_rop(kwargs):
    return _from_rop(kwargs, "generate")


def clear_from_rop(kwargs):
    return _from_rop(kwargs, "clear")
