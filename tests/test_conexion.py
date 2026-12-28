"""Payloads que no conectan o que se caen a media faena: la aplicación se recupera sola o dice qué pasa."""
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A          # noqa: E402
import engine as E       # noqa: E402
import features as F     # noqa: E402
from test_pldsafe import make_elf      # noqa: E402

CFG = {"ps5_ip": "127.0.0.1", "ftp_port": 2121, "bf_port": 5905}


class FakeBF(E.BFpilot):
    """BFpilot que pierde el trabajo las primeras `lose` veces."""
    def __init__(self, lose, dst=False):
        super().__init__(CFG)
        self.lose, self.dst, self.starts, self.deleted, self.polls = lose, dst, 0, [], 0

    def _req(self, method, path, query=None, form=None, timeout=20, **k):
        if path.endswith("archive/prepare"):
            self.starts += 1
            self.polls = 0
            return {"ok": True}
        if path.endswith("archive/status"):
            self.polls += 1
            if self.starts <= self.lose and self.polls > 1:
                return {"ok": True, "state": "error", "source": "", "error": "previous archive job was interrupted"}
            return {"source": "/data/a.zip", "destination": "/data/x", "stage": "/data/x.bfpilot-extracting-1",
                    "state": "running" if self.starts <= self.lose else "done"}
        if path.endswith("fs/stat"):
            if self.dst:
                return {"ok": True}
            raise E.PipeError("No such file or directory")
        raise AssertionError(path)

    def delete(self, path, cancel=None, on_tick=None):
        self.deleted.append(path)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(E.time, "sleep", lambda s: None)


def test_extract_starts_again_if_bfpilot_restarts():
    bf = FakeBF(1)
    assert bf.extract("/data/a.zip", "/data/x", "", threading.Event(), lambda s: None)["state"] == "done"
    assert bf.starts == 2 and bf.deleted == ["/data/x.bfpilot-extracting-1"]


def test_extract_had_finished_when_bfpilot_restarted():
    bf = FakeBF(9, dst=True)
    assert bf.extract("/data/a.zip", "/data/x", "", threading.Event(), lambda s: None)["state"] == "done"
    assert bf.starts == 1 and not bf.deleted


def test_extract_gives_up_with_a_clear_message():
    bf = FakeBF(9)
    with pytest.raises(E.PipeError, match="se cierra cada vez"):
        bf.extract("/data/a.zip", "/data/x", "", threading.Event(), lambda s: None)
    assert bf.starts == 3


def _cache(tmp_path, *vers):
    os.makedirs(str(tmp_path / "payloads"))
    for i, v in enumerate(vers):
        p = str(tmp_path / "payloads" / ("ftpsrv-%s.elf" % v))
        with open(p, "wb") as fh:
            fh.write(make_elf(b"ftpsrv" * 200))
        os.utime(p, (1000 + i, 1000 + i))


def test_payload_uses_saved_copy_when_download_breaks(tmp_path, monkeypatch):
    _cache(tmp_path, "v1", "v2")
    monkeypatch.setattr(F, "github_release", lambda r: ("v3", [{"name": "ftpsrv.elf", "browser_download_url": "x"}]))

    def cut(*a, **k):
        raise OSError("cortado")
    monkeypatch.setattr(F, "http_get", cut)
    path, tag = F.fetch_payload("ftpsrv", str(tmp_path))
    assert tag == "v2" and path.endswith("ftpsrv-v2.elf")


def test_payload_without_copy_says_why(tmp_path, monkeypatch):
    def off(r):
        raise E.PipeError("sin conexión")
    monkeypatch.setattr(F, "github_release", off)
    with pytest.raises(E.PipeError, match="GitHub"):
        F.fetch_payload("ftpsrv", str(tmp_path))


def _status(state, pm=True, pids=(1,)):
    return {"pm": {"present": pm}, "loader": True, "items": [
        {"id": "bfpilot", "name": "BFpilot", "ok": state == "ok", "state": state, "installed": True, "slot": "s", "pids": list(pids)}]}


def test_hung_payload_restarts_itself_once(monkeypatch):
    calls = []
    monkeypatch.setitem(A.SETTINGS, "auto_payloads", True)
    monkeypatch.setattr(A, "console_status", lambda: _status("stuck"))
    monkeypatch.setattr(A, "busy_any", lambda: False)
    monkeypatch.setattr(A, "_svc_ok", lambda *a: (True, ""))
    monkeypatch.setattr(A, "notify", lambda *a, **k: None)
    monkeypatch.setattr(A, "console_fix", lambda pid, act, **k: calls.append(act) or {"up": True})
    A.STUCK.clear()
    for _ in range(8):
        A.console_auto()
    assert calls == ["restart"]
    A.STUCK.clear()
    monkeypatch.setattr(A, "busy_any", lambda: True)      # con algo en marcha no se toca
    for _ in range(8):
        A.console_auto()
    assert calls == ["restart"]


def test_failed_download_does_not_spend_tries_and_keeps_the_reason(monkeypatch):
    monkeypatch.setitem(A.SETTINGS, "auto_payloads", True)
    monkeypatch.setattr(A, "console_status", lambda: _status("off", pm=False))

    def off(*a, **k):
        raise E.PipeError("No pude consultar GitHub")
    monkeypatch.setattr(A.F, "fetch_payload", off)
    A.ELF_TRIES.clear()
    A.AUTO_TRIED.clear()
    for _ in range(4):
        A.console_auto()
    assert not A.ELF_TRIES
    A.console_auto(min_gap=120)                           # esta pasada no reintenta: el motivo sigue ahí
    assert "GitHub" in A.CONSOLE["auto"]["done"][0]["error"]
