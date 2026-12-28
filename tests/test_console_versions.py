"""La app con las versiones nuevas de lo que corre en la consola. Los servidores de aquí imitan lo que hace el código
publicado de Payload Manager (0.5 y 0.6) y de BFpilot (0.4.4, 0.5.0 y 0.5.1)."""
import http.server
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.parse

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A  # noqa: E402
import engine as E  # noqa: E402
import features as F  # noqa: E402


class Web(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def out(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _go(self):
        u = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.route(u.path, q, body)
    do_GET = do_POST = _go


def serve(cls):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), cls)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# --- Payload Manager -------------------------------------------------------------------------------------------------
def slot_key(fn):
    """slot_local_key() de Payload Manager 0.6: el nombre sin extensión, sin versión y sin «-ps5»."""
    k = re.sub(r"(?i)\.(elf|bin)$", "", fn)
    k = re.split(r"[_\-. ][vV]?\d", k, maxsplit=1)[0]
    return re.sub(r"(?i)[-_. ]ps[45]$", "", k)


@pytest.fixture(params=["0.5", "0.6"])
def pm(request):
    items = []

    class PM(Web):
        def route(self, p, q, body):
            if p == "/list_payloads":
                return self.out({"items": items})
            if p == "/manage:upload":
                key = slot_key(q["filename"])
                if request.param == "0.6":
                    used, base, n = {x["slot"] for x in items}, "local/" + key, 1
                    slot = base
                    while slot in used:
                        if q.get("mode") != "keep_both":
                            return self.out({"error": "Failed to receive or save request"}, 500)
                        n += 1
                        slot = "%s-%d" % (base, n)
                else:
                    slot = q["filename"]
                items.append({"slot": slot, "filename": q["filename"], "size": len(body)})
                return self.out({})
            self.out({}, 404)
    srv = serve(PM)
    yield F.PayloadManager("127.0.0.1", srv.server_address[1])
    srv.shutdown()


def test_new_version_next_to_the_old_one(pm):
    names = ["ftpsrv_v0.22.elf", "ftpsrv-ps5_v0.23.elf", "kstuff1.13-fpkg-dr-test8-rest.elf", "kstuff1.14-fpkg-dr.elf"]
    for n in names:
        pm.upload(n, b"\x7fELF")
    assert sorted(x["filename"] for x in pm.payloads()) == sorted(names)
    assert pm.find("ftpsrv")["filename"] == "ftpsrv-ps5_v0.23.elf"


def test_find_takes_the_newest_program():
    pm = F.PayloadManager("127.0.0.1")
    mk = lambda *n: [{"filename": x} for x in n]     # noqa: E731
    assert pm.find("ftpsrv", mk("ftpsrv_v0.9.elf", "ftpsrv_v0.22.elf", "ftpsrv-ps5-install_v0.23.elf",
                                "ftpsrv.elf"))["filename"] == "ftpsrv_v0.22.elf"
    assert pm.find("bfpilot", [{"filename": "bfpilot.elf", "version": "0.5.1"}, {"filename": "bfpilot_v0.4.4.elf"}]
                   )["filename"] == "bfpilot.elf"
    assert pm.find("ftpsrv", []) is None


def test_ps5_elf_and_not_the_ps4_one():
    pick = lambda *n: A._pld_pick_elf([{"name": x} for x in n], "ftpsrv")["name"]      # noqa: E731
    assert pick("ftpsrv-ps4.elf", "ftpsrv-ps5-install.elf", "ftpsrv-ps5.elf") == "ftpsrv-ps5.elf"
    assert pick("ftpsrv-ps4.elf", "ftpsrv.elf") == "ftpsrv.elf"
    assert A._pld_pick_elf([{"name": "BFpilot.elf"}], "bfpilot")["name"] == "BFpilot.elf"


def test_only_payloads_are_counted():
    system = [{"name": "SceProc%d" % i, "is_daemon": False} for i in range(80)]
    assert not any("payloads cargados" in c["text"] for c in A.pld_combo([], system + [{"name": "a.elf", "is_daemon": True}]))
    many = [{"name": "p%d.elf" % i, "is_daemon": True} for i in range(10)]
    assert any("Tienes 10 payloads" in c["text"] for c in A.pld_combo([], system + many))


def test_nanodns_without_its_file(monkeypatch):
    monkeypatch.setattr(A.PS, "ftp_read_all", lambda f, p, limit=0: None)
    assert A._nd_read(None, "/data/nanodns/nanodns.ini") is None


