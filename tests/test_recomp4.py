"""Catálogo de RecompStore 4.0: portadas, consola original y listas que no son programas."""
import io
import json

import pytest


@pytest.fixture
def A(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    import app
    return app


def _lee(A, monkeypatch, cat):
    class R(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): pass
    monkeypatch.setattr(A.urllib.request, "urlopen", lambda *a, **k: R(json.dumps(cat).encode()))
    return A.recomp_decorate(A._recomp_items_now()[0])


def test_portada_y_consola(A, monkeypatch):
    it = _lee(A, monkeypatch, {"apps": [
        {"id": "a", "name": "A", "category": "games", "cover": "/media/a.jpg", "console": "x360"},
        {"id": "b", "name": "B", "category": "games", "needs": "Xbox 360 disc image (USA)", "cover": {"x": 1}},
        {"id": "c", "name": "C", "category": "games", "console": "<img>", "blurb": "Native on PS5"},
        {"id": "d", "name": "D", "category": "emulators", "blurb": "PS2 emulator"}]})
    assert [(x["cover"], x["console"]) for x in it] == [("https://recompstore.com/media/a.jpg", "x360"), ("", "x360"), ("", ""), ("", "")]


def test_colecciones_y_desarrolladores_no_son_programas(A, monkeypatch):
    it = _lee(A, monkeypatch, {"apps": [{"id": "a", "name": "A"}], "developers": [{"slug": "p", "id": "p", "name": "Pepe"}],
                               "collections": [{"id": "n64", "title": "Lo mejor", "ids": ["a"]}], "featuredV2": [{"id": "zz", "text": "t"}],
                               "listaNueva": [{"id": "n", "name": "N", "category": "apps"}]})
    assert [x["id"] for x in it] == ["a", "n"]


@pytest.mark.parametrize("t,c", [("Xbox disc image (USA)", "xbox"), ("NBA Jam Xbox Live Arcade file", ""), ("Forza (Xbox One Version)", "xone"),
                                 ("ROM: USA 1.0 (.z64, .n64)", "n64"), ("dump from your own Switch 2", "switch2"), ("Wii U copy", "wiiu"),
                                 ("Runs on PS5 with PlayStation prompts", ""), ("a PC to build it", ""), ("Game Boy Color ROM", "gbc")])
def test_consola_por_el_texto(A, t, c):
    assert A._console_of({"cat": "games", "needs": t}) == c


def test_misma_version_con_ceros(A):
    assert not A.ver_newer("1.0.0", "1.0") and not A.ver_newer("v1.0", "01.000.000") and not A.ver_newer("1.000.121", "1.0.121")
    assert A.ver_newer("1.0.1", "1.0") and A.ver_newer("2.0", "1.9.9")
