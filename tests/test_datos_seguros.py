"""Nada tuyo se borra ni se escapa: carpeta temporal, comprimidos de la consola, rutas del PC desde el móvil y cargas dobles."""
import os
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A          # noqa: E402
import engine as E       # noqa: E402
import features as F     # noqa: E402


class Src:
    kind = "url"

    def __init__(self, name):
        self.name = name


@pytest.fixture
def mine(tmp_path, monkeypatch):
    """Una carpeta del usuario, con sus cosas, elegida como carpeta temporal."""
    for d in ("Emuladores/PS2", "emuladores/1234abcd", "Mi Juego"):
        os.makedirs(str(tmp_path / d), exist_ok=True)
        (tmp_path / d / "mio.iso").write_bytes(b"x")
    monkeypatch.setitem(A.SETTINGS, "pc_temp_dir", str(tmp_path))
    return tmp_path


def test_temp_folder_is_always_our_own(mine, monkeypatch):
    root = A.pc_temp_root(A.cfg_snapshot())
    assert root == str(mine / A.PC_TEMP_NAME)
    A.emu_tmp_tidy()
    for n in ("1234abcd", "Otra cosa"):
        os.makedirs(os.path.join(A._emu_tmp_root(), n))
    A.emu_tmp_tidy()
    assert os.listdir(A._emu_tmp_root()) == ["Otra cosa"]          # solo se quitan las que llevan número de trabajo
    for d in ("Emuladores/PS2", "emuladores/1234abcd", "Mi Juego"):
        assert (mine / d / "mio.iso").exists()
    monkeypatch.setitem(A.SETTINGS, "pc_temp_dir", root)           # si ya eliges la nuestra, no se anida
    assert A.pc_temp_root(A.cfg_snapshot()) == root


def test_job_folder_never_is_yours(mine):
    cfg = A.cfg_snapshot()
    f = A.pc_job_folder({"sent": 5}, cfg, [Src("Mi Juego.part1.rar")])
    assert f.startswith(A.pc_temp_root(cfg))
    A.pc_drop_folder(cfg, str(mine / "Mi Juego"))
    assert (mine / "Mi Juego" / "mio.iso").exists()
    os.makedirs(f)
    A.pc_drop_folder(cfg, f)
    assert not os.path.exists(f)


def test_half_done_download_of_the_old_version_goes_on(mine):
    name = E.safe_name(E.set_key("Mi Juego.part1.rar"))
    os.makedirs(str(mine / name), exist_ok=True)
    (mine / name / "Mi Juego.part1.rar.part").write_bytes(b"x")
    assert A.pc_job_folder({"sent": 5}, A.cfg_snapshot(), [Src("Mi Juego.part1.rar")]) == str(mine / name)


def test_console_archive_goes_only_when_placed(monkeypatch):
    log, cut = [], [1]
    monkeypatch.setattr(A, "_dm_extract", lambda *a: log.append("abre") or "")
    monkeypatch.setattr(A, "_dm_drop", lambda c, d, got: log.append("borra %s" % got.get("rm")) if got.get("rm") else None)
    monkeypatch.setattr(A, "save_jobs", lambda: None)

    def place(*a):
        log.append("coloca")
        if cut:
            cut.pop()
            raise E.PipeError("corte")
        return ["/data/homebrew/x"]
    monkeypatch.setattr(A, "_dm_place", place)
    job, done = {"id": "1", "log": []}, {}
    args = (job, threading.Event(), {"delete_archives": True}, None, "/d", "/r", ["a.zip"], done)
    with pytest.raises(E.PipeError):
        A._dm_unpack(*args)
    assert log == ["abre", "coloca"]                               # con el corte, el comprimido sigue ahí
    assert A._dm_unpack(*args) == ["/data/homebrew/x"]
    assert log[-1] == "borra ['a.zip']"
    log.clear()
    A._dm_unpack(job, threading.Event(), {"delete_archives": False}, None, "/d", "/r", ["b.zip"], {})
    log[:] = [x for x in log if x.startswith("borra")]
    assert not log                                                 # «Borrar comprimidos al terminar» apagado


def test_console_never_deletes_the_archive_by_itself(monkeypatch):
    seen = {}
    dm = F.Ps5Dm("127.0.0.1")
    monkeypatch.setattr(dm, "_req", lambda m, p, b=None, **k: seen.update(b))
    dm.extract("/a.zip", "/x", "")
    assert seen["delete"] is False


def test_phone_cannot_look_for_or_resend_pc_files(monkeypatch):
    assert "/api/locate" in A.LAN_DENY and "/api/locate" not in A.LAN_ALLOW
    monkeypatch.setattr(A, "read_history", lambda: [{"id": "h", "redo": {"lines": ["C:\\\\Users\\\\yo\\\\a.zip"]}}])
    with pytest.raises(E.PipeError, match="desde el PC"):
        A.fm_api("/api/history/redo", {"id": "h", "_lan": True})


def test_button_and_watch_load_it_once(monkeypatch):
    loads, up = [], []

    def fix(pid, action, auto=False, force=False):
        loads.append(action)
        time.sleep(0.3)
        up.append(1)
        return {"up": True}
    monkeypatch.setattr(A, "_console_fix", fix)
    monkeypatch.setattr(A, "_svc_ok", lambda *a: (bool(up), ""))
    ts = [threading.Thread(target=A.console_fix, args=("ftpsrv", "start")) for _ in range(3)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert loads == ["start"]


def test_archive_goes_to_the_folder_of_what_is_inside(monkeypatch, tmp_path):
    z = tmp_path / "juego.7z"
    z.write_bytes(b"x")
    monkeypatch.setattr(A, "_emu_inside", lambda ps: {str(z): ["dir/juego.3ds"]})
    monkeypatch.setattr(A, "emu_dirs", lambda f, c: {"base": "/data/ecam", "app": "/data/homebrew/x"})
    monkeypatch.setattr(A.E.Ftp, "call", lambda self, fn: fn(None))
    monkeypatch.setattr(A, "_ftp_makedirs", lambda f, t: None)
    monkeypatch.setattr(A, "save_jobs", lambda: None)
    n = len(A.JOBS)
    r = A.emu_put("ecam", "games", [str(z)])
    del A.JOBS[n:]
    assert r["target"] == "/data/ecam/" + F.EMU_FMT["ecam"]["route"][".3ds"]


def test_peek_leaves_the_connection_in_step():
    class Sock:
        def gettimeout(self):
            return 30

        def settimeout(self, t):
            pass

    class Ftp:
        sock, sent, lines = Sock(), [], ["226 de mas", "200 NOOP ok"]

        def putcmd(self, c):
            self.sent.append(c)

        def getmultiline(self):
            return self.lines.pop(0)
    f = Ftp()
    E.ftp_resync(f)
    assert f.sent == ["NOOP"] and not f.lines


def test_new_bfpilot_leftovers_are_recognised():
    assert E.BF_STAGE_RX.search("/data/BFpilot/staging/extract-12-34")
    assert E.BF_STAGE_RX.search("/mnt/ext0/.bfpilot-staging/extract-12-34")
    assert not E.BF_STAGE_RX.search("/data/homebrew/extract-12")