# --- BFpilot ---------------------------------------------------------------------------------------------------------
@pytest.fixture(params=["0.4.4", "0.5.0", "0.5.1"])
def bf(request, tmp_path):
    ftpd = pytest.importorskip("pyftpdlib.servers")
    from pyftpdlib.authorizers import DummyAuthorizer
    from pyftpdlib.handlers import FTPHandler
    v, busy = request.param, threading.Lock()
    root = str(tmp_path)

    class BF(Web):
        def route(self, p, q, body):
            q.update(urllib.parse.parse_qsl(body.decode()))
            full = lambda x: root + x        # noqa: E731
            err = lambda m, c=409: self.out({"ok": False, "error": m}, c)      # noqa: E731
            if p == "/api/fs/list":
                es = []
                for n in os.listdir(full(q["path"])):
                    st = os.stat(full(q["path"] + "/" + n))
                    es.append({"name": n, "dir": os.path.isdir(full(q["path"] + "/" + n)), "mode": st.st_mode & 0o777})
                return self.out({"ok": True, "entries": es})
            if p == "/api/fs/stat":
                return self.out({"ok": True}) if os.path.exists(full(q["path"])) else err("No such file", 404)
            if p == "/api/fs/mkdir":
                os.makedirs(full(q["path"]), exist_ok=True)
                return self.out({"ok": True})
            if p == "/api/fs/job/status":
                return self.out({"ok": True, "busy": False, "doneFiles": 0, "error": ""})
            if p == "/api/fs/delete":
                shutil.rmtree(full(q["path"]))
                return self.out({"ok": True})
            if p == "/api/fs/rename":
                if v == "0.5.1" and os.path.dirname(q["src"]) != os.path.dirname(q["dst"]):
                    return err("Invalid name", 400)
                if v != "0.4.4" and os.path.exists(full(q["dst"])):
                    return err("destination already exists")
                os.rename(full(q["src"]), full(q["dst"]))
                return self.out({"ok": True})
            if p == "/api/fs/chmod":
                if v == "0.4.4":
                    os.chmod(full(q["path"]), 0o777)
                    return self.out({"ok": True, "mode": 511})
                if not busy.acquire(blocking=False):
                    return err("another file-manager job is running")
                try:
                    time.sleep(0.01)
                    n = 1
                    os.chmod(full(q["path"]), 0o777)
                    if q.get("recursive") == "1":
                        for d, ds, fs in os.walk(full(q["path"])):
                            for x in ds + fs:
                                os.chmod(os.path.join(d, x), 0o777)
                                n += 1
                finally:
                    busy.release()
                return self.out({"ok": True, "verified": n, "skipped": 0})
            err("no such endpoint", 404)

    auth = DummyAuthorizer()
    auth.add_anonymous(root, perm="elradfmwMT")
    handler = type("H", (FTPHandler,), {"authorizer": auth})
    ftp = ftpd.ThreadedFTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=ftp.serve_forever, daemon=True).start()
    web = serve(BF)
    c = E.BFpilot({"ps5_ip": "127.0.0.1", "bf_port": web.server_address[1], "ftp_port": ftp.address[1]})
    c.root = root
    yield c
    c._ftp_close()
    web.shutdown()
    ftp.close_all()


def tree(root, rel, files):
    for n in files:
        p = os.path.join(root + rel, n)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as fh:
            fh.write(rel + n)
        os.chmod(p, 0o644)


def test_place_and_permissions(bf):
    files = ["eboot.bin", "sce_sys/param.json"] + ["d%d/f%d" % (i % 9, i) for i in range(250)]
    tree(bf.root, "/data/ps5directo/extract/j1/PPSA00001", files)
    bf.mkdir("/data/homebrew")
    dst = "/data/homebrew/PPSA00001"
    bf.rename("/data/ps5directo/extract/j1/PPSA00001", dst)
    changed, seen, notable = bf.fix_perms(dst)
    assert changed >= len(files) and seen >= len(files) and notable["eboot.bin"] == 0o644
    for d, ds, fs in os.walk(bf.root + dst):
        for x in ds + fs:
            assert os.stat(os.path.join(d, x)).st_mode & 0o777 == 0o777, x


