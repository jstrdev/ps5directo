"""Mide el envío FTP a la PS5 con una descarga HTTP opcional en paralelo."""

import argparse
import csv
import ctypes
import ftplib
import json
import math
import os
import posixpath
import re
import socket
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, contextmanager
from datetime import datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

MIB = 1024 * 1024
REMOTE_DIR = "/data"
REMOTE_NAME = "ps5d_probe.bin"
REMOTE_PATH = REMOTE_DIR + "/" + REMOTE_NAME
REOPEN_SECONDS = 30
BUFFERS = {"auto": None, "256k": MIB // 4, "1m": MIB, "4m": 4 * MIB}
PIECES = {"64k": MIB // 16, "256k": MIB // 4, "1m": MIB, "4m": 4 * MIB}

TCP_FIELDS = (
    "rtt_ms", "min_rtt_ms", "snd_wnd_bytes", "rcv_wnd_bytes", "cwnd_bytes",
    "bytes_in_flight", "bytes_retrans", "fast_retrans", "timeout_episodes",
)
CSV_FIELDS = (
    "timestamp", "mode", "sndbuf", "piece", "busy_threads", "elapsed_s", "interval_s",
    "interval_bytes", "total_bytes", "mb_s", "download_mb_s", "sendall_s", "connection_start",
    "connection", "local_port", "remote_port", "socket_open", "sndbuf_bytes", *TCP_FIELDS,
)


class TcpInfoV0(ctypes.Structure):
    """Disposición de TCP_INFO_v0 de mstcpip.h."""

    _fields_ = [
        ("State", ctypes.c_uint32),
        ("Mss", ctypes.c_uint32),
        ("ConnectionTimeMs", ctypes.c_uint64),
        ("TimestampsEnabled", ctypes.c_ubyte),
        ("RttUs", ctypes.c_uint32),
        ("MinRttUs", ctypes.c_uint32),
        ("BytesInFlight", ctypes.c_uint32),
        ("Cwnd", ctypes.c_uint32),
        ("SndWnd", ctypes.c_uint32),
        ("RcvWnd", ctypes.c_uint32),
        ("RcvBuf", ctypes.c_uint32),
        ("BytesOut", ctypes.c_uint64),
        ("BytesIn", ctypes.c_uint64),
        ("BytesReordered", ctypes.c_uint32),
        ("BytesRetrans", ctypes.c_uint32),
        ("FastRetrans", ctypes.c_uint32),
        ("DupAcksIn", ctypes.c_uint32),
        ("TimeoutEpisodes", ctypes.c_uint32),
        ("SynRetrans", ctypes.c_ubyte),
    ]


class WindowsTcpInfo:
    def __init__(self):
        self.ioctl = ctypes.WinDLL("Ws2_32").WSAIoctl
        self.ioctl.argtypes = [
            ctypes.c_size_t, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p, ctypes.c_void_p,
        ]
        self.ioctl.restype = ctypes.c_int

    def __call__(self, conn):
        # SIO_TCP_INFO = _WSAIORW(IOC_VENDOR, 39).
        version = ctypes.c_uint32(0)
        info = TcpInfoV0()
        returned = ctypes.c_uint32()
        rc = self.ioctl(conn.fileno(), 0xD8000027, ctypes.byref(version), ctypes.sizeof(version),
                        ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(returned), None, None)
        if rc != 0 or returned.value < ctypes.sizeof(info):
            return ()
        return (info.RttUs / 1000, info.MinRttUs / 1000, info.SndWnd, info.RcvWnd, info.Cwnd,
                info.BytesInFlight, info.BytesRetrans, info.FastRetrans, info.TimeoutEpisodes)


def open_range(url, first, last):
    request = Request(url, headers={"Range": f"bytes={first}-{last}", "Accept-Encoding": "identity"})
    return urlopen(request, timeout=5)


def range_size(response, first, last):
    header = response.headers.get("Content-Range", "")
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", header.strip(), re.IGNORECASE)
    encoding = response.headers.get("Content-Encoding", "identity")
    if response.status == 206 and match and encoding.lower() == "identity":
        start, end, total = map(int, match.groups())
        if (start, end) == (first, last) and end < total:
            return total
    raise ValueError("La URL debe devolver HTTP 206 con un Content-Range válido y sin compresión.")


def probe_download(url, connections):
    with open_range(url, 0, 0) as response:
        size = range_size(response, 0, 0)
        if not response.read(1):
            raise ValueError("La URL devolvió un rango de prueba vacío.")
        if size < connections:
            raise ValueError("El archivo HTTP es demasiado pequeño para ese número de conexiones.")
        return response.geturl(), size


class RangeDownload:
    """Cada hilo descarga y repite su tramo del archivo, descartando los bloques leídos."""

    def __init__(self, url, size, connections):
        self.url, self.size, self.connections = url, size, connections
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.threads = []
        self.received = 0
        self.error = None

    def start(self):
        for index in range(self.connections):
            first = self.size * index // self.connections
            end = self.size * (index + 1) // self.connections
            thread = threading.Thread(target=self.worker, args=(first, end))
            thread.start()
            self.threads.append(thread)

    def join(self):
        for thread in self.threads:
            thread.join()

    def count(self):
        with self.lock:
            return self.received

    def read_range(self, first, last):
        with open_range(self.url, first, last) as response:
            if range_size(response, first, last) != self.size:
                raise ValueError("El tamaño del archivo HTTP cambió durante la prueba.")
            left = last - first + 1
            while left and not self.stop.is_set():
                block = response.read1(min(256 * 1024, left))
                if not block:
                    raise OSError("El servidor HTTP cerró el rango antes de tiempo.")
                left -= len(block)
                with self.lock:
                    self.received += len(block)

    def worker(self, first, end):
        offset, failures = first, 0
        while not self.stop.is_set():
            limit = min(offset + 32 * MIB, end)
            try:
                self.read_range(offset, limit - 1)
            except (OSError, HTTPException, ValueError) as exc:
                if isinstance(exc, HTTPError):
                    exc.close()
                failures += 1
                if isinstance(exc, ValueError) or failures == 3:
                    if not self.stop.is_set():
                        self.error = ValueError(f"Falló la descarga HTTP de prueba ({exc}).")
                        self.stop.set()
                    return
                self.stop.wait(failures)
                continue
            failures = 0
            offset = first if limit == end else limit


class Sampler:
    """Muestrea también durante un sendall bloqueado y mientras el FTP confirma el cierre."""

    def __init__(self, args, mode, writer, output, tcp_info, download=None, abort=None):
        self.writer, self.output, self.tcp_info = writer, output, tcp_info
        self.download = download
        self.abort = abort
        self.labels = (mode, args.sndbuf, args.piece, 16 if args.busy else 0)
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.conn = None
        self.connection = 0
        self.ports = ("", "")
        self.sndbuf_bytes = ""
        self.tcp_values = ()
        self.has_tcp_values = False
        self.sent_bytes = 0
        self.send_seconds = 0.0
        self.send_started = None
        self.samples = []
        self.error = None
        self.thread = threading.Thread(target=self.run)

    def start(self):
        self.start_time = self.last_time = time.monotonic()
        self.last_bytes = self.last_download = self.last_send = self.last_connection = 0
        self.thread.start()

    def attach(self, conn):
        ports = (conn.getsockname()[1], conn.getpeername()[1])
        with self.lock:
            self.conn = conn
            self.connection += 1
            self.ports = ports
            self.sndbuf_bytes = conn.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF)
            self.tcp_values = ()

    def _read_tcp(self):
        if self.conn is not None and self.tcp_info is not None:
            self.tcp_values = self.tcp_info(self.conn)
            self.has_tcp_values |= bool(self.tcp_values)

    def detach(self):
        with self.lock:
            self._read_tcp()
            self.conn = None

    def send(self, conn, piece):
        with self.lock:
            self.send_started = time.monotonic()
        count = 0
        try:
            conn.sendall(piece)
            count = len(piece)
        finally:
            ended = time.monotonic()
            with self.lock:
                self.send_seconds += max(0.0, ended - self.send_started)
                self.send_started = None
                self.sent_bytes += count

    def sample(self, final=False):
        with self.lock:
            self._read_tcp()
            now = time.monotonic()
            sent = self.sent_bytes
            send_time = self.send_seconds
            if self.send_started is not None:
                send_time += now - self.send_started
            connection, ports = self.connection, self.ports
            active = self.conn is not None
            sndbuf_bytes = self.sndbuf_bytes
            tcp_values = self.tcp_values
            self.tcp_values = ()
        downloaded = self.download.count() if self.download is not None else 0
        download_count = downloaded - self.last_download
        interval = now - self.last_time
        count = sent - self.last_bytes
        if interval <= 0 or (final and interval < 0.001 and not count and not download_count):
            return
        elapsed = now - self.start_time
        rate = count / interval / 1e6
        download_rate = download_count / interval / 1e6
        inside_sendall = max(0.0, send_time - self.last_send)
        self.writer.writerow((
            datetime.now().astimezone().isoformat(timespec="milliseconds"), *self.labels,
            f"{elapsed:.6f}", f"{interval:.6f}", count, sent, f"{rate:.6f}", f"{download_rate:.6f}",
            f"{inside_sendall:.6f}",
            self.last_connection, connection, *ports, int(active), sndbuf_bytes,
            *(tcp_values or ("",) * len(TCP_FIELDS)),
        ))
        self.output.flush()
        self.samples.append((rate, interval))
        self.last_time, self.last_bytes, self.last_send = now, sent, send_time
        self.last_download, self.last_connection = downloaded, connection

    def check(self):
        if self.abort is not None and self.abort.is_set():
            raise ValueError("Comparación FTP detenida.")
        if self.error is not None:
            raise self.error
        if self.download is not None and self.download.error is not None:
            raise self.download.error

    def run(self):
        try:
            next_sample = self.last_time + 1
            while not self.stop.wait(max(0.0, next_sample - time.monotonic())):
                self.sample()
                next_sample = self.last_time + 1
        except Exception as exc:
            self.error = exc

    def finish(self):
        self.stop.set()
        self.thread.join()
        if self.error is None:
            self.sample(final=True)

    def summary(self):
        rates = sorted(rate for rate, _ in self.samples)
        duration = sum(seconds for _, seconds in self.samples)
        p10 = rates[max(0, math.ceil(len(rates) * 0.10) - 1)]
        slow = sum(seconds for rate, seconds in self.samples if rate < 15)
        connections = "1 conexión" if self.connection == 1 else f"{self.connection} conexiones"
        print(f"{self.labels[0]} | {connections} | {duration:.2f} s | "
              f"media {self.sent_bytes / duration / 1e6:.2f} MB/s | "
              f"mediana {statistics.median(rates):.2f} MB/s | p10 {p10:.2f} MB/s | "
              f"{slow / 60:.3f} min por debajo de 15 MB/s")


@contextmanager
def ftp_step(operation):
    try:
        yield
    except ftplib.all_errors as exc:
        raise ValueError(f"{operation}: {exc}") from exc


class ProbeFTP(ftplib.FTP):
    probe_started = False
    probe_path = REMOTE_PATH

    def sendcmd(self, cmd):
        if not cmd.startswith("REST "):
            return super().sendcmd(cmd)
        with ftp_step(cmd):
            response = super().sendcmd(cmd)
            if response[:3] != "350":
                raise ftplib.error_reply(response)
            return response


def open_ftp(args):
    ftp = ProbeFTP(encoding="utf-8")
    ftp.probe_path = getattr(args, "probe_path", REMOTE_PATH)
    try:
        with ftp_step(f"CONNECT {args.host}:{args.port}"):
            ftp.connect(args.host, args.port, timeout=30)
        with ftp_step("LOGIN anónimo"):
            ftp.login()
        ftp.set_pasv(True)
        with ftp_step("TYPE I"):
            ftp.voidcmd("TYPE I")
        try:
            if "enabled" in ftp.sendcmd("SELF").lower():
                ftp.sendcmd("SELF")
        except ftplib.error_perm:
            pass
        except ftplib.all_errors as exc:
            raise ValueError(f"SELF: {exc}") from exc
        with ftp_step("KEEPALIVE del control FTP"):
            ftp.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        return ftp
    except BaseException:
        ftp.close()
        raise


def remote_size(ftp, missing_ok=False):
    with ftp_step(f"SIZE {ftp.probe_path}"):
        try:
            response = ftp.sendcmd(f"SIZE {ftp.probe_path}")
        except ftplib.error_perm as exc:
            if missing_ok and str(exc).startswith("550 "):
                return None
            raise
        if not re.fullmatch(r"213 [0-9]+", response):
            raise ftplib.error_reply(response)
        return int(response[4:])


def remote_file_exists(ftp):
    # SIZE 550 también puede indicar falta de permisos. Si se puede, contrastar con el listado.
    if remote_size(ftp, missing_ok=True) is not None:
        return True
    try:
        try:
            names = [name for name, _ in ftp.mlsd(REMOTE_DIR)]
        except ftplib.Error:
            try:
                names = ftp.nlst(REMOTE_DIR)
            except ftplib.Error:
                names = []
    except ftplib.all_errors as exc:
        raise ValueError(f"MLSD/NLST {REMOTE_DIR}: {exc}") from exc
    with ftp_step("TYPE I tras MLSD/NLST"):
        ftp.voidcmd("TYPE I")
    return any(posixpath.basename(name.rstrip("/")).casefold() == posixpath.basename(ftp.probe_path).casefold()
               for name in names)


def delete_probe_file(ftp):
    with ftp_step(f"DELE {ftp.probe_path}"):
        response = ftp.sendcmd(f"DELE {ftp.probe_path}")
        if response[:3] not in ("226", "250"):
            raise ftplib.error_reply(response)
    if remote_file_exists(ftp):
        raise ValueError(f"DELE {ftp.probe_path}: {response}, pero SIZE o el listado aún muestran el archivo.")


def confirm_size(ftp, expected):
    actual = remote_size(ftp)
    if actual != expected:
        raise ValueError(f"SIZE {ftp.probe_path}: la consola tiene {actual} bytes y se esperaban {expected}.")


def transfer(ftp, args, mode, payload, sampler):
    total = args.total_bytes
    piece = PIECES[args.piece]
    requested_buffer = BUFFERS[args.sndbuf]
    sent = 0
    while sent < total:
        operation = f"STOR {ftp.probe_path} (offset {sent})"
        with ftp_step(f"{operation}, apertura en modo pasivo"):
            conn = ftp.transfercmd("STOR " + ftp.probe_path, rest=sent or None)
        ftp.probe_started = True
        with conn:
            if requested_buffer is not None:
                with ftp_step(f"{operation}, SO_SNDBUF"):
                    conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, requested_buffer)
            sampler.attach(conn)
            opened = time.monotonic()
            try:
                while sent < total:
                    sampler.check()
                    start = sent % len(payload)
                    length = min(piece, total - sent, len(payload) - start)
                    with ftp_step(f"{operation}, envío en el byte {sent}"):
                        sampler.send(conn, payload[start:start + length])
                    sent += length
                    if mode == "reopen30" and time.monotonic() - opened >= REOPEN_SECONDS:
                        break
            finally:
                sampler.detach()
        with ftp_step(f"{operation}, respuesta final tras enviar hasta el byte {sent}"):
            response = ftp.voidresp()
            if response[:3] not in ("226", "250"):
                raise ftplib.error_reply(response)
        confirm_size(ftp, sent)


