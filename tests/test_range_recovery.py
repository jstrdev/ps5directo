"""Pruebas HTTP locales del envío por rangos. Cada socket envejece por separado."""
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import threading
import time

import engine as E

CHUNK = 8 * E.MiB
BLOCK = bytes(E.MiB)


@contextmanager
def range_server(cut=False):
    connections = Counter()
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_GET(self):
            first, last = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers["Range"]).groups())
            with lock:
                connections[self.client_address] += 1
                request = connections[self.client_address]
                first_request = sum(connections.values()) == 1
            self.send_response(206)
            self.send_header("Content-Length", str(last - first + 1))
            self.send_header("Content-Range", f"bytes {first}-{last}/*")
            self.end_headers()
            try:
                for _ in range((last - first + 1) // E.MiB):
                    if cut or request > 2:
                        time.sleep(.02)
                    self.wfile.write(BLOCK)
                    if cut and first_request:
                        self.close_connection = True
                        break
            except OSError:
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .025})
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/file", connections
        finally:
            server.shutdown()
            worker.join()


def test_keepalive_recovers_from_aging_without_pause(monkeypatch):
    monkeypatch.setattr(E._KeepAlive, "usable", lambda url: True)
    for renew in (False, True):
        with range_server() as (url, connections), monkeypatch.context() as patch:
            if not renew:
                patch.setattr(E._KeepAlive, "range_degraded", lambda *args: False)
            rates = []
            logs = []
            started = time.monotonic()
            for data in E._ranged(url, 0, 8 * CHUNK, {"streams": 1, "_log": logs.append},
                                  threading.Event(), lambda n: None):
                elapsed = time.monotonic() - started
                rates.append(len(data) / elapsed / 1e6)
                assert data == BLOCK * 8
                started = time.monotonic()
            print("reapertura", renew, "MB/s por rango", [round(x) for x in rates])
            assert len(rates) == 8
            if renew:
                assert len(connections) > 1
                assert any("HTTP renovada" in msg for msg in logs)
                assert max(rates[4:]) > 2 * min(rates[2:4])
            else:
                assert len(connections) == 1
                assert max(rates[4:]) < .6 * max(rates[:2])


def test_limited_host_recovers_after_short_response(monkeypatch):
    monkeypatch.setattr(E._KeepAlive, "usable", lambda url: True)
    monkeypatch.setattr(E, "host_conn_cap", lambda url: 2)
    monkeypatch.setattr(E, "RAMP_MAX", 3)
    monkeypatch.setattr(E, "_RANGE_RAMP_RECOVERY", .05)
    with range_server(cut=True) as (url, connections):
        logs = []
        chunks = list(E._ranged(url, 0, 8 * CHUNK, {"streams": 2, "_log": logs.append},
                                threading.Event(), lambda n: None))
        assert len(chunks) == 8 and all(data == BLOCK * 8 for data in chunks)
        assert any("corte" in msg and "1 conexiones" in msg for msg in logs)
        assert "El alojamiento aguanta 3 conexiones" in logs
