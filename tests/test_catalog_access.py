"""1.6.4: partial catalog reads are reported, and the photo pickers say why there's nothing to pick (no photos / no RAW
photos) instead of staying on "Reading catalog…". Uses small synthetic Lightroom-style catalogs.

    .venv\\Scripts\\python.exe tests\\test_catalog_access.py"""
import os
import sqlite3
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
from autostyle import catalog as lrcat  # noqa: E402

SCHEMA = """
create table AgLibraryRootFolder (id_local integer primary key, absolutePath text, relativePathFromCatalog text);
create table AgLibraryFolder (id_local integer primary key, rootFolder integer, pathFromRoot text);
create table AgLibraryFile (id_local integer primary key, folder integer, baseName text, extension text);
create table Adobe_images (id_local integer primary key, id_global text, rootFile integer, pick real, rating real,
    fileWidth integer, fileHeight integer, colorLabels text, captureTime text, masterImage integer);
create table Adobe_imageDevelopSettings (image integer, text text);
create table AgHarvestedExifMetadata (image integer, isoSpeedRating real, aperture real, shutterSpeed real,
    focalLength real, flashFired integer, cameraModelRef integer);
create table AgInternedExifCameraModel (id_local integer primary key, value text);
create table Adobe_libraryImageDevelopHistoryStep (image integer, name text, dateCreated real, text text);
create table AgLibraryCollection (id_local integer primary key, name text, parent integer, creationId text,
    systemOnly integer);
create table AgLibraryCollectionImage (image integer, collection integer);
"""


def make_catalog(folder, exts, name="Test.lrcat", wal=False):
    path = os.path.join(folder, name)
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    con.execute("insert into AgLibraryRootFolder values (1, ?, '')", (folder.replace("\\", "/") + "/",))
    con.execute("insert into AgLibraryFolder values (1, 1, 'shoot/')")
    for i, ext in enumerate(exts, 1):
        con.execute("insert into AgLibraryFile values (?, 1, ?, ?)", (i, f"IMG_{i:04}", ext))
        con.execute("insert into Adobe_images values (?, ?, ?, 0, 1, 6000, 4000, '', '2026-12-04T10:00:00', null)",
                    (i, f"uuid-{i}", i))
    con.commit()
    if wal:
        con.execute("pragma journal_mode=wal")
    return path, con


def test_partial_read_warning():
    real_connect = sqlite3.connect
    with tempfile.TemporaryDirectory() as d:
        path, con = make_catalog(d, ["ARW", "ARW"])
        con.close()
        # a normal read: no warning
        assert len(lrcat.list_photos(path)) == 2
        assert lrcat.partial_read_warning(path) is None

        def deny_journal(database, *a, **k):  # what macOS privacy protection does to a protected folder's journal
            if isinstance(database, str) and "mode=ro" in database and "immutable" not in database:
                raise sqlite3.OperationalError("unable to open database file")
            return real_connect(database, *a, **k)

        lrcat.sqlite3.connect = deny_journal
        try:
            assert len(lrcat.list_photos(path)) == 2  # still readable (main file only)
            # no journal next to the catalog: the main file is everything, no warning
            assert lrcat.partial_read_warning(path) is None
            with open(path + "-wal", "wb") as f:
                f.write(b"\0" * 64)
            msg = lrcat.partial_read_warning(path)
            assert msg and "only read part of this catalog" in msg, msg
            if sys.platform == "darwin":
                assert "Full Disk Access" in msg
            else:
                assert "Quit Lightroom Classic" in msg
            # can't even look at the journal (permission): assume the worst
            real_stat = lrcat.os.stat

            def no_stat(p, *a, **k):
                if str(p).endswith("-wal"):
                    raise PermissionError(1, "Operation not permitted")
                return real_stat(p, *a, **k)

            lrcat.os.stat = no_stat
            try:
                assert lrcat._journal_state(path) == "unknown"
                assert lrcat.partial_read_warning(path)
            finally:
                lrcat.os.stat = real_stat
            # an empty journal is no journal
            with open(path + "-wal", "wb"):
                pass
            assert lrcat.partial_read_warning(path) is None
            with open(path + "-wal", "wb") as f:
                f.write(b"\0" * 64)
        finally:
            lrcat.sqlite3.connect = real_connect
        # access comes back: a full read clears the warning
        os.remove(path + "-wal")
        lrcat.list_photos(path)
        assert lrcat.partial_read_warning(path) is None
        # other catalogs aren't affected
        assert lrcat.partial_read_warning(os.path.join(d, "Other.lrcat")) is None