def upload(args, mode, payload, sampler):
    ftp = open_ftp(args)
    try:
        with ftp:
            if remote_file_exists(ftp):
                raise ValueError(f"Ya existe {ftp.probe_path}. Retíralo o cámbiale el nombre antes de medir.")
            sampler.start()
            download = sampler.download
            try:
                if download is not None:
                    download.start()
                transfer(ftp, args, mode, payload, sampler)
            finally:
                if download is not None:
                    download.stop.set()
                try:
                    sampler.finish()
                finally:
                    if download is not None:
                        download.join()
            sampler.check()
            delete_probe_file(ftp)
            ftp.probe_started = False
    finally:
        # Tras un corte, la respuesta pendiente puede haber desincronizado el control.
        if ftp.probe_started:
            try:
                with open_ftp(args) as cleanup:
                    if remote_file_exists(cleanup):
                        delete_probe_file(cleanup)
            except (ValueError, *ftplib.all_errors) as exc:
                print(f"No pude confirmar la limpieza de {ftp.probe_path}. Revísalo desde el FTP ({exc}).",
                      file=sys.stderr)


def check_parallel_space(args):
    free_mib = args.free_mib
    if free_mib is None:
        query = urlencode({"path": REMOTE_DIR})
        host = f"[{args.host}]" if ":" in args.host else args.host
        try:
            with urlopen(f"http://{host}:{args.bf_port}/api/fs/stat?{query}", timeout=4) as response:
                free_bytes = json.load(response)["availableBytes"]
            free_mib = int(free_bytes) // MIB
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise ValueError("No pude verificar el espacio de /data por BFpilot. Comprueba en la consola "
                             "el espacio libre y usa --free-mib con ese valor.") from exc
    if free_mib * MIB < args.total_bytes + 128 * MIB:
        raise ValueError("La PS5 necesita espacio para el total de la ronda más 128 MiB de margen.")


