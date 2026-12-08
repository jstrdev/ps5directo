"""Un servidor que solo admite N conexiones a la vez (responde 429 al resto) no debe frenar la descarga:
la conexión rechazada suelta su hueco y se baja enseguida al número que el servidor acepta."""
import http.server
import os
import socketserver
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import engine as E

SIZE = 192 * 1024 * 1024
DATA = bytes(range(256)) * (SIZE // 256)


class _Srv:
    max_conc = 2
    conc = 0
    e429 = 0
    lock = threading.Lock()


class _H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        with _Srv.lock:
            if _Srv.conc >= _Srv.max_conc:
                _Srv.e429 += 1
                self.send_response(429)
                self.send_header("Content-Length", "0")
                self.send_header("Retry-After", "1")
                self.end_headers()
                return
            _Srv.conc += 1
        try:
            a, b = self.headers["Range"].split("=")[1].split("-")
            a, b = int(a), min(int(b), SIZE - 1)
            self.send_response(206)
            self.send_header("Content-Length", str(b - a + 1))
            self.send_header("Content-Range", "bytes %d-%d/%d" % (a, b, SIZE))
            self.end_headers()
            self.wfile.write(DATA[a:b + 1])
        except Exception:
            pass
        finally:
            with _Srv.lock:
                _Srv.conc -= 1

    def log_message(self, *a):
        pass


class _TS(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class ConnLimitTests(unittest.TestCase):
    def test_server_with_two_connections_is_not_slow(self):
        srv = _TS(("127.0.0.1", 0), _H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = "http://127.0.0.1:%d/juego.pkg" % srv.server_address[1]
            cfg = {"streams": 8, "chunk_mb": 8, "buffer_mb": 64}
            t0 = time.time()
            got = b"".join(E._ranged(url, 0, SIZE, cfg, threading.Event(), lambda n: None))
            dt = time.time() - t0
            self.assertEqual(got, DATA)
            # antes: cada conexión rechazada seguía reintentando su trozo y se quitaba una conexión cada 10 s
            # (unos 60 s para 192 MB en local). Ahora se ajusta enseguida.
            self.assertLess(dt, 25, "tardó %.1f s con %d rechazos" % (dt, _Srv.e429))
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