def test_wal_catalog_reads_through_journal():
    """Lightroom open (journal with uncommitted-to-main-file changes): mode=ro sees them, no warning."""
    with tempfile.TemporaryDirectory() as d:
        path, con = make_catalog(d, ["ARW"], wal=True)
        con.execute("pragma wal_autocheckpoint=0")
        con.execute("insert into AgLibraryFile values (2, 1, 'IMG_0002', 'CR3')")
        con.execute("insert into Adobe_images values (2, 'uuid-2', 2, 0, 1, 6000, 4000, '', '', null)")
        con.commit()
        assert os.path.getsize(path + "-wal") > 0
        assert len(lrcat.list_photos(path)) == 2
        assert lrcat.partial_read_warning(path) is None
        con.close()


def _app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _wait(app, cond, timeout=10):
    end = time.time() + timeout
    while time.time() < end and not cond():
        app.processEvents()
        time.sleep(0.02)
    return cond()


def test_no_raw_message():
    from autostyle import gui
    with tempfile.TemporaryDirectory() as d:
        path, con = make_catalog(d, ["JPG", "JPG", "HIF", "jpg"])
        con.close()
        photos, collections, warning = gui.read_catalog_for_picker(path)
        assert len(photos) == 4 and collections == [] and warning is None
    msg = gui.no_raw_message(photos)
    assert msg.startswith("No RAW photos in this catalog (it has 3 JPG, 1 HIF)"), msg
    assert "no photos" in gui.no_raw_message([])


def test_wizards_say_why_nothing_to_pick():
    app = _app()
    from autostyle import gui
    with tempfile.TemporaryDirectory() as d:
        jpg_path, con = make_catalog(d, ["JPG", "JPG"], name="Jpegs.lrcat")
        con.close()
        empty_path, con = make_catalog(d, [], name="Empty.lrcat")
        con.close()
        raw_path, con = make_catalog(d, ["ARW", "ARW", "JPG"], name="Raw.lrcat")
        con.close()
        for cls in (gui.NewProjectWizard, gui.NewCullWizard):
            w = cls(None)
            w.load_catalog(jpg_path)
            assert _wait(app, lambda: w.count.text() != "Reading catalog…"), cls
            assert w.count.text().startswith("No RAW photos in this catalog (it has 2 JPG)"), w.count.text()
            assert not w.next_btn.isEnabled()
            assert w.catalog_note.isHidden()
            # toggling a filter keeps the explanation (refresh used to leave the old text)
            w.only_unedited.setChecked(not w.only_unedited.isChecked())
            assert w.count.text().startswith("No RAW photos"), w.count.text()
            w.load_catalog(empty_path)
            assert w.count.text() == "Reading catalog…"
            assert _wait(app, lambda: w.count.text() != "Reading catalog…")
            assert "no photos" in w.count.text(), w.count.text()
            w.load_catalog(raw_path)
            assert _wait(app, lambda: w.count.text() != "Reading catalog…")
            assert "photos will be" in w.count.text() or "No photos match" in w.count.text(), w.count.text()
            assert len(w.photos) == 2
            # a partial-read warning shows under the count
            w.catalog_loaded((lrcat.list_photos(raw_path), [], "Virten Studio could only read part of this catalog"))
            assert not w.catalog_note.isHidden() and "only read part" in w.catalog_note.text()
            # a stale result from an earlier load is ignored (the user picked another catalog meanwhile)
            w.load_catalog(jpg_path)
            w.load_catalog(raw_path)
            assert _wait(app, lambda: w.count.text() != "Reading catalog…")
            for _ in range(30):
                app.processEvents()
                time.sleep(0.01)
            assert len(w.photos) == 2 and not w.count.text().startswith("No RAW"), w.count.text()
            # the slow-read hint appears only while still reading the same catalog
            w._load_token += 1
            w.count.setText("Reading catalog…")
            w.set_catalog_note("")
            assert w.catalog_note.isHidden()
            w.close()
            w.deleteLater()
            app.processEvents()


def test_slow_hint_text():
    from autostyle import gui
    assert gui.SLOW_CATALOG_HINT.startswith("Still reading")
    if sys.platform == "darwin":
        assert "Full Disk Access" in gui.SLOW_CATALOG_HINT


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print("ok ", t.__name__)
    print(f"{len(tests)} passed")
