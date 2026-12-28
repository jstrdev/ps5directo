"""La ventana de «Instalar» por dentro: revisar lo que eliges, dejarlo esperando a que termine la instalación, abrir los
comprimidos en el PC y reconocer de qué consola es un juego."""
import os
import sys
import threading
import zipfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app as A            # noqa: E402
import engine as E         # noqa: E402
import features as F       # noqa: E402

SEVENZ = E.find_7z("")
need7z = pytest.mark.skipif(not SEVENZ, reason="sin 7-Zip")


@pytest.fixture
def env(monkeypatch, tmp_path):
    st = {"dirs": {"app": "/data/homebrew/PPSA99203", "data": "/data/PCSX2", "data_on": True, "base": "/data/PCSX2"}, "mk": []}

    class Ftp:
        def __init__(self, cfg):
            pass

        def call(self, fn):
            return fn(None)
    monkeypatch.setattr(A.E, "Ftp", Ftp)
    monkeypatch.setattr(A, "emu_dirs", lambda f, c: dict(st["dirs"]))
    monkeypatch.setattr(A, "_ftp_makedirs", lambda f, p: st["mk"].append(p))
    monkeypatch.setattr(A, "save_jobs", lambda: None)
    monkeypatch.setattr(A, "notify", lambda *a, **k: None)
    monkeypatch.setattr(A, "JOBS", [])
    monkeypatch.setattr(A, "pc_temp_root", lambda cfg: str(tmp_path / "tmp"))
    return st


def f(tmp_path, name, data=b"x" * 50):
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


def z(tmp_path, name, files):
    p = str(tmp_path / name)
    with zipfile.ZipFile(p, "w") as h:
        for n in files:
            h.writestr(n, b"x" * 50)
    return p


def test_every_emulator_has_formats():
    ids = {c["id"] for c in F.CATALOG if c.get("emu")}
    assert ids <= set(F.EMU_FMT) and set(F.EMU_FMT) <= ids
    for c in F.CATALOG:                                    # las carpetas de «route» y «need» existen en su ficha
        if c.get("emu"):
            dirs = {x["dir"] for x in c["emu"].get("extra_dirs") or []} | {"bios"}
            fm = F.EMU_FMT[c["id"]]
            assert set((fm.get("route") or {}).values()) | set(fm.get("need") or []) <= dirs, c["id"]


@need7z
def test_check_warns_only_about_what_it_does_not_open(env, tmp_path):
    ok, bad = f(tmp_path, "a.iso"), f(tmp_path, "b.sfc")
    assert A.emu_check("ps5sx2", "games", [ok, bad])["bad"] == ["b.sfc"]
    assert A.emu_check("ps5sx2", "games", [z(tmp_path, "c.zip", ["c/juego.iso"])]) ["bad"] == []
    assert A.emu_check("ps5sx2", "games", [z(tmp_path, "d.zip", ["d.sfc"])])["bad"] == ["d.zip"]
    assert A.emu_check("fbneo", "games", [z(tmp_path, "mslug.zip", ["201-p1.bin"])]) == {
        "bad": [], "pack": 0, "exts": [".zip", ".7z"], "n": 1}
    assert A.emu_check("retroarch", "games", [bad])["bad"] == []


def test_files_wait_for_the_install_and_go_out_after(env, tmp_path, monkeypatch):
    env["dirs"] = {"app": None, "data": "/data/PCSX2", "data_on": False, "base": "/data/PCSX2"}
    inst = A.new_job(["https://x/a.zip"], "", "/data/homebrew")
    inst["rec_ver"] = {"id": "ps5sx2", "tag": "v1"}
    inst["status"] = "enviando"
    A.JOBS.append(inst)
    p = f(tmp_path, "a.iso")
    assert A.emu_put("ps5sx2", "games", [p])["waiting"]
    A.emu_put("ps5sx2", "games", [p])                      # elegirlo dos veces no lo manda dos veces
    assert A.inst_state("ps5sx2")["waiting"] == {"games": 1}
    assert len(A.JOBS) == 1
    inst["status"] = "hecho"
    A.inst_after(inst)
    assert [j["emu"] for j in A.JOBS[1:]] == [{"id": "ps5sx2", "what": "games"}]
    assert A.JOBS[1]["dest"] == "/data/PCSX2/games" and "after_put" not in inst


def test_each_system_to_its_folder(env, tmp_path):
    env["dirs"]["base"] = "/data"
    A.emu_put("ecam", "games", [f(tmp_path, "a.wua"), f(tmp_path, "b.nds"), f(tmp_path, "c.nsp")])
    assert sorted(j["dest"] for j in A.JOBS) == ["/data/cemu/games", "/data/eden/roms", "/data/melonds/games"]


@need7z
def test_archives_are_opened_on_the_pc(env, tmp_path):
    a = z(tmp_path, "juego.zip", ["x/juego.cue", "x/juego.bin", "x/leeme.txt", "x/portada.jpg"])
    A.emu_put("psswanstation", "games", [a, f(tmp_path, "otro.chd")])
    job = A.JOBS[0]
    assert job["emu_unpack"]
    A.emu_unpack(job, A.cfg_snapshot(), threading.Event())
    assert sorted(os.path.basename(p) for p in job["lines"]) == ["juego.bin", "juego.cue", "otro.chd"]
    assert "emu_unpack" not in job
    A.emu_tmp_tidy()
    assert all(os.path.exists(p) for p in job["lines"])    # aún se están mandando
    job["status"] = "hecho"
    A.emu_tmp_tidy()
    assert not os.path.exists(A._emu_tmp_root())
    assert os.path.exists(a)                               # lo tuyo no se toca


