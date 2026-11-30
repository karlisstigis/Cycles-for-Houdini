# SPDX-License-Identifier: Apache-2.0
"""Destructive-boundary tests use disposable directories and synthetic bytes."""

import hashlib
from pathlib import Path

import pytest

from cycles_houdini import texture_cache as cache

pytestmark = [pytest.mark.pure, pytest.mark.cpu]


def derivative(source, revision="a" * 32, *, portable=False, owned=True, folder=None):
    """A generated copy: in the cache folder (``folder``, or ``cycles_tx`` beside the image), or with
    ``folder=False`` in the earlier per-revision layout with its version 1 marker."""
    suffix = ".portable-" if portable else ".0-"
    if folder is False:
        output = source.parent / "cycles_houdini" / revision / (source.name + suffix + "b" * 32 + ".tx")
    else:
        output = (Path(folder) if folder else source.parent / "cycles_tx") / (source.name + suffix + revision + ".tx")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b"generated derivative bytes")
    if owned:
        marker(source, output, legacy=folder is False)
    return output


def marker(source, output, *, legacy=False):
    source_id = hashlib.md5(str(source).replace("\\", "/").encode("utf-8")).hexdigest()
    fields = [cache._PRODUCER, source_id, cache._digest(output), str(output.stat().st_size), "16", "123", "c" * 32]
    if legacy:
        fields = ["cycles_houdini.generated_texture/1", *fields[1:4]]
    Path(str(output) + ".ch-cache").write_text("\n".join(fields) + "\n", encoding="ascii")


def items(source, folder=None):
    return [dict(source=str(source), folder=str(folder) if folder else "")]


def test_resolve_folder_follows_hip_and_keeps_empty():
    assert cache.resolve_folder("", "/scenes/a") == ""
    assert cache.resolve_folder("   ", "/scenes/a") == ""
    assert cache.resolve_folder("cache", "/scenes/a").endswith("/scenes/a/cache")
    assert cache.resolve_folder("/tmp/x/../cache", "/scenes/a").endswith("/tmp/cache")
    assert "\\" not in cache.resolve_folder("sub\\dir", "/scenes/a")


def test_clear_removes_owned_copies_in_the_cache_folder_and_keeps_foreign_files(tmp_path):
    library, folder = tmp_path / "library", tmp_path / "scene" / "cycles_tx"
    library.mkdir()
    source = library / "image.exr"
    source.write_bytes(b"original image")
    stock = derivative(source, "1" * 32, folder=folder)
    portable = derivative(source, "2" * 32, portable=True, folder=folder)
    foreign = derivative(source, "3" * 32, owned=False, folder=folder)
    unrelated = folder / "notes.txt"
    unrelated.write_bytes(b"artist file")
    other_source = library / "other.exr"
    other_source.write_bytes(b"unrelated original")
    other = derivative(other_source, "4" * 32, folder=folder)
    same_name = tmp_path / "elsewhere" / "image.exr"
    same_name.parent.mkdir()
    same_name.write_bytes(b"same file name, other folder")
    same_name_copy = derivative(same_name, "5" * 32, folder=folder)

    result = cache.clear(items(source, folder))

    assert set(result["cleared"]) == {str(stock), str(portable)}
    assert not result["errors"]
    assert str(foreign) in result["skipped"] and str(same_name_copy) in result["skipped"]
    assert foreign.exists() and unrelated.exists() and other.exists() and same_name_copy.exists()
    assert source.read_bytes() == b"original image"
    assert folder.is_dir()  # A chosen cache folder is never removed.
    assert sorted(path.name for path in library.iterdir()) == ["image.exr", "other.exr"]


def test_clear_counts_equally_named_images_in_a_shared_folder_once(tmp_path):
    folder = tmp_path / "scene" / "cycles_tx"
    sources = []
    for name in ("rocks", "moss", "unused"):
        source = tmp_path / "library" / name / "albedo.exr"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"original " + name.encode())
        sources.append(source)
    rocks, moss = derivative(sources[0], "1" * 32, folder=folder), derivative(sources[1], "2" * 32, folder=folder)
    unused = derivative(sources[2], "3" * 32, folder=folder)

    result = cache.clear(items(sources[0], folder) + items(sources[1], folder))

    assert sorted(result["cleared"]) == sorted([str(rocks), str(moss)]) and not result["errors"]
    # The copy of an image the scene does not use is left alone and reported once, not once per image.
    assert result["skipped"] == [str(unused)]
    assert unused.exists()
    result = cache.clear(items(sources[0], folder) + items(sources[1], folder))
    assert not result["cleared"] and result["skipped"] == [str(unused)]


def test_clear_removes_owned_old_layout_copies_with_version_1_markers(tmp_path):
    source = tmp_path / "image.exr"
    source.write_bytes(b"original image")
    emptied = derivative(source, "a" * 32, folder=False)
    kept_folder = derivative(source, "b" * 32, folder=False)
    foreign = derivative(source, "b" * 32, portable=True, owned=False, folder=False)
    scene_folder = tmp_path / "scene" / "cycles_tx"

    result = cache.clear(items(source, scene_folder))

    assert set(result["cleared"]) == {str(emptied), str(kept_folder)}
    assert not result["errors"] and str(foreign) in result["skipped"]
    assert not emptied.parent.exists()  # Emptied revision folders are removed.
    assert foreign.exists() and foreign.parent.is_dir()
    assert (tmp_path / "cycles_houdini").is_dir()
    foreign.unlink()
    assert not cache.clear(items(source, scene_folder))["errors"]
    assert not (tmp_path / "cycles_houdini").exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["image.exr"]


