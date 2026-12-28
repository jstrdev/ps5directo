"""«La PS5 lo baja sola» con PS5 Download Manager: qué motor se usa, contraseñas, dónde se coloca cada cosa y que nunca
se pisa nada; y los límites de firmware de kstuff-ng (14.xx). Sin red ni consola: todo son imitaciones."""
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app as A            # noqa: E402
import engine as E         # noqa: E402
import features as F       # noqa: E402
import pldsafe as P        # noqa: E402


class FakeFs:
    """La consola: {ruta: "dir"|"file"}, con lo justo de FTP."""

    def __init__(self, tree):
        self.t = dict(tree)

    def kind(self, f, p):
        return self.t.get(p)

    def rename(self, a, b):
        assert b not in self.t, "¡pisa %s!" % b
        for k in [k for k in self.t if k == a or k.startswith(a + "/")]:
            self.t[b + k[len(a):]] = self.t.pop(k)

    def ls(self, f, p):
        return [(k[len(p) + 1:], {"type": v}) for k, v in self.t.items()
                if k.startswith(p + "/") and "/" not in k[len(p) + 1:]]


@pytest.fixture
def fs(monkeypatch):
    box = FakeFs({})

    class Ftp:
        def __init__(self, cfg):
            pass

        def call(self, fn):
            return fn(box)
    monkeypatch.setattr(A.E, "Ftp", Ftp)
    monkeypatch.setattr(A.E, "ftp_listdir", box.ls)
    monkeypatch.setattr(A, "_ftp_kind", box.kind)
    monkeypatch.setattr(A, "_ftp_makedirs", lambda f, p: box.t.setdefault(p, "dir"))
    monkeypatch.setattr(A, "_dm_rmdir", lambda p, tries=1: None)
    monkeypatch.setattr(A, "ftp_rmtree", lambda *a, **k: None)
    monkeypatch.setattr(A, "notify", lambda *a, **k: None)
    monkeypatch.setitem(A.SETTINGS, "console_fw", "11.60")
    return box


def job(**k):
    j = A.new_job(["http://x/a.zip"], "", "/data/homebrew", where="zdl")
    j.update(k)
    return j


ROOT = "/data/ps5directo/descargas"


def place(fs, items, base="juego", **k):
    x = ROOT + "/id/x0"
    fs.t[x] = "dir"
    for n, t in items.items():
        fs.t[x + "/" + n] = t
    return A._dm_place(job(**k), {}, x, base, ROOT)


def test_place_single_folder_goes_up(fs):
    assert place(fs, {"PPSA1-app": "dir", "PPSA1-app/eboot.bin": "file"}) == ["/data/homebrew/PPSA1-app"]
    assert "/data/homebrew/PPSA1-app/eboot.bin" in fs.t


def test_place_keeps_readmes(fs):
    assert place(fs, {"PPSA1-app": "dir", "leeme.txt": "file"}) == ["/data/homebrew/PPSA1-app"]
    assert ROOT + "/juego (textos)/leeme.txt" in fs.t


def test_place_loose_files_in_a_folder(fs):
    assert place(fs, {"eboot.bin": "file", "sce_sys": "dir"}) == ["/data/homebrew/juego"]
    assert place(fs, {"A": "dir", "B": "dir"}, base="dos") == ["/data/homebrew/dos"]


def test_place_images_and_pkg(fs):
    assert place(fs, {"PPSA2.exfat": "file"}) == ["/data/homebrew/PPSA2.exfat"]
    assert place(fs, {"x.pkg": "file"}) == ["/data/pkg/x.pkg"]


def test_place_never_overwrites(fs):
    fs.t["/data/homebrew/PPSA1-app"] = "dir"
    assert place(fs, {"PPSA1-app": "dir"}) == [ROOT + "/PPSA1-app"]
    assert place(fs, {"PPSA1-app": "dir"}) == [ROOT + "/PPSA1-app (2)"]


def test_external_disk_stays_on_it(fs):
    assert A.work_root("/mnt/ext0/homebrew") + "/descargas" == "/mnt/ext0/ps5directo/descargas"


class Dm:
    PORT = 8130
    on = True

    def __init__(self, ip="", good=None, err=""):
        self.good, self.err, self.tried, self.j = good, err, [], None

    def alive(self):
        return Dm.on

    def extract(self, path, to, pw=""):
        self.tried.append(pw)
        ok = pw == self.good and not self.err
        self.j = {"op": "extract", "path": path, "state": "done" if ok else "failed", "error": self.err,
                  "code": "damaged" if self.err else "" if ok else "wrong_password" if pw else "need_password"}

    def state(self):
        return {"job": self.j}

    explain = staticmethod(F.Ps5Dm.explain)


CFG = {"passwords": ["guardada"], "guess_passwords": True, "ps5_ip": "1.2.3.4"}


def extract(fs, dm, name="a.7z", **k):
    return A._dm_extract(job(**k), threading.Event(), CFG, dm, "/data/z/" + name, "/data/z/x0")


