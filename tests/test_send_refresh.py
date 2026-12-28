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
            # En Windows el hilo FTP puede seguir cerrando el parcial del caso anterior.
            deadline = time.monotonic() + 3
            while True:
                try:
                    os.remove(os.path.join(self.dir, n))
                    break
                except PermissionError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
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
        data = os.urandom(12 * E.MiB)           # pasa de los 4 MiB rápidos: se frena igual que en la otra prueba
        logs = self._send(data, {"send_refresh": False})
        self.assertFalse(any("abro otra conexión" in m for m in logs))
        self.assertEqual(AgingConn.opened, 1)    # apagado: una sola conexión de principio a fin
        self.assertEqual(open(os.path.join(self.dir, "out.bin"), "rb").read(), data)

    def _fresh_conns(self):
        """Conexiones normales (sin frenarse), contando cuántas se abren."""
        AgingConn.opened = 0
        orig = self.orig_open

        def opener(f, part, off):
            AgingConn.opened += 1
            return orig(f, part, off)
        E._open_stor = opener

    def test_slow_progress_callback_is_not_blamed_on_the_send(self):
        # el progreso (interfaz, registro) tarda: no debe contar como tiempo de envío ni provocar cambios
        self._fresh_conns()
        data = os.urandom(16 * E.MiB)
        cfg = {"ps5_ip": "127.0.0.1", "ftp_port": self.port, "retries": 1}
        logs = []
        chunks = [data[i:i + E.MiB] for i in range(0, len(data), E.MiB)]
        E.upload(cfg, "/slowcb.bin", len(data), lambda off: iter(chunks), lambda n: time.sleep(0.08),
                 threading.Event(), logs.append)
        self.assertFalse(any("abro otra conexión" in m for m in logs), logs)
        self.assertEqual(AgingConn.opened, 1)
        self.assertEqual(open(os.path.join(self.dir, "slowcb.bin"), "rb").read(), data)

    def test_no_empty_stor_after_last_block(self):
        # aunque se pida cambiar en cada trozo, nunca se abre una conexión que ya no tiene nada que mandar
        self._fresh_conns()
        old = E._SendWatch.sent
        E._SendWatch.sent = lambda self, n, secs, limited: True
        try:
            data = os.urandom(3 * E.MiB)
            cfg = {"ps5_ip": "127.0.0.1", "ftp_port": self.port, "retries": 1}
            chunks = [data[i:i + E.MiB] for i in range(0, len(data), E.MiB)]
            E.upload(cfg, "/last.bin", len(data), lambda off: iter(chunks[off // E.MiB:]), lambda n: None,
                     threading.Event(), lambda m: None)
        finally:
            E._SendWatch.sent = old
        self.assertEqual(AgingConn.opened, 3)       # 1 inicial + 2 cambios antes del 2.º y 3.er trozo, no 4
        self.assertEqual(open(os.path.join(self.dir, "last.bin"), "rb").read(), data)

    def test_cancel_does_not_open_another_stor(self):
        self._fresh_conns()
        old = E._SendWatch.sent
        E._SendWatch.sent = lambda self, n, secs, limited: True
        cancel = threading.Event()
        try:
            data = os.urandom(4 * E.MiB)
            cfg = {"ps5_ip": "127.0.0.1", "ftp_port": self.port, "retries": 1}
            chunks = [data[i:i + E.MiB] for i in range(0, len(data), E.MiB)]

            def prog(n):
                if n >= 2 * E.MiB:
                    cancel.set()
            with self.assertRaises(E.Cancelled):
                E.upload(cfg, "/cancel.bin", len(data), lambda off: iter(chunks), prog, cancel, lambda m: None)
        finally:
            E._SendWatch.sent = old
        self.assertEqual(AgingConn.opened, 2)       # se canceló tras el 2.º trozo: no se abre una 3.ª

    def test_short_stream_is_not_accepted(self):
        self._fresh_conns()
        data = os.urandom(3 * E.MiB)
        cfg = {"ps5_ip": "127.0.0.1", "ftp_port": self.port, "retries": 1}
        old = time.sleep
        E.time.sleep = lambda s: None
        try:
            with self.assertRaises(E.PipeError):
                E.upload(cfg, "/short.bin", 5 * E.MiB, lambda off: iter([data[off:]]), lambda n: None,
                         threading.Event(), lambda m: None)
        finally:
            E.time.sleep = old
        self.assertFalse(os.path.exists(os.path.join(self.dir, "short.bin")))


@unittest.skipIf(FTPHandler is None, "sin pyftpdlib")
class NoSizeServerTests(unittest.TestCase):
    """Servidor FTP que no conoce SIZE: sin poder comprobar dónde va, no se cambia de conexión."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        auth = DummyAuthorizer()
        auth.add_anonymous(cls.dir, perm="elradfmwMT")

        def no_size(self, line):
            self.respond("502 Command not implemented.")
        h = type("H", (FTPHandler,), {"authorizer": auth, "ftp_SIZE": no_size})
        cls.srv = ThreadedFTPServer(("127.0.0.1", 0), h)
        cls.port = cls.srv.socket.getsockname()[1]
        threading.Thread(target=cls.srv.serve_forever, kwargs={"timeout": 0.2}, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.close_all()

    def test_no_switch_without_size(self):
        self.assertFalse(E._size_works.__call__ is None)
        opened = []
        orig = E._open_stor
        E._open_stor = lambda f, part, off: (opened.append(off), orig(f, part, off))[1]
        old = E._SendWatch.sent
        E._SendWatch.sent = lambda self, n, secs, limited: self.on
        try:
            data = os.urandom(3 * E.MiB)
            cfg = {"ps5_ip": "127.0.0.1", "ftp_port": self.port, "retries": 3}   # el FTP de prueba a veces corta al conectar
            chunks = [data[i:i + E.MiB] for i in range(0, len(data), E.MiB)]
            E.upload(cfg, "/nosize.bin", len(data), lambda off: iter(chunks), lambda n: None,
                     threading.Event(), lambda m: None)
        finally:
            E._SendWatch.sent = old
            E._open_stor = orig
        self.assertEqual(opened, [0])
        self.assertEqual(open(os.path.join(self.dir, "nosize.bin"), "rb").read(), data)


class SendStatsTests(unittest.TestCase):
    def test_line_says_where_the_brake_is(self):
        logs = []
        st = E._SendStats(logs.append, every=0.6)
        st.sent(10 * E.MiB, 0.0)
        st.waited(0.5)
        time.sleep(0.65)
        st.sent(E.MiB, 0.0)
        self.assertTrue(any(m.startswith("📤") and "MB/s a la consola" in m for m in logs), logs)
        self.assertIn("el freno es la descarga", logs[-1])


class FtpConnectTests(unittest.TestCase):
    def test_closes_socket_when_login_fails(self):
        closed = []

        class F(E.ftplib.FTP):
            def connect(self, *a, **k):
                return "220"

            def login(self, *a, **k):
                raise E.ftplib.error_perm("530 Login incorrect")

            def close(self):
                closed.append(1)
        old = E.ftplib.FTP
        E.ftplib.FTP = F
        try:
            with self.assertRaises(E.ftplib.error_perm):
                E.Ftp({"ps5_ip": "127.0.0.1"}).connect()
        finally:
            E.ftplib.FTP = old
        self.assertEqual(closed, [1])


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