def test_clear_beside_images_removes_the_emptied_cycles_tx_folder(tmp_path):
    source = tmp_path / "image.exr"
    source.write_bytes(b"original image")
    copy = derivative(source)
    result = cache.clear(items(source))
    assert result["cleared"] == [str(copy)] and not result["errors"]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["image.exr"]


def test_clear_keeps_replaced_contents_and_forged_source_marker(tmp_path):
    source = tmp_path / "image.exr"
    source.write_bytes(b"original")
    changed = derivative(source)
    changed.write_bytes(b"replaced original texture")
    forged = derivative(source, "c" * 32)
    marker(tmp_path / "wrong-source.exr", forged)

    result = cache.clear([dict(source=str(source))])

    assert not result["cleared"]
    assert set(result["skipped"]) == {str(changed), str(forged)}
    assert changed.read_bytes() == b"replaced original texture"


def test_clear_never_deletes_any_scene_source_even_if_it_has_marker(tmp_path):
    source = tmp_path / "image.exr"
    source.write_bytes(b"original")
    generated = derivative(source)
    result = cache.clear([dict(source=str(source)), dict(source=str(generated))])
    assert not result["cleared"]
    assert generated.exists()


def test_generate_uses_opaque_native_plan_and_preserves_unowned_targets(tmp_path):
    source = tmp_path / "image.exr"
    source.write_bytes(b"original")
    unowned = derivative(source, owned=False)
    target = unowned.parent / (source.name + ".portable-" + "c" * 32 + ".tx")
    seen = []

    def native(handle):
        seen.append(handle)
        target.write_bytes(b"new derivative")
        marker(source, target)

    result = cache.generate(
        [
            dict(source=str(source), destination=str(unowned), handle="unowned"),
            dict(source=str(source), destination=str(target), handle="opaque native handle"),
        ],
        native,
    )
    assert seen == ["opaque native handle"]
    assert result["generated"] == [str(target)]
    assert result["skipped"] == [str(unowned)]
    assert not result["errors"]
    assert source.read_bytes() == b"original"


@pytest.mark.parametrize("name", ["image.exr.tx", "image.exr.7-hijack.tx", "other.exr.7-" + "a" * 32 + ".tx"])
def test_generate_rejects_non_native_names(tmp_path, name):
    source = tmp_path / "image.exr"
    target = tmp_path / "cycles_tx" / name
    result = cache.generate([dict(source=str(source), destination=str(target), handle=None)], lambda _: pytest.fail())
    assert result["errors"] and not target.exists()


@pytest.mark.parametrize("where", ["source folder", "old layout", "other folder"])
def test_generate_writes_only_into_the_items_cache_folder(tmp_path, where):
    source = tmp_path / "image.exr"
    name = source.name + ".0-" + "a" * 32 + ".tx"
    target = {
        "source folder": tmp_path / name,
        "old layout": tmp_path / "cycles_houdini" / ("a" * 32) / name,
        "other folder": tmp_path / "elsewhere" / name,
    }[where]
    item = dict(source=str(source), destination=str(target), folder=str(tmp_path / "scene" / "cycles_tx"), handle=None)
    result = cache.generate([item], lambda _: pytest.fail())
    assert result["errors"] and not target.exists()


def test_clear_rejects_hardlinks(tmp_path, monkeypatch):
    source = tmp_path / "image.exr"
    source.write_bytes(b"original")
    target = derivative(source)
    real_lstat = Path.lstat

    def hardlinked_lstat(path):
        info = real_lstat(path)
        if path == target:
            from types import SimpleNamespace

            return SimpleNamespace(st_mode=info.st_mode, st_nlink=2, st_file_attributes=0)
        return info

    monkeypatch.setattr(Path, "lstat", hardlinked_lstat)
    result = cache.clear([dict(source=str(source))])
    assert not result["cleared"] and result["errors"]
    assert target.exists()


def test_clear_rejects_reparse_directory(tmp_path, monkeypatch):
    source = tmp_path / "image.exr"
    source.write_bytes(b"original")
    target = derivative(source)
    real_lstat = Path.lstat

    def reparse_lstat(path):
        info = real_lstat(path)
        if path == target.parent:
            from types import SimpleNamespace

            return SimpleNamespace(st_mode=info.st_mode, st_nlink=1, st_file_attributes=0x400)
        return info

    monkeypatch.setattr(Path, "lstat", reparse_lstat)
    result = cache.clear([dict(source=str(source))])
    assert not result["cleared"] and result["errors"] and target.exists()


