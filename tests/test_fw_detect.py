"""El firmware se pregunta a la consola solo si no lo has puesto tú, y nunca cambia el tuyo."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app as A            # noqa: E402


@pytest.fixture
def con(monkeypatch):
    v = {"ftp": "", "dm": "", "ex": ""}

    class Ftp:
        def __init__(self, cfg):
            pass

        def call(self, fn):
            if v["ftp"] is None:
                raise OSError("sin FTP")
            return v["ftp"]
    monkeypatch.setattr(A.E, "Ftp", Ftp)
    monkeypatch.setattr(A.F.Ps5Dm, "state", lambda s: {"firmware": v["dm"]})
    monkeypatch.setattr(A.F, "exporter_metrics", lambda ip, t=4: {"ps5_info": [({"firmware": v["ex"]}, 1.0)]})
    monkeypatch.setattr(A, "save_settings", lambda: None)
    monkeypatch.setattr(A, "notify", lambda *a, **k: None)
    monkeypatch.setitem(A.SETTINGS, "ps5_ip", "1.2.3.4")
    monkeypatch.setitem(A.SETTINGS, "console_fw", "")
    return v


@pytest.mark.parametrize("src,want", [({"ftp": "13.60.00"}, "13.60"), ({"ftp": None, "dm": "14.10"}, "14.10"),
                                      ({"ftp": "", "ex": "12.00"}, "12.00"), ({"dm": "0.00"}, ""), ({}, "")])
def test_sources(con, src, want):
    con.update(src)
    assert A.fw_detect(force=True) == want
    assert A.SETTINGS["console_fw"] == want


def test_never_changes_yours(con):
    A.SETTINGS["console_fw"] = "11.60"
    con["ftp"] = "13.60"
    assert A.fw_detect(force=True) == ""
    assert A.SETTINGS["console_fw"] == "11.60"