def parallel_round(args, count, label, base, payload, tcp_info):
    per_stream, remainder = divmod(args.total_bytes, count)
    abort = threading.Event()

    def run(index, opts, sampler):
        try:
            upload(opts, label, payload, sampler)
        except (ValueError, *ftplib.all_errors) as exc:
            raise ValueError(f"{label}, FTP {index}: {exc}") from exc

    with ExitStack() as stack:
        jobs = []
        for index in range(1, count + 1):
            opts = argparse.Namespace(**vars(args))
            opts.total_bytes = per_stream + (index <= remainder)
            opts.probe_path = f"{REMOTE_DIR}/ps5d_probe_{uuid4().hex}.bin"
            path = base.with_name(f"{base.stem}-{label}-ftp{index}.csv")
            output = stack.enter_context(path.open("x", encoding="utf-8", newline=""))
            writer = csv.writer(output)
            writer.writerow(CSV_FIELDS)
            jobs.append((index, opts, Sampler(opts, label, writer, output, tcp_info, abort=abort)))
            print(f"CSV FTP {index}: {path.resolve()}", flush=True)

        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=count) as pool:
            futures = [pool.submit(run, *job) for job in jobs]
            try:
                for future in as_completed(futures):
                    future.result()
            except BaseException:
                abort.set()
                raise
        duration = time.monotonic() - started
        for index, _, sampler in jobs:
            print(f"FTP {index}: ", end="")
            sampler.summary()
        rate = args.total_bytes / duration / 1e6
        print(f"{label} | {count} FTP | {duration:.2f} s | agregado {rate:.2f} MB/s (incluye aperturas y limpieza)",
              flush=True)
        return rate