def test_progress_cancellation_stops_before_delete(tmp_path):
    source = tmp_path / "image.exr"
    source.write_bytes(b"original")
    target = derivative(source)

    class Cancelled(Exception):
        pass

    def cancel(*_):
        raise Cancelled()

    with pytest.raises(Cancelled):
        cache.clear([dict(source=str(source))], cancel)
    assert target.exists()


def test_button_reports_plan_failure_without_mutation(monkeypatch):
    from types import SimpleNamespace
    import sys

    class Interrupted(Exception):
        pass

    hou = SimpleNamespace(isUIAvailable=lambda: False, OperationInterrupted=Interrupted)
    monkeypatch.setitem(sys.modules, "hou", hou)
    records = {}
    rop = SimpleNamespace(path=lambda: "/out/cycles", setCachedUserData=lambda key, value: records.update({key: value}))

    def failed_plan(_):
        raise RuntimeError("Missing world image; fix the input and retry")

    monkeypatch.setattr(cache, "plan_from_rop", failed_plan)
    report = cache.clear_from_rop(dict(node=rop))
    assert not report["cleared"]
    assert report["errors"] == [dict(source="/out/cycles", message="Missing world image; fix the input and retry")]
    assert records["cycles_houdini.texture_cache"] is report

    def interrupted_plan(_):
        raise Interrupted()

    monkeypatch.setattr(cache, "plan_from_rop", interrupted_plan)
    with pytest.raises(Interrupted):
        cache.clear_from_rop(dict(node=rop))


def test_clear_reports_open_copies_as_in_use_and_keeps_them(tmp_path, monkeypatch):
    import errno

    folder = tmp_path / "scene" / "cycles_tx"
    source = tmp_path / "library" / "image.exr"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"original image")
    held = derivative(source, "1" * 32, folder=folder)
    free = derivative(source, "2" * 32, folder=folder)
    old = derivative(source, "3" * 32, folder=False)
    real_unlink = Path.unlink

    def busy_unlink(path, *args, **kwargs):
        if path == held:
            raise OSError(errno.EBUSY, "Device or resource busy", str(path))
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", busy_unlink)
    report = cache.clear(items(source, folder))

    assert sorted(report["cleared"]) == sorted([str(free), str(old)])
    assert report["legacy"] == [str(old)]
    assert report["in_use"] == [str(held)] and not report["errors"] and not report["skipped"]
    assert held.exists() and Path(str(held) + ".ch-cache").exists()
    assert cache.summary(report) == (
        "Texture cache: 2 cleared (of these, 1 from the earlier cycles_houdini folders beside the images); "
        "1 in use and left in place (stop the render or close the program that uses these files, "
        "then press Clear again); 0 unowned or ineligible; 0 errors."
    )
    assert cache.details(report) == [
        "In use by a render or another program, left in place:",
        "  " + held.name + "  (" + str(held.parent) + ")",
    ]


def test_generate_reports_an_open_outdated_copy_as_in_use_and_continues(tmp_path, monkeypatch):
    folder = tmp_path / "cycles_tx"
    sources = [tmp_path / name for name in ("a.exr", "b.exr")]
    for source in sources:
        source.write_bytes(b"original")
    held = derivative(sources[0], "1" * 32, folder=folder)
    fresh = folder / (sources[1].name + ".0-" + "2" * 32 + ".tx")
    monkeypatch.setattr(cache, "_file_in_use", lambda path: Path(path) == held)

    def native(handle):
        if handle == "held":
            raise RuntimeError("Could not generate texture cache in " + str(folder) + ": " + str(sources[0]))
        fresh.write_bytes(b"new derivative")
        marker(sources[1], fresh)

    report = cache.generate(
        [
            dict(source=str(sources[0]), destination=str(held), folder=str(folder), handle="held"),
            dict(source=str(sources[1]), destination=str(fresh), folder=str(folder), handle="free"),
        ],
        native,
    )
    assert report["in_use"] == [str(held)] and report["generated"] == [str(fresh)] and not report["errors"]
    assert held.read_bytes() == b"generated derivative bytes"
    assert cache.summary(report) == (
        "Texture cache: 1 generated; 0 already there (kept, or refreshed when their image changed); "
        "1 in use and left in place (stop the render or close the program that uses these files, "
        "then press Generate again); 0 unowned or ineligible; 0 errors."
    )


def test_error_details_are_plain_lines(tmp_path):
    report = dict(
        action="clear",
        cleared=[],
        skipped=[str(tmp_path / ("foreign.exr.0-" + "f" * 32 + ".tx"))],
        errors=[
            dict(source=str(tmp_path / "image.exr"), message="Access is denied"),
            dict(source="/out/cycles", message="Missing world image"),
        ],
    )
    lines = cache.details(report)
    assert lines == [
        "Not made by this renderer, or changed since, left in place:",
        "  foreign.exr.0-" + "f" * 32 + ".tx  (" + str(tmp_path) + ")",
        "Errors:",
        "  image.exr: Access is denied",
        "  /out/cycles: Missing world image",
    ]
    assert cache.summary(report).endswith("1 unowned or ineligible; 2 errors.")
    assert not any("{" in line or "'source'" in line for line in lines)
    assert cache._reason(PermissionError(13, "Access is denied", "x.tx")) == "Access is denied"