def test_passwords_in_order(fs):
    dm = Dm(good="guardada")
    assert extract(fs, dm) == ""
    assert dm.tried == ["", "guardada"]
    dm = Dm(good="mia")
    assert extract(fs, dm, password="mia") == ""
    assert dm.tried == ["mia"]
    dm = Dm(good="web.com")
    assert extract(fs, dm, name="x [WEB.com].rar") == ""


def test_unknown_password_is_asked(fs):
    with pytest.raises(E.PipeError, match="contraseña"):
        extract(fs, Dm(good="otra"))


def test_damaged_is_reported_not_retried(fs):
    dm = Dm(err="the archive is damaged or could not be read")
    assert "dañado" in extract(fs, dm)
    assert len(dm.tried) == 1


def run_zdl(monkeypatch, urls, dm_on, z_on, load_ok=True, **k):
    seen = []
    Dm.on = dm_on

    def load(pid, act, force=False):
        seen.append("load")
        if not load_ok:
            raise E.PipeError("sin cargador")
        Dm.on = True
    monkeypatch.setattr(A.F, "Ps5Dm", Dm)
    monkeypatch.setattr(A.F, "Zftpd", type("Z", (), {"PORT": 8888, "__init__": lambda s, ip: None, "alive": lambda s: z_on}))
    monkeypatch.setattr(A, "extra_payload", load)
    monkeypatch.setattr(A, "dm_job", lambda *a: seen.append("dm"))
    monkeypatch.setattr(A, "zftpd_job", lambda j, c, why="": seen.append("zftpd"))
    A.zdl_job(job(lines=urls, **k), threading.Event())
    return seen


def test_engine_choice(monkeypatch):
    web, mag, rar = ["https://x/a.zip"], ["magnet:?xt=urn:btih:abc"], ["https://x/a.part1.rar?k=1"]
    go = lambda *a, **k: run_zdl(monkeypatch, *a, **k)      # noqa: E731
    assert go(web, True, True) == ["dm"]
    assert go(web, False, True) == ["zftpd"]                 # como hasta ahora, sin cargar nada
    assert go(web, False, False) == ["load", "dm"]
    assert go(rar, False, True) == ["load", "dm"]            # zftpd no abre rar
    assert go(web, False, True, password="x") == ["load", "dm"]
    assert go(rar, False, True, load_ok=False) == ["load", "zftpd"]
    assert go(mag, True, True) == ["zftpd"]
    assert go(mag, True, False) == ["load", "zftpd"]
    assert go(web, True, True, zdl_ids={"https://x/a.zip": 3}) == ["zftpd"]      # ya lo tenía a medias zftpd


def test_started_job_waits_for_the_same_engine(monkeypatch):
    dm = {"dl": {"https://x/a.zip": {"id": 1, "name": "", "done": False}}}
    with pytest.raises(E.PipeError, match="sigue por donde iba"):
        run_zdl(monkeypatch, ["https://x/a.zip"], False, True, load_ok=False, dm=dm)


def test_explain_keeps_original():
    m = F.Ps5Dm.explain("the link opens a web page, not a file")
    assert "página web" in m and "opens a web page" in m
    assert F.Ps5Dm.explain("algo raro") == "algo raro"


def test_cleanup_does_not_preselect_downloads():
    class Bf:
        def listdir(self, p):
            return [{"name": "titulo"}, {"name": "0a1b2c3d"}]
    items = []
    A._cleanup_downloads(Bf(), "/data/ps5directo", lambda p, lab: items.append({"path": p, "label": lab}), items)
    assert [x["keep"] for x in items] == [True, False]


@pytest.mark.parametrize("fw,rng,kr", [("11.60", False, False), ("12.00", True, True), ("13.60", True, True),
                                       ("14.00", True, True), ("14.42", True, True), ("14.60", False, False)])
def test_fpkg_by_firmware(monkeypatch, fw, rng, kr):
    monkeypatch.setitem(A.SETTINGS, "console_fw", fw)
    monkeypatch.setitem(A.SETTINGS, "fpkg_mode", "kraken")
    assert A.fpkg_range() is rng and A.fpkg_kraken() is kr


def test_kstuff_ng_files_are_not_interchangeable():
    c = lambda f, fw: P.classify("", "", f, fw)             # noqa: E731
    assert c("kstuff-14xx.elf", "14.00")["fw_ok"] and not c("kstuff-14xx.elf", "13.60")["fw_ok"]
    assert c("kstuff-ng.elf", "13.60")["fw_ok"] and not c("kstuff-ng.elf", "14.00")["fw_ok"]
    assert not c("kstuff.elf", "14.20")["fw_ok"]
    assert c("ElKerninoStuff.elf", "14.23")["family"] == "kstuff-14xx"
    assert c("kstuff-lite-1.11.elf", "13.60")["family"] == "kstuff-lite"
    assert c("kstuff-1.15-dr-test3-stable.elf", "13.60")["family"] == "kstuff-dr"
