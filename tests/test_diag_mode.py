"""Modo diagnóstico: graba el envío segundo a segundo y el informe dice dónde está el freno."""
import os, tempfile, threading, time, unittest
import engine as E

try:
    from pyftpdlib.authorizers import DummyAuthorizer
    from pyftpdlib.handlers import FTPHandler
    from pyftpdlib.servers import ThreadedFTPServer
except Exception:          # pragma: no cover
    FTPHandler = None


def _rows(n, send, wait=0, busy=100, ping=5, **kw):
    out = []
    for i in range(n):
        r = {"t_s": i + 1, "send_mb_s": send(i) if callable(send) else send, "dl_mb_s": 40,
             "send_wait_pct": wait(i) if callable(wait) else wait, "send_busy_pct": busy(i) if callable(busy) else busy,
             "ping_ms": ping(i) if callable(ping) else ping}
        for k, v in kw.items():
            r[k] = v(i) if callable(v) else v
        out.append(r)
    return out


class ReportTests(unittest.TestCase):
    def test_no_drop(self):
        txt = E.diag_report(_rows(40, 50), [], {"inicio": "x"})
        self.assertIn("BAJADAS DE VELOCIDAD (0)", txt)

    def test_waiting_for_download(self):
        rows = _rows(60, lambda i: 8 if 20 <= i < 50 else 50, wait=lambda i: 80 if 20 <= i < 50 else 2,
                     busy=lambda i: 15 if 20 <= i < 50 else 90, conn_ceiling=16)
        txt = E.diag_report(rows, [], {"inicio": "x"})
        self.assertIn("DESCARGA", txt)
        self.assertNotIn("WI-FI", txt)

    def test_host_limits_connections(self):
        rows = _rows(60, lambda i: 8 if i >= 15 else 50, wait=lambda i: 85 if i >= 15 else 2,
                     busy=lambda i: 10 if i >= 15 else 90, conn_ceiling=2, conn_allowed=2)
        self.assertIn("LIMITA las conexiones", E.diag_report(rows, [], {"inicio": "x"}))

    def test_ping_spike_is_bufferbloat(self):
        rows = _rows(60, lambda i: 8 if 20 <= i < 50 else 50, busy=95, ping=lambda i: 180 if 20 <= i < 50 else 4)
        txt = E.diag_report(rows, [], {"inicio": "x"})
        self.assertIn("la RED al enviar", txt)

    def test_wifi_drop(self):
        rows = _rows(60, lambda i: 8 if 20 <= i < 50 else 50, busy=95, wifi_signal_pct=lambda i: 35 if 20 <= i < 50 else 85,
                     wifi_tx_mbps=lambda i: 200 if 20 <= i < 50 else 1200)
        self.assertIn("WI-FI", E.diag_report(rows, [], {"inicio": "x"}))

    def test_console_when_nothing_else_moves(self):
        rows = _rows(60, lambda i: 8 if 20 <= i < 50 else 50, busy=95, ping=4, wifi_signal_pct=85, wifi_tx_mbps=1200,
                     tcp_rtt_ms=5, tcp_retrans_bytes=0, tcp_timeouts=0, cpu_pct=20)
        self.assertIn("CONSOLA", E.diag_report(rows, [], {"inicio": "x"}))

    def test_full_window_with_sparse_loss_and_counter_reset(self):
        rows = _rows(120, 9, tcp_sndwnd=480000, tcp_cwnd=524288, tcp_inflight=468000,
                     tcp_timeouts=lambda i: int(10 <= i < 60),
                     tcp_retrans_bytes=lambda i: (i % 60) * 1460)
        report = E.diag_report(rows, [], {})
        self.assertIn("ventana anunciada por la PS5", report)
        self.assertNotIn("PÉRDIDAS", report)

    def test_congestion_window_smaller_than_receive_window(self):
        rows = _rows(120, 9, tcp_sndwnd=480000, tcp_cwnd=450000, tcp_inflight=450000)
        self.assertNotIn("ventana anunciada por la PS5", E.diag_report(rows, [], {}))

    def test_losses(self):
        rows = _rows(60, lambda i: 8 if 20 <= i < 50 else 50, busy=95, ping=4,
                     tcp_retrans_bytes=lambda i: 0 if i < 20 else (i - 20) * 500000, tcp_timeouts=0, cpu_pct=20)
        self.assertIn("PÉRDIDAS", E.diag_report(rows, [], {"inicio": "x"}))


