"""Lo que se encontró en la auditoría de la 3.0.3: contenido de otra versión, discos externos, puertos del FTP, copias de
seguridad incompletas y contraseñas."""
import os
import shutil
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import engine as E  # noqa: E402

servers = pytest.importorskip("pyftpdlib.servers")
from pyftpdlib.authorizers import DummyAuthorizer  # noqa: E402
from pyftpdlib.handlers import FTPHandler  # noqa: E402


def ftp_on(root):
    auth = DummyAuthorizer()
    auth.add_anonymous(str(root), perm="elradfmwMT")
    srv = servers.ThreadedFTPServer(("127.0.0.1", 0), type("H", (FTPHandler,), {"authorizer": auth}))
    threading.Thread(target=srv.serve_forever, kwargs={"timeout": 0.2}, daemon=True).start()
    return srv, srv.socket.getsockname()[1]


@pytest.fixture
def ftp(tmp_path):
    root = tmp_path / "ps5"
    root.mkdir()
    srv, port = ftp_on(root)
    yield root, {"ps5_ip": "127.0.0.1", "ftp_port": port, "retries": 1, "parallel_files": 2, "_memo_dir": str(tmp_path / "memo")}
    srv.close_all()


def make(d, files):
    shutil.rmtree(d, ignore_errors=True)
    for n, b in files.items():
        p = os.path.join(str(d), n)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(b)
    return str(d)


def read(d):
    return {os.path.relpath(os.path.join(r, f), str(d)).replace("\\", "/"): open(os.path.join(r, f), "rb").read()
            for r, _, fs in os.walk(str(d)) for f in fs}


def send(cfg, folder):
    return E.upload_tree(cfg, E.FolderSource(folder).probe(), "/T", threading.Event(), lambda m: None, lambda *a: None)


V1 = {"eboot.bin": b"A" * 500000, "sce_sys/param.json": b'{"v":"01.00"}', "x.dat": b"1" * 1000, "big.dat": b"z" * 400000}
V2 = {"eboot.bin": b"B" * 600000, "sce_sys/param.json": b'{"v":"01.01"}', "x.dat": b"2" * 1000, "big.dat": b"z" * 400000}


@pytest.mark.parametrize("memo", [True, False])
def test_folder_of_another_version_is_not_mixed(ftp, tmp_path, memo):
    root, cfg = ftp
    if not memo:
        cfg.pop("_memo_dir")
    a, b = make(tmp_path / "v1", V1), make(tmp_path / "v2", V2)
    send(cfg, a)
    send(cfg, b)
    assert read(root / "T") == V2
    assert send(cfg, b) == (0, 4, 0)                   # lo mismo otra vez: no se manda nada


def test_cut_folder_continues(ftp, tmp_path):
    root, cfg = ftp
    a = make(tmp_path / "v1", V1)
    make(root / "T", {"eboot.bin": V1["eboot.bin"][:200000], "x.dat": V1["x.dat"]})
    sent, skipped, resumed = send(cfg, a)
    assert (skipped, resumed) == (1, 1) and read(root / "T") == V1


def test_edited_file_with_the_same_size(ftp, tmp_path):
    root, cfg = ftp
    f = tmp_path / "cfg.ini"
    for body in (b"modo=0", b"modo=1"):
        f.write_bytes(body)
        s = E.FileSource(str(f)).probe()
        E.upload(cfg, "/cfg.ini", s.size, lambda off: s.stream(off, cfg, threading.Event(), lambda n: None), lambda n: None,
                 threading.Event(), lambda m: None, local=str(f))
        assert (root / "cfg.ini").read_bytes() == body


