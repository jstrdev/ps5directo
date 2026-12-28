"""Capturas: servir por trozos (adelantar un vídeo), ver mientras baja y juntar HDR + SDR."""
import io
import os
import threading
import time

import pytest


@pytest.fixture
def A(monkeypatch, tmp_path):
    import app
    monkeypatch.setattr(app, "MEDIA_DIR", str(tmp_path / "m"))
    return app


def _sirve(A, size, read, rng=None):
    h = A.Handler.__new__(A.Handler)
    h.headers = {"Range": rng} if rng else {}
    h.wfile, h.close_connection, out = io.BytesIO(), False, {}
    h.send_response = lambda c: out.update(code=c)
    h.send_header = lambda k, v: out.update({k: v})
    h.end_headers = lambda: None
    h._send_ranged(size, "video/webm", read)
    return out, h.wfile.getvalue()


@pytest.mark.parametrize("rng,code,a,b", [(None, 200, 0, 5000), ("bytes=0-", 206, 0, 5000), ("bytes=100-199", 206, 100, 200),
                                          ("bytes=-50", 206, 4950, 5000), ("bytes=4000-99999", 206, 4000, 5000)])
def test_rangos(A, rng, code, a, b):
    data = os.urandom(5000)
    out, got = _sirve(A, 5000, lambda o, n: data[o:o + n], rng)
    assert out["code"] == code and got == data[a:b] and out["Content-Length"] == str(b - a)
    if rng:
        assert out["Content-Range"] == "bytes %d-%d/5000" % (a, b - 1)


def test_rango_imposible(A):
    assert _sirve(A, 10, lambda o, n: b"", "bytes=50-")[0]["code"] == 416


def test_se_lee_mientras_baja_y_se_adelanta(A, monkeypatch):
    data = os.urandom(12 * 1024 * 1024)
    sigue = threading.Event()

    class Ftp:
        def __init__(self, cfg): pass
        def call(self, fn): return fn(self)
        @staticmethod
        def size(f, p): return len(data)
        def retrbinary(self, cmd, cb, n):
            cb(data[:n * 4])
            sigue.wait(20)
            for i in range(n * 4, len(data), n):
                cb(data[i:i + n])
    monkeypatch.setattr(A.E, "Ftp", Ftp)
    monkeypatch.setattr(A.F, "ftp_read", lambda f, p, off, n: data[off:off + n])
    p = A.MEDIA_ROOT + "/video/x.webm"
    size, read = A.media_stream(p)
    assert size == len(data) and read(0, 1000) == data[:1000]                    # ya, sin esperar al resto
    assert read(len(data) - 500, 500) == data[-500:]                             # adelantar: directo de la consola
    sigue.set()
    assert read(2 * 1024 * 1024, 1024) == data[2 * 1024 * 1024:2 * 1024 * 1024 + 1024]
    fp = A.media_cached(p)[0]
    assert open(fp, "rb").read() == data and not A.MEDIA_GET and A.media_stream(p) == (len(data), None)


def test_fallo_de_la_consola_no_deja_nada_a_medias(A, monkeypatch):
    class Ftp:
        def __init__(self, cfg): pass
        def call(self, fn): raise OSError("se cortó")
    monkeypatch.setattr(A.E, "Ftp", Ftp)
    with pytest.raises(OSError):
        A.media_cached(A.MEDIA_ROOT + "/photo/x.jpg")
    time.sleep(.05)
    assert not A.MEDIA_GET


def test_hdr_y_sdr_son_una(A, monkeypatch):
    R, t = A.MEDIA_ROOT, "NPXS40087/PPSA00001/aaa/20261221_040303_00418949"
    fs = [(R + "/photo/" + t + ".jxr", 10), (R + "/sdr/photo/" + t + ".jpg", 5), (R + "/thumbnails/video/NPXS40087/PPSA00001/b/20261220_010101_1.webm.jxr", 1),
          (R + "/video/NPXS40087/PPSA00001/b/20261220_010101_1.webm", 9), (R + "/photo/NPXS40087/PPSA00001/c/20261219_010101_1.jxr", 3)]

    class Ftp:
        def __init__(self, cfg): pass
        def call(self, fn): return fs
    monkeypatch.setattr(A.E, "Ftp", Ftp)
    it = A.media_list()
    assert [x["name"][-4:] for x in it] == [".jpg", "webm", ".jxr"]
    assert it[0]["pair"].endswith(".jxr") and it[0]["hdr"] and it[0]["size"] == 15 and it[1]["thumb"].endswith(".webm.jxr") and "pair" not in it[2]