@unittest.skipIf(FTPHandler is None, "sin pyftpdlib")
class RecordingTests(unittest.TestCase):
    def test_records_a_real_send_and_writes_report(self):
        d, out = tempfile.mkdtemp(), tempfile.mkdtemp()
        auth = DummyAuthorizer()
        auth.add_anonymous(d, perm="elradfmwMT")
        srv = ThreadedFTPServer(("127.0.0.1", 0), type("H", (FTPHandler,), {"authorizer": auth}))
        port = srv.socket.getsockname()[1]
        threading.Thread(target=srv.serve_forever, kwargs={"timeout": 0.2}, daemon=True).start()
        old = (E.DIAG_DIR, E.REC.tick, E._REC_IDLE)
        E.DIAG_DIR, E.REC.tick, E._REC_IDLE = out, 0.1, 1.0
        orig = E._SendStats.sent

        def slow(self, n, secs):                     # envío lento, para tener segundos que grabar
            time.sleep(0.02)
            return orig(self, n, secs)
        E._SendStats.sent = slow
        logs = []
        try:
            data = os.urandom(8 * E.MiB)
            chunks = [data[i:i + E.MiB] for i in range(0, len(data), E.MiB)]
            cfg = {"ps5_ip": "127.0.0.1", "ftp_port": port, "retries": 1, "diag_mode": True, "_log": logs.append}
            E.upload(cfg, "/diag.bin", len(data), lambda off: iter(chunks[off // E.MiB:]), lambda n: None,
                     threading.Event(), logs.append)
            for _ in range(60):
                time.sleep(0.2)
                if any(f.endswith("-informe.txt") for f in os.listdir(out)):
                    break
            files = os.listdir(out)
            self.assertTrue(any(f.endswith(".csv") for f in files), files)
            rep = [f for f in files if f.endswith("-informe.txt")]
            self.assertTrue(rep, files)
            text = open(os.path.join(out, rep[0]), encoding="utf-8").read()
            self.assertIn("INFORME DE DIAGNÓSTICO", text)
            self.assertIn("Envío a la consola", text)
            self.assertNotIn("diag.bin", text)         # no guarda nombres de archivo
            csv = open(os.path.join(out, [f for f in files if f.endswith(".csv")][0]), encoding="utf-8").read()
            self.assertTrue(csv.startswith("t_s,dl_mb_s,send_mb_s"))
        finally:
            E._SendStats.sent = orig
            E.DIAG_DIR, E.REC.tick, E._REC_IDLE = old
            srv.close_all()

    def test_off_by_default_writes_nothing(self):
        out = tempfile.mkdtemp()
        old = E.DIAG_DIR
        E.DIAG_DIR = out
        try:
            self.assertFalse(E.REC.arm({"ps5_ip": "x"}))
            self.assertEqual(os.listdir(out), [])
        finally:
            E.DIAG_DIR = old

def test_marks_are_matched_to_job_across_captures(monkeypatch, tmp_path):
    rec = E._Recorder()
    monkeypatch.setattr(E, "DIAG_DIR", str(tmp_path))
    monkeypatch.setattr(rec, "_run", lambda: None)
    a = {"diag_mode": True, "_diag_job": "11111111"}
    b = {"diag_mode": True, "_diag_job": "22222222"}
    assert rec.arm(a)
    rec.mark(a["_diag_job"], "Pausar")
    rec.ftp_reopened(a["_diag_job"], 1234)
    rec.rows = _rows(3, 10)
    path_a = rec.report_path
    rec._finish()
    rec.mark(a["_diag_job"], "Reanudar")
    assert not rec.arm({**a, "diag_mode": False})
    assert rec.arm(b)
    assert rec.events == []
    rec._finish()
    assert rec.arm(a)
    assert rec.report_path != path_a
    rec.rows = _rows(3, 10)
    path_resumed = rec.report_path
    rec._finish()
    with open(path_a, encoding="utf-8") as f:
        report = f.read()
    assert "Pausar · trabajo 11111111" in report
    assert "reapertura FTP confirmada · trabajo 11111111 · byte 1234" in report
    with open(path_resumed, encoding="utf-8") as f:
        assert "Reanudar · trabajo 11111111" in f.read()

def test_desktop_pause_and_retry_record_only_when_enabled(monkeypatch):
    import json
    from urllib.request import Request, urlopen

    import app

    job = {"id": "0123abcd", "status": "enviando"}
    marks = []
    monkeypatch.setattr(app, "JOBS", [job])
    monkeypatch.setattr(app, "CANCELS", {})
    monkeypatch.setattr(app, "save_jobs", lambda: None)
    monkeypatch.setattr(E.REC, "mark", lambda job_id, action: marks.append((job_id, action)))
    route = f"/api/job/{job['id']}"
    with app.Server(("127.0.0.1", 0), app.Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def action(name):
                req = Request(f"http://127.0.0.1:{server.server_port}{route}/{name}", data=b"{}",
                              headers={"X-Token": app.TOKEN, "Content-Type": "application/json"})
                with urlopen(req, timeout=3) as response:
                    assert json.load(response)["ok"]
            monkeypatch.setitem(app.SETTINGS, "diag_mode", False)
            action("pause")
            assert app.CANCELS[job["id"]].is_set()
            assert marks == []
            monkeypatch.setitem(app.SETTINGS, "diag_mode", True)
            action("pause")
            job["status"] = "pausado"
            action("retry")
            assert marks == [(job["id"], "Pausar"), (job["id"], "Reanudar")]
        finally:
            server.shutdown()
            thread.join(timeout=3)