@need7z
def test_archive_with_nothing_useful(env, tmp_path):
    A.emu_put("ps5sx2", "games", [z(tmp_path, "n.zip", ["leeme.txt"])])
    with pytest.raises(E.PipeError, match="no hay nada"):
        A.emu_unpack(A.JOBS[0], A.cfg_snapshot(), threading.Event())


def iso(tmp_path, name, vol, extra=b""):
    d = bytearray(17 * 2048 + 64)
    d[16 * 2048:16 * 2048 + 6] = b"\x01CD001"
    d[16 * 2048 + 8:16 * 2048 + 40] = vol.ljust(32)
    return f(tmp_path, name, bytes(d) + extra + b"\0" * (2 * 1024 * 1024))


def test_iso_system(tmp_path):
    assert F.iso_system(iso(tmp_path, "a.iso", b"PLAYSTATION", b"BOOT2 = cdrom0:\\SLES")) == "ps2"
    assert F.iso_system(iso(tmp_path, "b.iso", b"PLAYSTATION", b"BOOT = cdrom:\\SLES")) == "ps1"
    assert F.iso_system(iso(tmp_path, "c.iso", b"PSP GAME")) == "psp"
    assert F.iso_system(f(tmp_path, "d.iso", b"\0" * 0x1C + b"\xc2\x33\x9f\x3d" + b"\0" * 100)) == "gc"
    assert F.iso_system(f(tmp_path, "e.iso")) == ""


@need7z
def test_guess(env, tmp_path):
    g = lambda *p: set(A.emu_guess(list(p))["emus"])        # noqa: E731
    assert g(f(tmp_path, "a.sfc")) == {"snes9x"}
    assert g(iso(tmp_path, "b.iso", b"PSP GAME")) == {"psp5"}
    assert g(iso(tmp_path, "c.iso", b"PLAYSTATION", b"BOOT2")) == {"crux2", "ps5sx2"}
    assert g(z(tmp_path, "d.zip", ["d.z64", "leeme.txt"])) == {"mupen64"}
    # lo de PS5 y lo que no se sabe va como siempre
    assert g(z(tmp_path, "e.zip", ["PPSA1-app/eboot.bin", "PPSA1-app/sce_sys/param.json"])) == set()
    assert g(f(tmp_path, "x.pkg")) == set() and g(f(tmp_path, "x.exfat")) == set() and g(f(tmp_path, "x.bin")) == set()


def test_console_webs_only_lists_pages(monkeypatch):
    import http.server

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            html = self.server.html
            self.send_response(200)
            self.send_header("Content-Type", "text/html" if html else "application/json")
            self.end_headers()
            self.wfile.write(b"<title>Mi &amp; web</title>" if html else b"{}")

        def log_message(self, *a):
            pass
    srv = []
    for html in (True, False):
        x = http.server.HTTPServer(("127.0.0.1", 0), H)
        x.html = html
        threading.Thread(target=x.serve_forever, daemon=True).start()
        srv.append(x)
    ports = [x.server_address[1] for x in srv]
    monkeypatch.setattr(F, "CONSOLE_WEBS", {ports[0]: "", ports[1]: "No es una web"})
    monkeypatch.setattr(F, "EXTRA_PAYLOADS", [])
    monkeypatch.setitem(A.SETTINGS, "ps5_ip", "127.0.0.1")
    got = A.console_webs()["items"]
    for x in srv:
        x.shutdown()
    assert [(x["port"], x["name"]) for x in got] == [(ports[0], "Mi & web")]


@need7z
def test_same_names_in_two_archives_do_not_collide(env, tmp_path):
    a, b = z(tmp_path, "uno.zip", ["u.cue", "track01.bin"]), z(tmp_path, "dos.zip", ["d.cue", "track01.bin", "leeme.txt"])
    A.emu_put("psswanstation", "games", [a, b])
    job = A.JOBS[0]
    A.emu_unpack(job, A.cfg_snapshot(), threading.Event())
    got = sorted(os.path.basename(p) for p in job["lines"])
    assert got == ["dos", "track01.bin", "u.cue"]
    assert sorted(os.listdir(next(p for p in job["lines"] if p.endswith("dos")))) == ["d.cue", "track01.bin"]


@need7z
def test_send_again_starts_from_your_file(env, tmp_path):
    a = z(tmp_path, "juego.zip", ["juego.iso"])
    A.emu_put("ps5sx2", "games", [a])
    job = A.JOBS[0]
    A.emu_unpack(job, A.cfg_snapshot(), threading.Event())
    assert job["orig_lines"] == [a]
    job["status"] = "cancelado"
    A.emu_tmp_tidy()
    assert os.path.exists(job["lines"][0])                 # cancelado: se puede reintentar
    nj = A.new_job(job["orig_lines"], "", job["dest"], raw=True)
    A.emu_carry(nj, job)
    assert nj["emu"]["id"] == "ps5sx2" and nj["emu_unpack"]
