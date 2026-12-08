"""Regresiones de carga de Descubrir y portadas. Sin red pública ni consola."""
from concurrent.futures import ThreadPoolExecutor
import io
import threading
import time
from unittest.mock import patch

import app as A


def test_preview_does_not_wait_for_refresh():
    entered, release = threading.Event(), threading.Event()

    def slow():
        entered.set()
        release.wait(10)

    with patch.object(A, "catalog_remote"), patch.object(A, "save_settings"), \
         patch.object(A, "escena"), patch.object(A, "recomp_fetch", slow), \
         patch.object(A, "cfg_snapshot", return_value={"ps5_ip": ""}), \
         patch.object(A, "_port_open", return_value=False), ThreadPoolExecutor(1) as pool:
        pending = pool.submit(A.rec_list)
        try:
            assert entered.wait(2)
            assert A.rec_list(preview=True)["items"]
            assert not pending.done()
        finally:
            release.set()
        assert pending.result()["items"]


def test_art_retry_and_cache(tmp_path):
    url = "https://raw.githubusercontent.com/example/art.png"
    png = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + bytes(16)
    class Response(io.BytesIO):
        headers = {"Content-Type": "image/png"}

    calls = []
    def fetch(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError()
        time.sleep(.02)
        return Response(png)

    with patch.object(A, "ART_DIR", str(tmp_path)), patch.object(A.urllib.request, "urlopen", fetch):
        assert A.art_get(url, quick=True) is None
        with ThreadPoolExecutor(8) as pool:
            assert all(x == (png, "image/png") for x in pool.map(A.art_get, [url] * 8))
        assert A.art_get(url)[0] == png
        assert len(calls) == 2
        assert not A._FLIGHTS


def test_cover_deduplicates(tmp_path):
    data = b"\x89PNG" + bytes(16)
    class FTP:
        def call(self, fn):
            time.sleep(.02)
            return data

    cfg = {"ps5_ip": "A"}
    with patch.object(A, "COVER_DIR", str(tmp_path)), patch.object(A, "cfg_snapshot", lambda: dict(cfg)), \
         patch.object(A, "lib_load", return_value={"entries": {}}), patch.object(A.E, "Ftp", return_value=FTP()) as ftp:
        with ThreadPoolExecutor(8) as pool:
            assert list(pool.map(A.cover_png, ["/data/title"] * 8)) == [data] * 8
        assert A.cover_png("/data/title") == data and ftp.call_count == 1


def test_expired_image_survives_invalid_response(tmp_path):
    import os
    import hashlib
    url = "https://raw.githubusercontent.com/example/title.webp"
    image = b"RIFF" + bytes(4) + b"WEBP" + bytes(8)
    key = hashlib.sha1(url.encode()).hexdigest()
    (tmp_path / key).write_bytes(image)
    (tmp_path / (key + ".t")).write_text("image/webp", encoding="utf8")
    os.utime(tmp_path / key, (1, 1))

    class Bad(io.BytesIO):
        headers = {"Content-Type": "image/webp"}

    with patch.object(A, "ART_DIR", str(tmp_path)), \
         patch.object(A.urllib.request, "urlopen", return_value=Bad(b"RIFFxxxxWAVE")):
        assert A.art_get(url) == (image, "image/webp")
        assert (tmp_path / key).read_bytes() == image


def test_offline_discover_keeps_known_installations_without_reconnecting():
    app = next(c for c in A.F.CATALOG if c.get("kind") == "app")
    cached = dict(t=time.time(), have={app["tid"]}, console=("offline", 2121, None))
    with patch.object(A, "REC_HAVE", cached), patch.object(A, "cfg_snapshot", return_value=dict(ps5_ip="offline", ftp_port=2121)), \
         patch.object(A, "_port_open", return_value=False), patch.object(A.E, "Ftp") as ftp, \
         patch.object(A, "catalog_remote"), patch.object(A, "escena"), patch.object(A, "save_settings"), \
         patch.object(A, "recomp_fetch"), patch.object(A, "rec_latest", return_value=""):
        items = A.rec_list()["items"]
        assert next(c for c in items if c["id"] == app["id"])["installed"] is True
        ftp.assert_not_called()


def test_art_skips_three_timeouts_and_resets_after_success(tmp_path):
    from unittest.mock import Mock
    origin = "https://recompstore.com"
    png = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + bytes(16)
    fetch = Mock(side_effect=[TimeoutError(), TimeoutError(), io.BytesIO(png),
                              TimeoutError(), TimeoutError(), TimeoutError(), io.BytesIO(png)])
    with patch.object(A, "ART_DIR", str(tmp_path)), patch.object(A, "_ART_ORIGINS", {}), \
         patch.object(A.urllib.request, "urlopen", fetch), patch.object(A.time, "monotonic", return_value=100) as clock:
        for i in range(6):
            result = A.art_get(f"{origin}/{i}", quick=True)
            assert bool(result) == (i == 2)
        assert A.art_get(f"{origin}/blocked") is None
        assert fetch.call_count == 6
        clock.return_value = 221
        assert A.art_get(f"{origin}/recovered") == (png, "image/png")
        assert not A._ART_ORIGINS


def test_art_prefetch_reserves_slots_for_visible_images(tmp_path):
    entered, release = threading.Event(), threading.Event()
    lock = threading.Lock()
    precaching = []
    jpeg = b"\xff\xd8\xff" + bytes(16)

    def fetch(request, **kwargs):
        if "/warm/" in request.full_url:
            with lock:
                precaching.append(1)
                if len(precaching) == 2:
                    entered.set()
            release.wait(5)
        return io.BytesIO(jpeg)

    with patch.object(A, "ART_DIR", str(tmp_path)), patch.object(A.urllib.request, "urlopen", fetch), \
         ThreadPoolExecutor(12) as pool:
        host = "https://recompstore.com"
        warm = [pool.submit(A.art_get, f"{host}/warm/{i}", True) for i in range(8)]
        try:
            assert entered.wait(2)
            assert pool.submit(A.art_get, host + "/visible").result(timeout=2) == (jpeg, "image/jpeg")
            assert len(precaching) == 2
        finally:
            release.set()
        for request in warm:
            request.result()


def test_art_detects_png_and_jpeg_when_headers_are_swapped(tmp_path):
    png = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + bytes(16)
    jpeg = b"\xff\xd8\xff" + bytes(16)

    def fetch(request, **kwargs):
        data, mime = (png, "image/jpeg") if request.full_url.endswith("/png") else (jpeg, "image/png")
        response = io.BytesIO(data)
        response.headers = {"Content-Type": mime}
        return response

    with patch.object(A, "ART_DIR", str(tmp_path)), patch.object(A.urllib.request, "urlopen", side_effect=fetch) as net:
        for _ in range(2):
            assert A.art_get("https://recompstore.com/png") == (png, "image/png")
            assert A.art_get("https://recompstore.com/jpeg") == (jpeg, "image/jpeg")
        assert net.call_count == 2


def test_art_never_holds_the_browser(tmp_path):
    """Una web que tarda no deja la petición del navegador colgada: contesta «aún no» y sigue bajando por detrás."""
    png = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + bytes(20)
    url = "https://raw.githubusercontent.com/example/slow.png"

    class Response:
        def __init__(self, body):
            self.body = body
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self, n=-1):
            return self.body

    def slow(req, timeout=None):
        time.sleep(1.0)
        return Response(png)

    with patch.object(A, "ART_DIR", str(tmp_path)), patch.object(A.urllib.request, "urlopen", slow):
        t0 = time.time()
        assert A.art_get(url, wait=0.2) == A.ART_PENDING
        assert time.time() - t0 < 0.6
        time.sleep(1.2)
        assert A.art_get(url, wait=0.2) == (png, "image/png")      # ya bajada y en caché


def test_visible_image_jumps_the_prefetch_queue(tmp_path):
    png = b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + bytes(20)
    import threading
    gate = threading.Event()

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self, n=-1):
            return png

    def fetch(req, timeout=None):
        if "/pre" in req.full_url:
            gate.wait(5)
        return Response()

    with patch.object(A, "ART_DIR", str(tmp_path)), patch.object(A.urllib.request, "urlopen", fetch):
        base = "https://raw.githubusercontent.com/example/"
        for i in range(6):
            A._art_job(base + "pre%d.png" % i, True)          # la precarga, atascada
        A._art_job(base + "seen.png", True)                   # en cola de precarga, sin empezar
        t0 = time.time()
        assert A.art_get(base + "seen.png", wait=2) == (png, "image/png")
        assert time.time() - t0 < 1.5
        gate.set()