def busy_worker(stop):
    value = 1
    # Una espera breve al final de cada tanda deja que se ejecuten el envío y el muestreo.
    while not stop.wait(0.001):
        for _ in range(10_000):
            value = (value * 1664525 + 1013904223) & 0xffffffff


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="IP de la PS5")
    parser.add_argument("--port", type=int, default=2121, help="puerto FTP (2121 por defecto)")
    parser.add_argument("--mode", choices=("single", "reopen30", "both"), default="single")
    parser.add_argument("--sndbuf", choices=BUFFERS, default="4m")
    parser.add_argument("--piece", choices=PIECES, default="1m")
    sizes = parser.add_mutually_exclusive_group()
    sizes.add_argument("--size-gb", type=float, default=8, help="GB decimales por modo (8 por defecto)")
    sizes.add_argument("--size-mib", type=int, help="MiB por modo, para pruebas cortas")
    parser.add_argument("--busy", action="store_true", help="16 hilos de carga Python sin tráfico de descarga")
    parser.add_argument("--download", metavar="URL", help="descarga HTTP por rangos durante el envío")
    parser.add_argument("--download-conns", type=int, metavar="N", default=8, help="conexiones HTTP (8 por defecto)")
    parser.add_argument("--csv", type=Path, help="ruta de salida; debe ser un archivo nuevo")
    parser.add_argument("--compare-parallel", action="store_true",
                        help="compara 1, 2 y 4 FTP con archivos independientes y dos rondas por modalidad")
    parser.add_argument("--free-mib", type=int, help="espacio libre de la PS5 ya comprobado si BFpilot no está activo")
    parser.add_argument("--bf-port", type=int, default=5905, help="puerto de BFpilot para consultar espacio")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("El puerto debe estar entre 1 y 65535.")
    if args.size_mib is not None:
        args.total_bytes = args.size_mib * MIB
    else:
        size = args.size_gb * 1e9
        if not math.isfinite(size):
            parser.error("El tamaño debe ser finito.")
        args.total_bytes = int(size)
    if args.total_bytes < 1:
        parser.error("El tamaño debe ser de al menos un byte.")
    if args.download_conns < 1:
        parser.error("La descarga requiere al menos una conexión.")
    if args.download is not None:
        url = urlsplit(args.download)
        if url.scheme not in ("https", "http") or not url.hostname:
            parser.error("--download requiere una URL HTTP o HTTPS.")
    if args.compare_parallel and (args.mode != "single" or args.download or args.busy or args.total_bytes < 4):
        parser.error("--compare-parallel necesita al menos 4 bytes y se usa sin --mode both/reopen30, --download o --busy")
    return args


