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


def test_hdr_to_mp4_keeps_black_black(tmp_path, monkeypatch):
    """Un clip HDR convertido: lo casi negro queda en negro, el blanco sigue blanco y los colores no se cambian de sitio."""
    import shutil
    import subprocess
    import pytest
    import app as A
    monkeypatch.setattr(A, "DATA_DIR", str(tmp_path))
    ff = shutil.which("ffmpeg")
    if not ff or "zscale" not in subprocess.run([ff, "-hide_banner", "-filters"], capture_output=True, text=True).stdout:
        pytest.skip("sin FFmpeg con zscale")

    def tone(r, g, b, hdr="pq"):                      # señal PQ de 0 a 1 en cada color
        src, out = str(tmp_path / "s.mkv"), str(tmp_path / "o.mp4")
        px = b"".join(int(v * 65535).to_bytes(2, "little") for v in (r, g, b)) * (64 * 64)
        subprocess.run([ff, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb48le", "-s", "64x64", "-i", "-", "-vf",
                        "zscale=min=gbr:pin=2020:tin=smpte2084:p=2020:t=smpte2084:m=2020_ncl:r=tv,format=yuv420p10le", "-c:v", "ffv1",
                        "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc", src], input=px, check=True)
        A._ff_convert(ff, src, out, 1, hdr, 64, False, True)
        raw = subprocess.run([ff, "-v", "error", "-i", out, "-vf", "scale=in_color_matrix=bt709", "-frames:v", "1", "-f", "rawvideo",
                              "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
        return tuple(raw[6240:6243])
    assert max(tone(.10, .10, .10)) <= 6                 # ~0,2 nits: antes salía en 14 (gris)
    assert min(tone(.58, .58, .58)) >= 210               # 203 nits: el blanco normal
    r, g, b = tone(.5, .45, .40)
    assert r > g > b
    assert max(tone(.10, .10, .10, True)) <= 6           # sin la tabla de colores (otro tipo de HDR), lo mismo
    x, y = tone(.45, .4, .35), tone(.45, .4, .35, True)
    assert all(abs(a - b) <= 5 for a, b in zip(x, y)), (x, y)


def test_hdr_mp4_without_recompressing(tmp_path):
    """«MP4 con HDR»: el vídeo es exactamente el mismo, bit a bit, y sigue marcado como HDR."""
    import shutil
    import subprocess
    import app as A
    ff = shutil.which("ffmpeg")
    if not ff or "libvpx-vp9" not in subprocess.run([ff, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout:
        pytest.skip("sin FFmpeg con VP9")
    src, out = str(tmp_path / "s.webm"), str(tmp_path / "o.mp4")
    subprocess.run([ff, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=1", "-f", "lavfi", "-i", "sine=d=1", "-vf",
                    "format=yuv420p10le,setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc:range=tv",
                    "-c:v", "libvpx-vp9", "-profile:v", "2", "-cpu-used", "8", "-color_primaries", "bt2020", "-color_trc", "smpte2084",
                    "-colorspace", "bt2020nc", "-c:a", "libopus", src], check=True)
    A._ff_keep(ff, src, out, 1, True)
    md5 = lambda p: subprocess.run([ff, "-v", "error", "-i", p, "-map", "0:v", "-f", "framemd5", "-"], capture_output=True, text=True).stdout    # noqa: E731
    frames = lambda p: [x.split(",")[-1] for x in md5(p).splitlines() if x[:1] == "0"]      # noqa: E731
    assert frames(src) == frames(out) and len(frames(out)) == 30
    assert A._ff_probe(ff, out)[1] == "pq"


def test_saved_list_only_for_this_console(A, monkeypatch, tmp_path):
    """La galería enseña al momento la lista de la última vez, pero nunca la de otra consola; y no entra en los temporales."""
    monkeypatch.setattr(A, "MEDIA_LIST_FILE", str(tmp_path / "l.json"))
    cfg, seen = {"ps5_ip": "10.0.0.5"}, []
    monkeypatch.setattr(A, "cfg_snapshot", lambda: cfg)
    tree = {A.MEDIA_ROOT: [("video", {"type": "dir"}), ("content_tmp", {"type": "dir"})],
            A.MEDIA_ROOT + "/video": [("20261220_010101_1.webm", {"type": "file", "size": 9})]}

    class Ftp:
        def __init__(self, c): pass
        def call(self, fn): return fn(self)
    monkeypatch.setattr(A.E, "Ftp", Ftp)
    monkeypatch.setattr(A.E, "ftp_listdir", lambda f, d: seen.append(d) or tree[d])
    assert A.media_saved() == []
    items = A.media_list()
    assert len(items) == 1 and not [d for d in seen if "content_tmp" in d]
    assert A.media_saved() == items
    cfg["ps5_ip"] = "10.0.0.6"
    assert A.media_saved() == []