def test_disks():
    assert A.disk_of("/mnt/ext0/homebrew") == "/mnt/ext0" and A.disk_of("/data/homebrew") == "/data"
    assert A.work_root("/mnt/usb1/x") == "/mnt/usb1/ps5directo" and A.work_root("/data/x") == A.WORK_ROOT
    assert A.margin_bytes("/mnt/usb0") <= A.GiB
    ok = A.WORK_ITEM_RX.match
    assert ok("/data/ps5directo/x") and ok("/mnt/ext0/ps5directo/incoming/a") and ok("/mnt/usb3/ps5directo/extract/b")
    for bad in ("/data/ps5directo/", "/mnt/ext0/ps5directo/incoming/", "/mnt/ext0/ps5directo", "/mnt/ext0/homebrew/a",
                "/mnt/ext0/ps5directo-papelera/a", "/data/homebrew/x"):
        assert not ok(bad), bad


def test_ftp_on_the_other_port(tmp_path, monkeypatch):
    srv, port = ftp_on(tmp_path)
    try:
        monkeypatch.setattr(A, "save_settings", lambda: None)
        for k, v in (("ps5_ip", "127.0.0.1"), ("ftp_port", 1)):
            monkeypatch.setitem(A.SETTINGS, k, v)
        cfg = dict(A.SETTINGS)
        assert A.ftp_autoport(cfg, (1, port)) and A.SETTINGS["ftp_port"] == cfg["ftp_port"] == port
        assert not A.ftp_autoport(cfg, (1, 2))         # nadie contesta: se queda como está
        assert A.SETTINGS["ftp_port"] == port
    finally:
        srv.close_all()


def test_backup_list_fails_if_the_connection_drops():
    class Dead:
        pass

    def boom(f, p):
        if p.endswith("/b"):
            raise ConnectionResetError("cortado")
        return [("a", {"type": "file", "size": 1}), ("b", {"type": "dir", "size": 0})]
    old, E.ftp_listdir = E.ftp_listdir, boom
    try:
        with pytest.raises(OSError):
            A._ftp_walk_sizes(Dead(), "/user/home", [], threading.Event())
    finally:
        E.ftp_listdir = old


@pytest.mark.skipif(not E.find_7z(""), reason="sin 7-Zip")
def test_the_password_that_really_opens_it(tmp_path):
    import subprocess
    src = make(tmp_path / "s", {"a.txt": b"hola" * 100, "b.bin": b"x" * 5000})
    exe = E.find_7z("")
    f = str(tmp_path / "x.7z")
    subprocess.run([exe, "a", "-psecreta", f, "."], cwd=src, check=True, capture_output=True)
    assert E.open_7z(exe, f, ["mala", "secreta"])[1] == "secreta"
    assert E.open_7z(exe, f, ["mala"]) == (None, None)


@pytest.mark.skipif(not E.find_7z(""), reason="sin 7-Zip")
def test_a_cut_zip_is_not_a_password_problem(tmp_path):
    import zipfile
    f = tmp_path / "x.zip"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("a.bin", os.urandom(200000))
    f.write_bytes(f.read_bytes()[:-3000])
    with pytest.raises(E.PipeError) as e:
        E.list_7z(E.find_7z(""), str(f))
    assert "incompleto" in str(e.value)


def test_new_things_are_new_only_once(tmp_path, monkeypatch):
    """Si un día falla uno de los dos catálogos de Descubrir, al volver lo suyo no sale todo como nuevo."""
    monkeypatch.setattr(A, "RECOMP_FILE", str(tmp_path / "r.json"))
    monkeypatch.setattr(A, "RECOMP", dict(A.RECOMP))
    got = []
    monkeypatch.setattr(A, "notify", lambda *a, **k: got.append(a[1]))
    one = {"id": "A1", "name": "a", "soon": False, "when": "2026-01-01"}
    two = {"id": "B1", "name": "b", "soon": False, "when": "2026-01-02", "src": "prospero"}
    monkeypatch.setattr(A, "_recomp_items_now", lambda: ([dict(one)], {}))
    monkeypatch.setattr(A, "pro_merge", lambda items, pro: items + [dict(two)])
    for ok in (True, False, True):
        monkeypatch.setattr(A.PRO, "fetch", lambda ok=ok: {"B1": two} if ok else (_ for _ in ()).throw(OSError("x")))
        A._recomp_fetch_now()
    assert not got
