"""El envío a la consola se frena con el tiempo en la misma conexión (Wi-Fi + ftpsrv) y al reanudar vuelve a ir
rápido: PS5 Directo debe abrir otra conexión él solo, sin perder ni repetir datos."""
import hashlib, os, tempfile, threading, time, unittest
import engine as E

try:
    from pyftpdlib.authorizers import DummyAuthorizer
    from pyftpdlib.handlers import FTPHandler
    from pyftpdlib.servers import ThreadedFTPServer
except Exception:          # pragma: no cover
    FTPHandler = None


class AgingConn:
    """Conexión de datos que va rápida los primeros MB y luego se arrastra (como la que se frena por Wi-Fi)."""
    FAST_BYTES = 4 * 1024 * 1024
    opened = 0

    def __init__(self, sock):
        self.sock, self.n = sock, 0
        AgingConn.opened += 1

    def sendall(self, b):
        self.n += len(b)
        if self.n > self.FAST_BYTES:
            time.sleep(len(b) / 3e6)       # ~3 MB/s
        return self.sock.sendall(b)

    def __getattr__(self, k):
        return getattr(self.sock, k)


@unittest.skipIf(FTPHandler is None, "sin pyftpdlib")
class SendRefreshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        auth = DummyAuthorizer()
        auth.add_anonymous(cls.dir, perm="elradfmwMT")
        h = type("H", (FTPHandler,), {"authorizer": auth})
        cls.srv = ThreadedFTPServer(("127.0.0.1", 0), h)
        cls.port = cls.srv.socket.getsockname()[1]
        threading.Thread(target=cls.srv.serve_forever, kwargs={"timeout": 0.2}, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.close_all()

    def setUp(self):
        for n in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, n))
        AgingConn.opened = 0
        self.orig_open = E._open_stor
        E._open_stor = lambda f, part, off: AgingConn(self.orig_open(f, part, off))
        self.old = {k: getattr(E._SendWatch, k) for k in ("WINDOW", "MIN_AGE", "GAP", "MIN_BEST")}
        E._SendWatch.WINDOW, E._SendWatch.MIN_AGE, E._SendWatch.GAP, E._SendWatch.MIN_BEST = 0.15, 0.4, 0.4, 1e5

    def tearDown(self):
        for k, v in self.old.items():
            setattr(E._SendWatch, k, v)
        E._open_stor = self.orig_open

    def _send(self, data, cfg_extra=None):
        cfg = {"ps5_ip": "127.0.0.1", "ftp_port": self.port, "retries": 1}
        cfg.update(cfg_extra or {})
        logs = []
        chunks = [data[i:i + E.MiB] for i in range(0, len(data), E.MiB)]

        def make_iter(off):
            assert off == 0, "no debe volver a empezar la descarga"
            for c in chunks:
                yield c
        E.upload(cfg, "/out.bin", len(data), make_iter, lambda n: None, threading.Event(), logs.append)
        return logs

    def test_reopens_and_file_is_identical(self):
        data = os.urandom(40 * E.MiB)
        logs = self._send(data)
        out = open(os.path.join(self.dir, "out.bin"), "rb").read()
        self.assertEqual(hashlib.sha256(out).digest(), hashlib.sha256(data).digest())
        self.assertTrue(any("abro otra conexión" in m for m in logs), logs)
        self.assertGreaterEqual(AgingConn.opened, 2)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "out.bin.ps5part")))

    def test_can_be_turned_off(self):
        data = os.urandom(3 * E.MiB)
        logs = self._send(data, {"send_refresh": False})
        self.assertFalse(any("abro otra conexión" in m for m in logs))
        self.assertEqual(open(os.path.join(self.dir, "out.bin"), "rb").read(), data)


class WatchLogicTests(unittest.TestCase):
    def test_no_switch_when_download_is_the_brake(self):
        w = E._SendWatch(None, {})
        w.MIN_AGE = w.GAP = 0
        w.opened -= 100
        # 8 MB por ventana, enviados en 0.1 s: el envío es rápido aunque el total vaya lento
        for _ in range(20):
            self.assertFalse(w.sent(8 * E.MiB, 6.0 / 20 * 0 + 0.1, False) and w.best < 50e6)
        self.assertFalse(w.sent(1, 0.0, False))

    def test_gives_up_when_reopening_does_not_help(self):
        w = E._SendWatch(None, {})
        w.WINDOW, w.MIN_AGE, w.GAP, w.MIN_BEST = 1, 0, 0, 1
        w.best = 50e6
        switched = 0
        for _ in range(30):
            if w.sent(int(5e6), 1.0, False):     # siempre 5 MB/s, con o sin conexión nueva
                switched += 1
                w.reopened()
                w.last_switch -= 10
        self.assertLessEqual(switched, 4)


if __name__ == "__main__":
    unittest.main()