def test_update_over_what_is_there(bf):
    tree(bf.root, "/data/homebrew/PPSA00002", ["eboot.bin", "saves/mine.sav", "assets/a"])
    tree(bf.root, "/data/x/new", ["eboot.bin", "assets/a", "assets/b"])
    A.bf_merge(bf, "/data/x/new", "/data/homebrew/PPSA00002")
    got = {os.path.relpath(os.path.join(d, f), bf.root + "/data/homebrew/PPSA00002"): open(os.path.join(d, f)).read()
           for d, _, fs in os.walk(bf.root + "/data/homebrew/PPSA00002") for f in fs}
    assert got == {"eboot.bin": "/data/x/neweboot.bin", "assets/a": "/data/x/newassets/a",
                   "assets/b": "/data/x/newassets/b", "saves/mine.sav": "/data/homebrew/PPSA00002saves/mine.sav"}


def test_same_folder_rename_never_overwrites_with_the_new_ones(bf):
    if "0.4.4" in os.environ.get("PYTEST_CURRENT_TEST", ""):
        pytest.skip("la 0.4.4 sí sustituye")
    tree(bf.root, "/data", ["a", "b"])
    with pytest.raises(E.PipeError):
        bf.rename("/data/a", "/data/b")
    assert open(bf.root + "/data/b").read() == "/datab"


# --- Descubrir: instalar un payload sin iniciarlo ---------------------------------------------------------------------
def test_payload_cards_match_what_is_installed():
    p = {"name": "OmniPad-CE", "repo": "jpemendonca/OmniPad-CE"}
    items = [{"slot": "a", "filename": "OmniPad-CE.elf"}, {"slot": "b", "filename": "OmniPad-CE_v0.10.elf"},
             {"slot": "c", "filename": "OmniPad-CE_v0.9.elf"}, {"slot": "d", "filename": "AnyController_v1.0.elf"}]
    assert [x["slot"] for x in A.pm_installed(p, items)] == ["b", "c", "a"]
    assert A.pm_installed({"name": "Kraken Mount", "repo": "quer3q/kraken-mount"}, [{"slot": "k", "filename": "kraken-mount.elf"}])
    assert not A.pm_installed(p, [])


def test_payload_keep_auto_noauto(monkeypatch, tmp_path):
    items, conf, launched, installed = [], {"AUTOLOAD_LIST": "local/otro,!3000,local/omni", "AUTOLOAD_ENABLED": True}, [], []

    class PM:
        def payloads(self):
            return items

        def config(self):
            return conf

    class Safe:
        def pm_install(self, pm, name, data, meta, **k):
            installed.append(name)
            if not any(x["filename"] == name for x in items):
                items.append({"slot": "local/omni-2", "filename": name})
            return {"slot": "local/omni-2"}

        def pm_set_autoload(self, pm, new, **k):
            conf["AUTOLOAD_LIST"] = new

        def launch(self, *a, **k):
            launched.append(a)
    elf = tmp_path / "x.elf"
    elf.write_bytes(b"\x7fELF")
    tag = ["v0.9"]
    monkeypatch.setattr(A, "pls_pm", lambda: PM())
    monkeypatch.setattr(A, "PLS", Safe())
    monkeypatch.setattr(F, "EXTRA_PAYLOADS", [{"id": "omni", "name": "OmniPad-CE", "repo": "x/OmniPad-CE", "port": None}])
    monkeypatch.setattr(F, "fetch_payload", lambda *a, **k: (str(elf), tag[0]))
    items += [{"slot": "local/omni", "filename": "OmniPad-CE_v0.8.elf"}, {"slot": "local/otro", "filename": "otro.elf"}]
    A.extra_payload_keep("omni", "keep")
    assert installed == ["OmniPad-CE_v0.9.elf"] and conf["AUTOLOAD_LIST"] == "local/otro,!3000,local/omni"
    A.extra_payload_keep("omni", "auto")
    assert conf["AUTOLOAD_LIST"] == "local/otro,!3000,local/omni-2"       # la nueva ocupa el sitio de la vieja
    A.extra_payload_keep("omni", "auto")
    assert conf["AUTOLOAD_LIST"].count("omni") == 1
    A.extra_payload_keep("omni", "noauto")
    assert conf["AUTOLOAD_LIST"] == "local/otro" and len(items) == 3
    A.extra_payload_keep("omni", "auto")
    assert conf["AUTOLOAD_LIST"] == "local/otro,local/omni-2"
    tag[0] = "v1.0-beta2"
    with pytest.raises(A.PS.NeedsConfirm):
        A.extra_payload_keep("omni", "auto")
    assert not launched                                                      # ninguna de estas lo pone en marcha