def main(argv=None):
    args = parse_args(argv)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if args.csv:
        output_path = args.csv
    else:
        # Por defecto, fuera de la carpeta del programa (Documentos/PS5Directo-pruebas),
        # para que los resultados nunca acaben mezclados con el repositorio.
        carpeta = Path.home() / "Documents" / "PS5Directo-pruebas"
        try:
            carpeta.mkdir(parents=True, exist_ok=True)
        except OSError:
            carpeta = Path.home()
        output_path = carpeta / f"speedprobe-{stamp}-{uuid4().hex}.csv"
        print("Los resultados se guardan en: %s" % output_path)
    tcp_info = WindowsTcpInfo() if sys.platform == "win32" else None
    if tcp_info is None:
        print("SIO_TCP_INFO se consulta en Windows. Las columnas TCP quedarán vacías.")
    # Se reutilizan 64 MiB aleatorios para comparar los modos sin regenerar datos durante el envío.
    payload = memoryview(os.urandom(64 * MIB))
    modes = ("single", "reopen30") if args.mode == "both" else (args.mode,)
    stop = threading.Event()
    workers = []
    try:
        if args.compare_parallel:
            for n, count in enumerate((1, 2, 4, 4, 2, 1), 1):
                check_parallel_space(args)
                parallel_round(args, count, f"r{n}-{count}ftp", output_path, payload, tcp_info)
            return 0
        download_source = None
        if args.download is not None:
            download_source = probe_download(args.download, args.download_conns)
            print(f"Descarga HTTP: {args.download_conns} conexiones, {download_source[1]} bytes por vuelta.")
        with output_path.open("x", encoding="utf-8", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(CSV_FIELDS)
            output.flush()
            print(f"CSV: {output_path.resolve()}", flush=True)
            if args.busy:
                for _ in range(16):
                    worker = threading.Thread(target=busy_worker, args=(stop,))
                    worker.start()
                    workers.append(worker)
            for mode in modes:
                print(f"Modo {mode} | {args.total_bytes / 1e9:g} GB | "
                      f"búfer {args.sndbuf} | bloque {args.piece}", flush=True)
                download = None
                if download_source is not None:
                    download = RangeDownload(*download_source, args.download_conns)
                sampler = Sampler(args, mode, writer, output, tcp_info, download)
                upload(args, mode, payload, sampler)
                sampler.summary()
                if tcp_info is not None and not sampler.has_tcp_values:
                    print("SIO_TCP_INFO no devolvió datos. Las columnas TCP de este modo están vacías.")
    except KeyboardInterrupt:
        print("Medición cancelada. Las muestras escritas quedan en el CSV.", file=sys.stderr)
        return 130
    except FileExistsError as exc:
        print(f"El CSV ya existe y se ha conservado: {exc.filename or output_path}. Usa otra ruta u omite --csv.", file=sys.stderr)
        return 1
    except (ValueError, HTTPException, *ftplib.all_errors) as exc:
        print(f"No se pudo completar la medición: {exc}", file=sys.stderr)
        return 1
    finally:
        stop.set()
        for worker in workers:
            worker.join()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
