import functools
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen
import json

import pytest

import app

pytest.importorskip("pyftpdlib")
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import ThreadedFTPServer


@pytest.fixture
def direct_source(tmp_path, monkeypatch):
    payload = b"\x7fCNT" + bytes(range(256)) * 5000
    state = {"corrupt": False, "requests": []}
    root = tmp_path / "ftp"
    (root / "data" / "homebrew").mkdir(parents=True)

    class FTP(FTPHandler):
        def ftp_RETR(self, path):
            if state["corrupt"]:
                file = Path(path)
                data = file.read_bytes()
                file.write_bytes(bytes([data[0] ^ 1]) + data[1:])
            return super().ftp_RETR(path)

    class HTTP(BaseHTTPRequestHandler):
        def do_GET(self):
            state["requests"].append(self.headers.get("Range"))
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="example.pkg"')
            self.end_headers()
            try:
                self.wfile.write(payload)
            except OSError:
                pass

    auth = DummyAuthorizer()
    auth.add_anonymous(str(root), perm="elradfmwMT")
    FTP.authorizer = auth
    ftp = ThreadedFTPServer(("127.0.0.1", 0), FTP)
    http = ThreadingHTTPServer(("127.0.0.1", 0), HTTP)
    workers = [
        threading.Thread(target=functools.partial(ftp.serve_forever, timeout=0.05, handle_exit=False), daemon=True),
        threading.Thread(target=http.serve_forever, daemon=True),
    ]
    for thread in workers:
        thread.start()
    monkeypatch.setattr(app, "cfg_snapshot", lambda: {
        "ps5_ip": "127.0.0.1", "ftp_port": ftp.socket.getsockname()[1],
        "send_refresh": False, "retries": 0, "dest": "/data/pkg",
    })
    try:
        job = app.new_job([f"http://127.0.0.1:{http.server_port}/download"], "", "/data/homebrew", direct_pkg=True)
        yield state, job, root, payload
    finally:
        http.shutdown()
        http.server_close()
        ftp.close_all()
        for thread in workers:
            thread.join(timeout=3)


def test_pkg_from_http_lands_in_exact_folder_without_local_copy(direct_source, tmp_path, monkeypatch):
    state, job, root, expected = direct_source
    cancel = threading.Event()
    changes = []
    original = app.setj

    def track(job, **fields):
        if fields.get("verify_bytes") is not None:
            changes.append(fields["verify_bytes"])
        original(job, **fields)

    monkeypatch.setattr(app, "setj", track)
    sources = app.probe_job(job, cancel)
    result = app.transfer_job(job, sources, cancel)
    assert result == {"mode": "done", "placed": ["/data/homebrew/example.pkg"], "game": False}
    assert (root / "data/homebrew/example.pkg").read_bytes() == expected
    assert list(tmp_path.rglob("*.pkg")) == [root / "data/homebrew/example.pkg"]
    assert not list(root.rglob("*.ps5part"))
    assert state["requests"] == ["bytes=0-0", None]
    assert job["sent"] == job["total"] == len(expected)
    assert changes == sorted(changes) and changes[0] == 0 and changes[-1] == len(expected)
    assert job["verify_bytes"] is None
    assert any("SHA-256 verificado" in m for m in job["log"])


def test_corrupt_copy_is_never_published(direct_source):
    state, job, root, expected = direct_source
    state["corrupt"] = True
    cancel = threading.Event()
    sources = app.probe_job(job, cancel)
    with pytest.raises(app.E.UploadVerificationError, match="SHA-256"):
        app.transfer_job(job, sources, cancel)
    assert not list(root.rglob("*.pkg"))
    assert not list(root.rglob("*.ps5part"))


def test_existing_same_size_file_is_preserved(direct_source):
    state, job, root, expected = direct_source
    target = root / "data/homebrew/example.pkg"
    before = b"?" * len(expected)
    target.write_bytes(before)
    cancel = threading.Event()
    sources = app.probe_job(job, cancel)
    with pytest.raises(app.E.UploadVerificationError, match="Ya existe"):
        app.transfer_job(job, sources, cancel)
    assert target.read_bytes() == before
    assert state["requests"] == ["bytes=0-0"]


@pytest.mark.parametrize("phone,lan", [(False, False), (True, False), (False, True)])
def test_add_pkg_mode_and_legacy_request(phone, lan, monkeypatch):
    monkeypatch.setattr(app, "PHONE", phone)
    monkeypatch.setattr(app, "JOBS", [])
    monkeypatch.setattr(app, "save_jobs", lambda: None)
    if lan:
        monkeypatch.setattr(app.Handler, "lan", True, raising=False)

    with app.Server(("127.0.0.1", 0), app.Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def add(payload):
                request = Request(f"http://127.0.0.1:{server.server_port}/api/add",
                                  data=json.dumps(payload).encode(),
                                  headers={"X-Token": app.TOKEN, "Content-Type": "application/json"})
                with urlopen(request, timeout=3) as response:
                    return json.load(response)
            base = {"lines": "https://example.test/download", "dest": "/data/homebrew", "where": "pc"}
            assert add({**base, "direct_pkg": True})["ok"]
            job = app.JOBS[-1]
            assert job["direct_pkg"] and job["raw"] and job["where"] == "ps5"
            assert job["dest"] == "/data/homebrew"
            assert add(base)["ok"]
            assert not app.JOBS[-1]["raw"]
            assert app.JOBS[-1]["where"] == ("ps5" if phone else "pc")
        finally:
            server.shutdown()
            thread.join(timeout=3)

