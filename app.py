"""PS5 Directo: transfiere archivos a la consola, los descomprime y los deja en su sitio.

Arranque:  python app.py   (o doble clic en "Iniciar PS5 Directo.bat")
"""

import ftplib
import functools
import hashlib
import http.client
import io
import json
import re
import os
import posixpath
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
# Dentro de la app de Android, modo «Usar sin PC»: el movil hace de PC (sin 7-Zip ni Dump Forge: descomprime
# BFpilot y convierte Alembic, en la consola)
PHONE = os.environ.get("PS5D_PHONE") == "1"

# Mac: abierto desde el Finder, el PATH no incluye Homebrew ni MacPorts, y no se encontrarian
# aria2, ffmpeg o rclone instalados con ellos (en Linux se anade ~/.local/bin, de pip y similares)
if sys.platform == "darwin" or sys.platform.startswith("linux"):
    _extra = (["/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin"] if sys.platform == "darwin"
              else [os.path.expanduser("~/.local/bin")])
    _have = os.environ.get("PATH", "").split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join(_have + [d for d in _extra if os.path.isdir(d) and d not in _have])
    # el Python incluido busca los certificados de las webs en /etc/ssl; si en esta distribucion estan
    # en otro sitio (Fedora, openSUSE...), se le dice donde, para que las descargas https no fallen
    try:
        import ssl as _ssl
        _vp = _ssl.get_default_verify_paths()
        if not os.environ.get("SSL_CERT_FILE") and not (_vp.cafile and os.path.isfile(_vp.cafile)) and \
                not (_vp.capath and os.path.isdir(_vp.capath) and os.listdir(_vp.capath)):
            for _c in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt",
                       "/etc/ssl/ca-bundle.pem", "/etc/pki/tls/cacert.pem", "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem"):
                if os.path.isfile(_c):
                    os.environ["SSL_CERT_FILE"] = _c
                    break
            else:
                if os.path.isdir("/system/etc/security/cacerts"):        # Android
                    os.environ["SSL_CERT_DIR"] = "/system/etc/security/cacerts"
    except Exception:
        pass
sys.path.insert(0, HERE)
import engine as E  # noqa: E402
import features as F  # noqa: E402
import pldsafe as PS  # noqa: E402
import nanodns as ND  # noqa: E402
import netdoctor as ND2  # noqa: E402

VERSION = "3.0.4"
# Repositorio de GitHub donde se publican las versiones (usuario/nombre). Si lo rellenas,
# todas las copias buscan actualizaciones ahi sin tener que configurar nada.
DEFAULT_REPO = "jstrdev/ps5directo"
DATA_DIR = os.path.join(os.path.expanduser("~"), ".ps5directo")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
JOBS_FILE = os.path.join(DATA_DIR, "jobs.json")
WORK_ROOT = "/data/ps5directo"          # fuera de las rutas que escanea ShadowMountPlus

DEFAULTS = {
    "ps5_ip": "",
    "ftp_port": 2121,
    "ftp_user": "anonymous",
    "ftp_pass": "",
    "bf_port": 5905,
    "dest": "/data/homebrew",
    "streams": 8,
    "parallel_files": 2,
    "limit_mbps": 0,          # MB/s maximos hacia la PS5 (0 = sin limite)
    "space_margin_gb": 25,    # GB que siempre se dejan libres en la PS5
    "update_repo": "",        # "usuario/repositorio" de GitHub para buscar actualizaciones
    "extract_threads": 0,     # hilos de BFpilot al descomprimir (0 = automatico, max 8)
    "extract_where": "ps5",   # "ps5" = BFpilot en la consola; "pc" = 7-Zip en el PC sobre la marcha
    "pc_temp_dir": "",        # carpeta del PC donde bajar los RAR en modo "pc" (vacio = Descargas)
    "sevenzip_path": "",      # ruta de 7z.exe (vacio = buscarlo)
    "chunk_mb": 4,
    "buffer_mb": 256,
    "retries": 8,
    "passwords": [],
    "guess_passwords": True,
    "delete_archives": True,
    "ampr_auto": True, "ampr_set": {}, "rp_wake": {}, "card_seen": {}, "routines": [],            # poner siempre la última ampr-emu-ng en lo empaquetado (al convertir y en la consola)
    "trash_on": True,          # Biblioteca y Archivos: «Borrar» manda a la papelera de la consola (se recupera)
    "trash_days": 7,           # lo de la papelera se borra solo pasados estos dias
    "watch_since": 0.0,       # lo de la carpeta vigilada anterior a esto ya se vio
    "shots_auto": False,      # bajar solas al PC las capturas y videos nuevos (Descargas/PS5 Directo/Capturas/<titulo>)
    "forge_full_verify": False,      # Dump Forge: comprobar el resultado entero (--full-verify)
    "forge_restore_meta": False,     # Dump Forge 0.6: datos de Sony de esa versión (--restore-metadata)
    "forge_remove_backport": False,  # Dump Forge: sin las bibliotecas de backport de fakelib (--remove-backport)
    "low_prio": False,        # «Usar menos el PC»: Forge y 7-Zip con prioridad baja (va mas lento, el PC sigue agil)
    "shots_send": "",         # y ademas mandarlas a: "tg" (Telegram), "dc" (Discord), "both" o "" (a ningun sitio)
    "shots_tg_token": "",     # bot de Telegram (lo creas tu con @BotFather)
    "shots_tg_chat": "",      # chat, grupo o canal de Telegram donde publica el bot
    "shots_dc_hook": "",      # webhook de un canal de Discord
    "shots_route": {},        # Title ID -> "tg", "dc", "both" o "none" (si no, el de shots_send)
    "zftpd_dl": False,        # «Descargar en la PS5»: la propia consola baja el enlace con zftpd (sin pasar por el PC)
    "watch_dir": "",          # carpeta vigilada: lo que termine de bajar ahi (FDM, JDownloader...) llega a la caja
    "clip_watch": False,       # captar los enlaces de descarga que copies (van a la caja de enlaces)
    "pc_mode": False,          # «Modo PC»: todo va a tu PC (bajar, descomprimir o convertir), nada a la consola
    "pc_mode_steps": "extract",  # en Modo PC: dl, extract o convert (lo que usan la extension y el movil)
    "pc_mode_fmt": "",         # en Modo PC con convert: formato
    "fpkg_mode": "kraken",       # 12.00–13.60: «kraken» (abrir sin instalar) o «install» (kstuff nuevo)
    "forge_consent": False,      # el usuario ha aceptado bajar PS5 Dump Forge (programa de otro autor) la primera vez
    "forge_auto_update": False,  # bajar solo las versiones nuevas de PS5 Dump Forge (si no, avisa y pregunta)
    "tour_done": False,       # la guia de bienvenida ya se vio
    "guide_ver": "", "tour20_done": False, "spot_packs": False, "spot_ver": "", "spot_done": "", "spot_new": "", "spot_hint_x": "", "emu_vers_t": {}, "mine_del": {}, "rec_src": {}, "ps5_toasts": True, "chiaki_path": "", "rp_nick": "",     # la guia de la 2.0 (lo nuevo) ya se vio
    "seen_version": "",       # ultima version cuyas novedades ya se ensenaron
    "shortcut_done": False,   # ya se creo el acceso directo del escritorio una vez
    "icon_ver": "",           # version cuyo icono ya se dejo en la cache de la ventana
    # 1.20
    "elf_port": 9021,         # cargador de payloads de la consola (etaHEN / elfldr)
    "auto_payloads": True,    # al abrir, iniciar solos ftpsrv/BFpilot con Payload Manager si faltan
    "console_fw": "",
    "fw_guard": True,         # Guardian del firmware: avisa si la consola baja una actualizacion del sistema
    "fw_guard_auto": False,   # y la quita sola
    "bug_ask": True,          # proponer el informe cuando el programa detecta un fallo suyo         # firmware de tu PS5 (p. ej. 13.60) para avisar de lo que no arrancara
    "dup_check": True,        # preguntar antes de enviar algo que ya esta en la consola
    "verify_sums": True,      # comprobar .sfv/.md5/.sha1 si vienen con las partes
    "pc_format": "folder",    # en el PC: folder, ffpkg, ffpfsc, lz4, lz4ffpkg, zstd, zstdffpkg (con PS5 Dump Forge)
    "forge_path": "",         # ruta de ps5-dump-forge.exe (vacio = descargarlo solo)
    "keep_awake": True,       # que el PC no se suspenda mientras hay envios
    "send_refresh": True,     # si el envio a la consola se frena (Wi-Fi), abrir otra conexion y seguir
    "diag_mode": False,       # modo diagnostico: graba la velocidad segundo a segundo y escribe un informe
    "welcome_seen": False,    # la ventana de bienvenida ya se ha visto
    "pc_collection": [],      # carpetas del PC o del NAS con contenido para la consola (pestana Biblioteca > Tu PC)
    "pc_library_dir": "",     # donde llega lo que bajas de la consola desde la Biblioteca (vacio = Descargas/PS5 Directo/Biblioteca)
    "backup_dir": "",         # copias de seguridad de la consola (vacio = Documentos\\PS5 Directo\\Copias)
    "backup_auto": False,     # una copia al dia, sola, si la consola esta encendida
    "backup_keep": 10,        # cuantas copias guardar
    "backup_saves": True, "backup_config": True, "backup_appdb": True, "backup_emu": True,
    "lan_access": False,      # abrir la app desde el movil (misma red)
    "lan_port": 8780,
    "lan_token": "",
    "fmt_notice_seen": False, # ya se vio el aviso de que convertir ocupa sitio en el PC
}

LOCK = threading.RLock()
SETTINGS = dict(DEFAULTS)
E.GATE_HOST = lambda: E.clean_host(SETTINGS.get("ps5_ip") or "")[0] or None   # guardia: consola apagada = respuesta al momento
JOBS = []                # lista de dicts (orden de cola)
CANCELS = {}             # id -> threading.Event
WAKE = threading.Condition(LOCK)
EXTRACT_Q = []           # ids pendientes de extraer


# ---------------------------------------------------------------------------
# Persistencia
# ---------------------------------------------------------------------------

def _save_json(path, obj):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    for k in range(12):
        try:
            return os.replace(tmp, path)
        except PermissionError:               # Windows: el antivirus lo tiene abierto un instante
            if k == 11:
                raise
            time.sleep(0.05)


def load_state():
    global JOBS
    load_notifs()
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            SETTINGS.update(json.load(f))
    except Exception:
        pass
    # 1.8.1: la 1.8.0 puso 1 hilo por error; volver a automatico una sola vez
    if SETTINGS.get("_threads_v18") and not SETTINGS.get("_threads_v181"):
        if int(SETTINGS.get("extract_threads") or 0) == 1:
            SETTINGS["extract_threads"] = 0
    SETTINGS["_threads_v181"] = True
    # 1.28.0: las versiones nuevas de PS5 Dump Forge se avisan con sus novedades y se actualiza cuando quieras
    if not SETTINGS.get("_forge_ask_v128"):
        SETTINGS["forge_auto_update"] = False
        SETTINGS["_forge_ask_v128"] = True
    try:
        with open(JOBS_FILE, encoding="utf-8") as f:
            JOBS = json.load(f)
    except Exception:
        JOBS = []
    try:
        SETTINGS["dest"] = safe_dest(SETTINGS.get("dest"))
    except E.PipeError:
        SETTINGS["dest"] = "/data/homebrew"
    for j in JOBS:
        if j.get("dest"):
            try:
                j["dest"] = safe_dest(j["dest"])
            except E.PipeError:                  # un destino de fuera de /data o de los discos: no se envía
                j["dest"] = "/data/homebrew"
                if j["status"] not in ("hecho", "cancelado"):
                    j["status"], j["error"] = "error", "Tenía un destino que no es seguro; lo he cambiado a /data/homebrew."
        if (j.get("dm") or {}).get("dl") and j["status"] in ("pendiente", "comprobando", "enviando", "descomprimiendo"):
            j["status"], j["phase"], j["error"] = "pendiente", "En cola", ""     # la consola ha seguido bajándolo sola
        elif j["status"] not in ("hecho", "error", "cancelado", "pausado"):
            j["status"] = "error"
            j["error"] = "Se cerro el programa a medias. Pulsa Reintentar: continua donde se quedo."
    sc = SETTINGS.get("sched") or {}
    try:
        if float(sc.get("start") or 0) > time.time():
            SCHED["start"] = float(sc["start"])
        if sc.get("after") in ("sleep", "shutdown"):
            SCHED["after"] = sc["after"]
    except (TypeError, ValueError):
        pass


def save_jobs():
    with LOCK:
        _save_json(JOBS_FILE, JOBS)


def save_settings():
    with LOCK:
        _save_json(SETTINGS_FILE, SETTINGS)


# ---------------------------------------------------------------------------
# Utilidades de trabajos
# ---------------------------------------------------------------------------

COMP_LEVELS = ("fast", "balanced", "smallest", "stored")


def new_job(lines, password, dest, title=None, where=None, raw=False, fmt=None, comp=None, pcdir="", keep_steps="",
            direct_pkg=False):
    dest = safe_dest(dest)              # venga de donde venga (móvil, extensión, carpeta vigilada, rutinas...)
    return {
        "pcdir": pcdir or "",
        "keep_steps": keep_steps if keep_steps in ("dl", "extract", "convert") else "",
        "raw": bool(raw or direct_pkg),
        "direct_pkg": bool(direct_pkg),
        "fmt": fmt if fmt in F.FORGE_FORMATS else "",
        "comp": comp if comp in COMP_LEVELS else "",
        "where": where if where in ("ps5", "pc", "keep", "zdl") else "",
        "id": secrets.token_hex(4),
        "created": time.time(),
        "title": title or "",
        "lines": lines,
        "sources": [],
        "password": password or "",
        "dest": dest,
        "status": "pendiente",
        "phase": "En cola",
        "sent": 0, "total": -1, "speed": 0.0,
        "extract_pct": 0, "extract_text": "",
        "error": "", "result": [], "log": [],
    }


def find(job_id):
    for j in JOBS:
        if j["id"] == job_id:
            return j
    return None


def jlog(job, msg):
    line = time.strftime("%H:%M:%S ") + msg
    with LOCK:
        job["log"].append(line)
        del job["log"][:-300]
        if msg.startswith("📤"):          # un minuto seguido frenando la red (no la descarga): la cola da un consejo
            m = re.match(r"📤 ([\d.]+) MB/s", msg)
            job["net_n"] = (job.get("net_n") or 0) + 1 if "el freno es la red o la consola" in msg else 0
            job["net_slow"] = bool(m and float(m.group(1)) < 20 and job["net_n"] >= 4)
    try:
        print("[%s] %s" % (job["id"], msg))
    except Exception:  # consola de Windows sin UTF-8
        print(("[%s] %s" % (job["id"], msg)).encode("ascii", "replace").decode())


def setj(job, **kw):
    with LOCK:
        job.update(kw)


SENT_DIR = os.path.join(DATA_DIR, "enviados")      # qué se mandó a cada carpeta de la consola (ver E.SentMemo)


def sent_tidy(keep=200):
    """Se quedan las listas de las últimas carpetas enviadas; las demás se borran."""
    try:
        fs = sorted((os.path.join(SENT_DIR, n) for n in os.listdir(SENT_DIR)), key=os.path.getmtime, reverse=True)
        for p in fs[keep:]:
            os.remove(p)
    except OSError:
        pass


def local_of(src):
    """Ruta en el PC de lo que se envía, o None si viene de internet."""
    return src.path if getattr(src, "kind", "") == "file" else None


def cfg_snapshot():
    with LOCK:
        cfg = dict(SETTINGS)
    if cfg.get("diag_mode"):
        cfg["_diag_job"] = getattr(F.CHILD, "job", None)
    return cfg


def human(n):
    n = float(n)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return "%.1f %s" % (n, u) if u != "B" else "%d B" % n
        n /= 1024


class Meter:
    """Velocidad media de los ultimos segundos."""

    def __init__(self):
        self.lock = threading.Lock()
        self.samples = []
        self.total = 0

    def __call__(self, n):
        with self.lock:
            self.total += n
            now = time.time()
            self.samples.append((now, self.total))
            while self.samples and now - self.samples[0][0] > 6:
                self.samples.pop(0)

    def rate(self):
        """Media de los ultimos segundos. Si hay pocas muestras muy juntas (arranque,
        reanudar), se divide al menos entre 2 s para no inventar velocidades absurdas."""
        with self.lock:
            now = time.time()
            while self.samples and now - self.samples[0][0] > 6:
                self.samples.pop(0)
            if len(self.samples) < 2:
                return 0.0
            (t0, b0), (t1, b1) = self.samples[0], self.samples[-1]
            if now - t1 > 3:      # lleva rato sin llegar nada
                return 0.0
            return (b1 - b0) / max(2.0, t1 - t0)


# ---------------------------------------------------------------------------
# Fase 1: comprobar enlaces y agrupar por conjunto de archivos
# ---------------------------------------------------------------------------

def _read_small(s, cancel, limit=4 * 1024 * 1024):
    if s.size > limit:
        raise E.PipeError("demasiado grande para ser un archivo de sumas")
    buf = bytearray()
    for data in s.stream(0, cfg_snapshot(), cancel, lambda n: None):
        buf += data
        if len(buf) > limit:
            break
    return bytes(buf).decode("utf-8", "replace")


def probe_job(job, cancel):
    setj(job, status="comprobando", phase="Comprobando enlaces")
    srcs = []
    sums = dict(job.get("checks") or {})
    for line in job["lines"]:
        if cancel.is_set():
            raise E.Cancelled()
        s = E.make_source(line)
        jlog(job, "Comprobando: %s" % line[:120])
        s.probe()
        if job.get("direct_pkg") and (not isinstance(s, E.UrlSource) or not s.name.lower().endswith(".pkg") or s.size <= 0):
            raise E.PipeError("El enlace debe devolver un PKG con un tamaño conocido.")
        if s.kind != "folder" and F.is_checksum_name(s.name):
            # .sfv / .md5 / .sha1: no se envian, sirven para comprobar las partes
            try:
                got = F.parse_checksums(_read_small(s, cancel), s.name)
                sums.update(got)
                jlog(job, "  %s: sumas de comprobacion de %d archivo(s)" % (s.name, len(got)))
            except Exception as e:
                jlog(job, "  No pude leer %s: %s" % (s.name, e))
            continue
        if s.kind == "file" and getattr(s, "path", None) and os.path.isfile(s.path):
            bad = F.local_incomplete(s.path)
            if bad:
                raise E.PipeError(bad)
        jlog(job, "  %s  (%s)%s" % (s.name, human(s.size) if s.size >= 0 else "tamano desconocido",
                                    "" if s.ranges else "  sin descarga en paralelo"))
        srcs.append(s)
    # partes que estan en el PC: si al lado hay un .sfv/.md5, tambien vale
    seen_dirs = set()
    for s in srcs:
        if s.kind != "file":
            continue
        d = os.path.dirname(os.path.abspath(s.path))
        if d in seen_dirs:
            continue
        seen_dirs.add(d)
        try:
            for n in os.listdir(d):
                fp = os.path.join(d, n)
                if F.is_checksum_name(n) and os.path.getsize(fp) < 4 * 1024 * 1024:
                    with open(fp, encoding="utf-8", errors="replace") as fh:
                        got = F.parse_checksums(fh.read(), n)
                    mine = {k: v for k, v in got.items() if k in {x.name.lower() for x in srcs}}
                    if mine:
                        sums.update(mine)
                        jlog(job, "  %s: sumas de comprobacion de %d parte(s)" % (n, len(mine)))
        except OSError:
            pass
    if not srcs:
        raise E.PipeError("Solo hay archivos de sumas (.sfv/.md5): pega tambien las partes")
    names = {s.name.lower() for s in srcs}
    with LOCK:
        job["checks"] = {k: v for k, v in sums.items() if k in names}
    return srcs


def part_hasher(job, s):
    """StreamHasher para una parte si hay suma con la que compararla (y esta activado)."""
    with LOCK:
        on = SETTINGS.get("verify_sums", True) or job.get("force_sums")
    chk = (job.get("checks") or {}).get(s.name.lower())
    if not on or not chk:
        return None
    return F.StreamHasher(chk[0])


def verify_part(job, s, hasher, on_bad=None, local=None, remote=None):
    """Compara la suma calculada al enviar con la del .sfv/.md5. Lanza PipeError si no coincide.
    Si no se pudo sumar al vuelo (se continuo a medias), la calcula leyendo el archivo entero: del PC (local) o de
    la consola por FTP (remote)."""
    if hasher is None:
        return
    algo, want = job["checks"][s.name.lower()]
    if not hasher.valid or hasher.pos != s.size:
        h2 = F.StreamHasher(algo)
        try:
            if local and os.path.isfile(local):
                jlog(job, "%s: se continuó a medias, compruebo el %s leyendo el archivo entero" % (s.name, algo.upper()))
                with open(local, "rb") as fh:
                    for _ in h2.wrap(iter(lambda: fh.read(4 * E.MiB), b""), 0):
                        pass
            elif remote:
                jlog(job, "%s: se continuó a medias, compruebo el %s leyéndolo de la consola" % (s.name, algo.upper()))
                setj(job, phase="Comprobando %s (%s) en la consola" % (s.name, algo.upper()))
                def feed(b):
                    h2._update(b)
                    h2.pos += len(b)
                E.Ftp(cfg_snapshot()).call(lambda f: f.retrbinary("RETR " + remote, feed, 4 * E.MiB))
            else:
                raise E.PipeError("sin archivo")
        except E.PipeError:
            jlog(job, "%s: sin comprobar con %s (se continuó de un envío anterior)" % (s.name, algo.upper()))
            return
        except Exception as e:
            jlog(job, "%s: no pude releerlo para comprobar el %s (%s)" % (s.name, algo.upper(), e))
            return
        hasher = h2
    got = hasher.hexdigest()
    if got.lower() == want.lower():
        jlog(job, "%s: %s correcto" % (s.name, algo.upper()))
        return
    if on_bad:
        try:
            on_bad()
        except Exception:
            pass
    raise E.PipeError("La parte %s ha llegado dañada: su %s es %s y debería ser %s. Puede ser una descarga "
                      "corrupta o un .sfv/.md5 de otra versión. Pulsa Reintentar para volver a bajarla."
                      % (s.name, algo.upper(), got, want))


def split_into_sets(srcs):
    groups = {}
    order = []
    for s in srcs:
        k = E.set_key(s.name)
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(s)
    return [sorted(groups[k], key=lambda s: E.volume_order(s.name)) for k in order]


def describe(srcs):
    return [{"input": s.original, "name": s.name, "size": s.size, "kind": s.kind} for s in srcs]


# ---------------------------------------------------------------------------
# Fase 2: enviar a la PS5
# ---------------------------------------------------------------------------

GiB = 1024 ** 3
RUNAWAY_SLACK = int(os.environ.get("PS5D_RUNAWAY_SLACK", 2 * 1024 ** 3))


def free_space(bf, path="/data"):
    """Bytes libres en /data (o en el disco de path) segun BFpilot, o None si no responde."""
    try:
        st = bf._req("GET", "/api/fs/stat", {"path": path})
        v = st.get("availableBytes")
        return int(v) if v is not None else None
    except Exception:
        return None


def work_root(dest):
    """Carpeta de trabajo en el mismo disco que el destino: si el destino es un USB o un disco externo, se descomprime
    allí mismo (no ocupa el disco interno y colocarlo es un simple renombrado)."""
    disk = disk_of(dest)
    return WORK_ROOT if disk == "/data" else disk + "/ps5directo"


def disk_of(dest):
    """El disco de la consola donde está esa carpeta: /mnt/usb0, /mnt/ext0… o /data (el interno)."""
    m = re.match(r"^(/mnt/(?:usb|ext)\d+)(/|$)", dest or "")
    return m.group(1) if m else "/data"


def margin_bytes(disk="/data"):
    """Espacio que se deja siempre libre. El de Ajustes es para el disco interno (la consola lo necesita para funcionar);
    en un USB o disco externo basta con 1 GB."""
    with LOCK:
        m = max(0, int(SETTINGS.get("space_margin_gb", 25) or 0)) * GiB
    return m if disk == "/data" else min(m, GiB)


def start_space_watch(job, bf, cancel, what, disk="/data"):
    """Vigila el espacio libre mientras se envia o descomprime. Si baja del margen,
    lo para todo antes de que la PS5 se quede sin sitio. Devuelve un Event para pararlo."""
    done = threading.Event()
    margin = margin_bytes(disk)
    where = "la PS5" if disk == "/data" else "el disco externo (%s)" % disk
    if margin <= 0:
        return done

    def loop():
        low_logged = False
        while not done.wait(15):
            free = free_space(bf, disk)
            if free is None:
                continue
            if free < margin:
                with LOCK:
                    left = max(0, int(job.get("total") or 0) - int(job.get("sent") or 0))
                    if disk == "/data":
                        job["need_bytes"] = int(max(0, left + margin - free)) or int(margin - free)
                    job["_stop"] = ("Parado para no llenar %s (%s): quedan %s libres y el margen "
                                    "es %s. Libera espacio y pulsa Reintentar; sigue donde iba."
                                    % (where, what, human(free), human(margin)))
                jlog(job, "ESPACIO: quedan %s libres (< %s). Paro %s." % (human(free), human(margin), what))
                cancel.set()
                return
            if free < margin * 2 and not low_logged:
                jlog(job, "Aviso: queda poco espacio en %s (%s libres)" % (where, human(free)))
                low_logged = True

    threading.Thread(target=loop, daemon=True).start()
    return done


STAMPS_FILE = os.path.join(DATA_DIR, "huellas.json")
STAMPS_LOCK = threading.Lock()


def stamps_check_console(job, bf, inc, srcs):
    """Antes de continuar un envio a medias: si el archivo del servidor ya no es el mismo (otro ETag, otra fecha o
    otro tamano), lo que hay a medias en la consola es de otro archivo y se borra para empezar de cero."""
    with STAMPS_LOCK:
        try:
            with open(STAMPS_FILE, encoding="utf-8") as fh:
                known = json.load(fh)
        except Exception:
            known = {}
        changed = False
        for s in srcs:
            if not hasattr(s, "stamp") or not s.name:
                continue
            key = "%s/%s" % (inc, s.name)
            new = s.stamp()
            if E.stamp_changed(known.get(key), new):
                part = key + ".ps5part"
                try:
                    if bf.exists(part):
                        bf.delete(part)
                        jlog(job, "%s: el archivo del servidor ha cambiado desde el último envío. Lo que había a "
                                  "medias en la PS5 no vale: empiezo desde cero." % s.name)
                except Exception as e:
                    jlog(job, "No pude borrar lo enviado a medias de %s: %s" % (s.name, e))
            if known.get(key) != new:
                known[key] = new
                changed = True
        if changed:
            try:
                _save_json(STAMPS_FILE, dict(list(known.items())[-400:]))
            except Exception:
                pass


def adopt_previous(job, bf, inc, names):
    """Mueve a 'inc' las partes que otros trabajos ya mandaron (completas o a medias)."""
    root = posixpath.dirname(inc)
    try:
        dirs = [e["name"] for e in bf.listdir(root) if e.get("dir")]
    except Exception:
        return
    try:
        bf.mkdir(inc)
    except Exception:
        pass
    want = set(names) | {n + ".ps5part" for n in names}
    for d in dirs:
        path = "%s/%s" % (root, d)
        if path == inc:
            continue
        try:
            entries = bf.listdir(path)
        except Exception:
            continue
        for e in entries:
            if e["name"] in want and not bf.exists("%s/%s" % (inc, e["name"])):
                try:
                    bf.rename("%s/%s" % (path, e["name"]), "%s/%s" % (inc, e["name"]))
                    jlog(job, "Aprovecho lo ya enviado: %s" % e["name"])
                except Exception:
                    pass


def send_parts_parallel(job, cfg, srcs, inc, cancel, meter, set_sent):
    """Envia las partes de un comprimido, varias a la vez (cada una por su propia
    conexion FTP). En Wi-Fi, dos conexiones suman mas que una sola."""
    n = max(1, min(int(cfg.get("parallel_files", 2)), 4, len(srcs)))
    if n > 1:
        cfg = dict(cfg)
        cfg["buffer_mb"] = max(64, int(cfg.get("buffer_mb", 256)) // n)
    stop = threading.Event()          # se activa si cancelas o si una parte falla
    done = {}                         # parte -> bytes enviados
    errors = []
    lock = threading.Lock()
    pending = list(srcs)

    def relay_cancel():
        while not stop.is_set():
            if cancel.wait(0.5):
                stop.set()

    def progress(name, v):
        with lock:
            done[name] = v
            total = sum(done.values())
        set_sent(total)

    def phase():
        with lock:
            active = [s.name for s in srcs if 0 < done.get(s.name, 0) < max(1, s.size)]
        if active:
            setj(job, phase="Enviando " + " + ".join(active))

    def runner():
        while not stop.is_set():
            with lock:
                if not pending:
                    return
                s = pending.pop(0)
                done.setdefault(s.name, 0)
            try:
                hasher = part_hasher(job, s)
                remote = "%s/%s" % (inc, s.name)

                def make(off, s=s, hasher=hasher):
                    it = s.stream(off, cfg, stop, meter)
                    return hasher.wrap(it, off) if hasher else it
                E.upload(cfg, remote, s.size, make,
                         lambda v, s=s: (progress(s.name, v), phase()),
                         stop, lambda msg: jlog(job, msg), local=local_of(s))
                verify_part(job, s, hasher,
                            on_bad=lambda remote=remote: E.Ftp(cfg).call(lambda f: f.delete(remote)), remote=remote)
                progress(s.name, max(0, s.size))
            except Exception as e:
                with lock:
                    errors.append(e)
                stop.set()
                return

    threading.Thread(target=relay_cancel, daemon=True).start()
    if n > 1:
        jlog(job, "Enviando %d partes a la vez" % n)
    threads = [threading.Thread(target=runner, daemon=True) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    stop.set()
    if cancel.is_set():
        raise E.Cancelled()
    real = [e for e in errors if not isinstance(e, E.Cancelled)]
    if real:
        raise real[0]
    if errors:
        raise errors[0]


def live_limit_bps():
    with LOCK:
        return float(SETTINGS.get("limit_mbps", 0) or 0) * 1024 * 1024


def transfer_job(job, srcs, cancel):
    cfg = cfg_snapshot()
    cfg["_log"] = lambda m: jlog(job, m)
    cfg["_limit_bps"] = live_limit_bps
    if job.get("raw"):
        return raw_job(job, srcs, cancel)
    if srcs[0].kind == "folder":
        if job.get("fmt") == "plain" and (os.path.isfile(os.path.join(srcs[0].path, "ampr_assets.index"))
                                         or os.path.isfile(os.path.join(srcs[0].path, "ampr_zstd.index"))):
            with LOCK:
                job["_plain_conv"] = True     # carpeta empaquetada en LZ4 -> carpeta normal
        return folder_job(job, srcs[0], cancel)
    names = [s.name for s in srcs]
    archives = [s for s in srcs if E.is_archive(s.name)]
    with LOCK:
        if job.get("fmt") == "plain" and len(srcs) == 1 and (
                srcs[0].name.lower().endswith(CONV_SRC_EXTS) or (archives and LZ4_NAME_RE.search(srcs[0].name))):
            job["_plain_conv"] = True     # imagen, .fpkg o LZ4 -> carpeta normal con Forge
    fmt = job_fmt(job)
    if fmt and len(srcs) == 1 and srcs[0].name.lower().endswith(CONV_SRC_EXTS):
        want = F.FORGE_FORMATS[fmt][1]
        if want and srcs[0].name.lower().endswith(want) and fmt not in ("lz4ffpkg", "zstdffpkg"):
            jlog(job, "Ya viene como %s: lo envío tal cual, sin convertir" % want)
        else:
            return pc_extract_job(job, srcs, cancel)
    if archives and (job_where(job) == "pc" or fmt or any(E.is_tar(a.name) for a in archives)):
        return pc_extract_job(job, srcs, cancel)
    m = E.SPLIT_RAW_RE.match(srcs[0].name)
    raw_split = (not archives and len(srcs) >= 1 and m
                 and all(E.SPLIT_RAW_RE.match(s.name) for s in srcs))
    known = all(s.size >= 0 for s in srcs)
    total = sum(s.size for s in srcs) if known else -1
    # Carpeta por conjunto de archivos (no por trabajo): si mandas luego las partes que faltaban
    # en otro trabajo, aprovecha lo que ya estaba en la consola.
    # Los comprimidos van al disco interno (se leen de ahí al descomprimir). Un archivo suelto, al disco del destino:
    # la consola no sabe «mover» de un disco a otro, y desde ahí colocarlo es solo cambiarle el nombre.
    joined = E.SPLIT_RAW_RE.match(srcs[0].name).group("base") if raw_split else srcs[0].name
    to_place = not archives and (raw_split or len(srcs) == 1) and not E.is_archive(joined)
    dest_disk = disk_of(job.get("dest") or cfg["dest"])
    disk = dest_disk if to_place else "/data"
    inc = "%s/incoming/%s" % (work_root(disk + "/"), E.safe_name(E.set_key(srcs[0].name)) or job["id"])
    meter = Meter()      # descarga (lo que entra al PC)
    up = Meter()         # envio a la PS5 (lo que importa)
    stop_speed = threading.Event()
    last_sent = {"v": None}
    sent_lock = threading.Lock()

    def set_sent(v):
        # Varias partes avisan a la vez y los avisos pueden llegar desordenados:
        # solo cuenta lo que supera el maximo ya visto (nunca dos veces lo mismo).
        with sent_lock:
            prev = last_sent["v"]
            if prev is not None and v <= prev:
                return
            if prev is not None and v - prev < 64 * 1024 * 1024:
                up(v - prev)
            last_sent["v"] = v
        setj(job, sent=v)

    def speed_loop():
        while not stop_speed.wait(1):
            setj(job, speed=up.rate(), dl_speed=meter.rate())

    threading.Thread(target=speed_loop, daemon=True).start()
    setj(job, status="enviando", total=total, sent=0)
    bf = E.BFpilot(cfg)

    adopt_previous(job, bf, inc, [s.name for s in srcs])
    stamps_check_console(job, bf, inc, srcs)
    check_duplicates_first(job, bf, E.title_id(srcs[0].name))

    # Comprobacion de espacio: lo que falta por enviar + margen. La descompresion la
    # vuelve a comprobar BFpilot antes de empezar (sabe lo que ocupa de verdad).
    free = free_space(bf, disk)
    if free is not None and total > 0:
        present = 0
        try:
            want = {s.name: s.size for s in srcs}
            for e in bf.listdir(inc):
                n = e.get("name", "")
                base = n[:-8] if n.endswith(".ps5part") else n
                if base in want:
                    present += min(int(e.get("size") or 0), max(0, want[base]))
        except Exception:
            pass
        remaining = max(0, total - present)
        margin = margin_bytes(disk)
        if remaining + margin > free:
            stop_speed.set()
            raise no_space(job, remaining, free,
                           "No hay sitio en la PS5: faltan por enviar %s, hay %s libres y dejo %s "
                           "de margen (Ajustes). Libera espacio y pulsa Reintentar."
                           % (human(remaining), human(free), human(margin)), disk)
        exact = archives_unpacked(job, archives) if archives else None
        if exact:
            # se sabe exacto lo que ocupa descomprimido: hacen falta los comprimidos y lo descomprimido a la vez
            jlog(job, "Descomprimido ocupará %s" % human(exact))
            if dest_disk != "/data":
                # se descomprime en el disco externo: los comprimidos ocupan en uno y el resultado en el otro
                free_d, margin_d = free_space(bf, dest_disk), margin_bytes(dest_disk)
                if free_d is not None and exact + margin_d > free_d:
                    stop_speed.set()
                    raise no_space(job, exact, free_d,
                                   "No cabe en la PS5: descomprimido ocupa %s, hay %s libres y dejo %s de margen. "
                                   "Libera espacio y pulsa Reintentar." % (human(exact), human(free_d), human(margin_d)),
                                   dest_disk)
            elif remaining + exact + margin > free:
                stop_speed.set()
                raise no_space(job, remaining + exact, free,
                               "No cabe en la PS5 para descomprimirlo allí: hay que enviar %s y descomprimido ocupa "
                               "%s más (mientras se descomprime están los dos), hay %s libres y dejo %s de margen. "
                               "Libera espacio, o elige «Descomprimir en el PC», que solo necesita los %s de lo "
                               "descomprimido." % (human(remaining), human(exact), human(free), human(margin),
                                                    human(exact)))
        elif archives and dest_disk == "/data":
            est = int(total * 5)
            if free - remaining - est < margin:
                jlog(job, "Ojo: el contenido descomprimido puede ocupar hasta ~5 veces el RAR (~%s) y no se "
                          "si cabra. Si al descomprimir baja del margen, lo paro y los RAR se quedan "
                          "en la PS5." % human(est))
        jlog(job, "Espacio libre en %s: %s" % ("la PS5" if disk == "/data" else disk, human(free)))
    watch = start_space_watch(job, bf, cancel, "el envio", disk)
    try:
        if archives or len(srcs) > 1 and not raw_split:
            # Volumenes de un archivo comprimido: cada uno a su sitio, separados
            send_parts_parallel(job, cfg, srcs, inc, cancel, meter, set_sent)
            return {"mode": "archive", "dir": inc, "first": E.first_volume(names)}
        if raw_split:
            # .001 .002 ... -> se unen en un solo archivo mientras se envian
            base_name = E.SPLIT_RAW_RE.match(srcs[0].name).group("base")
            if not known:
                raise E.PipeError("Para unir partes hace falta saber el tamano de cada una")
            remote = "%s/%s" % (inc, base_name)
            setj(job, phase="Enviando y uniendo %d partes en %s" % (len(srcs), base_name))
            jlog(job, "Uniendo %d partes en %s" % (len(srcs), base_name))
            E.upload(cfg, remote, total,
                     lambda off: E.concat_stream(srcs, off, cfg, cancel, meter),
                     lambda n: set_sent(n), cancel, lambda msg: jlog(job, msg))
            if E.is_archive(base_name):
                return {"mode": "archive", "dir": inc, "first": base_name}
            return {"mode": "file", "path": remote, "name": base_name}
        s = srcs[0]
        remote = "%s/%s" % (inc, s.name)
        setj(job, phase="Enviando %s" % s.name)
        hasher = part_hasher(job, s)

        def make(off):
            it = s.stream(off, cfg, cancel, meter)
            return hasher.wrap(it, off) if hasher else it
        E.upload(cfg, remote, s.size, make,
                 lambda n: set_sent(n), cancel, lambda msg: jlog(job, msg), local=local_of(s))
        verify_part(job, s, hasher, on_bad=lambda: E.Ftp(cfg).call(lambda f: f.delete(remote)), remote=remote)
        return {"mode": "file", "path": remote, "name": s.name}
    finally:
        stop_speed.set()
        watch.set()
        setj(job, speed=0.0, dl_speed=0.0)


# ---------------------------------------------------------------------------
# Envio "tal cual" (desde el explorador de la consola): sin descomprimir ni colocar
# ---------------------------------------------------------------------------

def raw_job(job, srcs, cancel):
    cfg = cfg_snapshot()
    cfg["_limit_bps"] = live_limit_bps
    dest = (job.get("dest") or cfg["dest"]).rstrip("/") or "/"
    total = sum(max(0, s.size) for s in srcs)
    up, meter = Meter(), Meter()
    state = {"base": 0, "last": 0}
    stop_speed = threading.Event()

    def speed_loop():
        while not stop_speed.wait(1):
            with LOCK:
                if job.get("verify_bytes") is None:
                    job.update(speed=up.rate(), dl_speed=meter.rate())
    threading.Thread(target=speed_loop, daemon=True).start()

    def prog(v):
        cur = state["base"] + v
        if cur > state["last"]:
            up(cur - state["last"])
            state["last"] = cur
        setj(job, sent=cur)
    setj(job, status="enviando", total=total if total > 0 else -1, sent=0)
    placed = []
    try:
        for s in srcs:
            target = dest + "/" + s.name
            if s.kind == "folder":
                setj(job, phase="Enviando carpeta: %s" % s.name)
                sent, skipped, resumed = E.upload_tree(dict(cfg, _memo_dir=SENT_DIR), s, target, cancel, lambda m: jlog(job, m),
                                                       lambda v, rel: prog(v))
                jlog(job, "Carpeta enviada: %d archivos nuevos, %d ya estaban iguales, %d continuados"
                     % (sent, skipped, resumed))
            else:
                setj(job, phase="Enviando %s" % s.name)
                if job.get("direct_pkg"):
                    send_direct_pkg(job, cfg, s, target, cancel, meter, prog)
                else:
                    E.upload(cfg, target, s.size, lambda off, s=s: s.stream(off, cfg, cancel, meter),
                             prog, cancel, lambda m: jlog(job, m), local=local_of(s))
            state["base"] += max(0, s.size)
            placed.append(target)
    finally:
        stop_speed.set()
        setj(job, speed=0.0, dl_speed=0.0, verify_bytes=None)
    return {"mode": "done", "placed": placed, "game": False}


def send_direct_pkg(job, cfg, src, target, cancel, meter, progress):
    staging = posixpath.join(posixpath.dirname(target), ".ps5directo-%s.ps5part" % job["id"])
    digest = None

    def stream(offset):
        nonlocal digest
        digest = hashlib.sha256()
        setj(job, phase="Enviando %s" % src.name, verify_bytes=None)
        for block in src.stream(offset, cfg, cancel, meter):
            digest.update(block)
            yield block

    def verify(ftp, path):
        setj(job, phase="Verificando SHA-256 en la PS5", speed=0.0, dl_speed=0.0, verify_bytes=0)
        received = hashlib.sha256()
        checked = 0

        def feed(block):
            nonlocal checked
            if cancel.is_set():
                raise E.Cancelled()
            received.update(block)
            checked += len(block)
            setj(job, verify_bytes=checked)

        ftp.retrbinary("RETR " + path, feed, E.MiB)
        if digest is None or received.digest() != digest.digest():
            raise E.UploadVerificationError("La copia en la PS5 no coincide con el archivo descargado (SHA-256).")
        jlog(job, "SHA-256 verificado en la PS5.")

    try:
        E.upload(cfg, target, src.size, stream, progress, cancel, lambda m: jlog(job, m),
                 resume=False, verify=verify, staging=staging)
    except Exception:
        if digest is not None:
            try:
                E.Ftp(cfg).call(lambda ftp: ftp.sendcmd("DELE " + staging))
            except Exception:
                jlog(job, "No se pudo retirar el archivo temporal: %s" % staging)
        raise


# ---------------------------------------------------------------------------
# Historial (pestana Actividad)
# ---------------------------------------------------------------------------

HISTORY_FILE = os.path.join(DATA_DIR, "history.json")
HISTORY_LOCK = threading.Lock()


def record_history(job):
    try:
        with HISTORY_LOCK:
            try:
                with open(HISTORY_FILE, encoding="utf-8") as f:
                    hist = json.load(f)
            except Exception:
                hist = []
            hist.append({
                "t": time.time(), "id": job["id"], "title": job.get("title") or "",
                "status": job.get("status"), "size": job.get("total", -1),
                "result": job.get("result") or [], "error": job.get("error") or "",
                "secs": int(time.time() - float(job.get("started") or job.get("created") or time.time())),
                "where": "raw" if job.get("raw") else "keep" if job.get("where") == "keep" else ("pc" if (job.get("info") or {}).get("mode") == "pcx" else "ps5"),
                "dest": job.get("dest") or "",
                # para "Descargar de nuevo" desde el historial
                "redo": {"lines": list(job.get("orig_lines") or job.get("lines") or []), "where": job.get("where") or "",
                         "raw": bool(job.get("raw")), "direct_pkg": bool(job.get("direct_pkg")), "fmt": job.get("fmt") or "", "comp": job.get("comp") or "",
                         "alembic": job.get("alembic") or "",
                         "emu": job.get("emu") or None, "rec_ver": job.get("rec_ver") or None, "exact_name": job.get("exact_name") or "",
                         "fmt_set": bool(job.get("fmt_set")), "pcdir": job.get("pcdir") or "", "keep_steps": job.get("keep_steps") or ""},
            })
            _save_json(HISTORY_FILE, hist[-500:])
        if job.get("status") == "hecho":
            torrent_cleanup(job)
            EMU_MINE["t"] = 0.0 if job.get("emu") or job.get("rec_ver") else EMU_MINE["t"]
            if job.get("after_put"):
                threading.Thread(target=inst_after, args=(job,), daemon=True).start()
            if job.get("emu_tmp"):
                threading.Thread(target=emu_tmp_tidy, daemon=True).start()
            lt_ = job.get("learn_tid")
            if lt_:
                threading.Thread(target=mine_learn, args=(lt_,), daemon=True).start()
            rv = job.get("rec_ver")
            if rv:
                vers = _emu_vers()
                vers[rv["id"]] = rv["tag"]
                _save_json(EMU_VER_FILE, vers)
                console_vers_mark(rv["id"], rv["tag"])
        title = job.get("title") or "Transferencia"
        link = {"tab": "Transfers", "job": job["id"]}
        if job.get("status") == "hecho":
            notify("ok", "Terminado: %s" % title, ", ".join(job.get("result") or [])[:300], link)
            ps5_toast("PS5 Directo: listo %s" % title)
        elif job.get("status") == "error":
            notify("err", "Error: %s" % title, job.get("error") or "", link)
            ps5_toast("PS5 Directo: error en %s" % title)
    except Exception:
        traceback.print_exc()


NOTIF_FILE = os.path.join(DATA_DIR, "notifications.json")
NOTIF_LOCK = threading.Lock()
NOTIFS = []          # lo mas nuevo primero


def load_notifs():
    try:
        with open(NOTIF_FILE, encoding="utf-8") as f:
            NOTIFS[:] = json.load(f)[:100]
    except Exception:
        pass


def save_notifs():
    with NOTIF_LOCK:
        data = list(NOTIFS)
    try:
        _save_json(NOTIF_FILE, data)
    except Exception:
        pass


def notify(level, title, body="", link=None, key=None):
    """Aviso para la campana. level: ok, info, warn, err. key evita repetir el mismo aviso."""
    with NOTIF_LOCK:
        if key and any(n.get("key") == key for n in NOTIFS):
            return
        NOTIFS.insert(0, {"id": secrets.token_hex(4), "t": time.time(), "level": level, "title": title,
                          "body": (body or "")[:600], "link": link, "key": key, "read": False})
        del NOTIFS[100:]
    save_notifs()


def read_history():
    try:
        with open(HISTORY_FILE, encoding="utf-8") as f:
            return list(reversed(json.load(f)))
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Explorador de archivos de la consola
# ---------------------------------------------------------------------------

FMOP = {"busy": False, "op": "", "current": "", "items_done": 0, "items_total": 0,
        "bytes_done": 0, "bytes_total": 0, "error": "", "message": "", "t0": 0.0, "local": ""}
FM_CANCEL = threading.Event()


def fm_clean(path):
    path = "/" + "/".join(x for x in str(path or "/").replace("\\", "/").split("/") if x and x != ".")
    if ".." in path.split("/"):
        raise E.PipeError("Ruta no valida")
    return path


# ---- Guardia de la consola: lo que PS5 Directo puede cambiar -----------------------------------------------
# Todo lo que viene de fuera (el explorador, el destino de un envío, la Biblioteca, el móvil, la extensión...) pasa
# por aquí antes de escribir, mover, renombrar, borrar o cambiar permisos en la consola. Solo /data y los discos
# USB o ampliados; dentro de estos, nunca lo que gestiona la propia consola (user/, system*/). Y las carpetas clave
# no se borran, ni se mueven ni se renombran enteras. Lo interno (copias, payloads seguros, arreglo de YouTube) usa
# sus propias rutas fijas y no pasa por aquí.
_ZONE_RX = re.compile(r"^/(data|mnt/(usb|ext)\d+)(/|$)")
_SYS_IN_DRIVE_RX = re.compile(r"^/mnt/(usb|ext)\d+/(user|system[^/]*|sce_[^/]*)(/|$)", re.I)
_PINNED_RX = re.compile(r"^/(data(/(homebrew|etaHEN|pldmgr|ps5_autoloader|ps5directo|shadowmount))?|mnt|mnt/(usb|ext)\d+(/homebrew)?)$", re.I)


def console_guard(path, change=False):
    """Ruta limpia si se puede escribir en ella; si no, PipeError con el motivo. change=True: la propia ruta se va a
    borrar, mover, renombrar o cambiar de permisos (entonces tampoco vale una carpeta clave)."""
    p = fm_clean(path)
    if not _ZONE_RX.match(p) or _SYS_IN_DRIVE_RX.match(p):
        raise E.PipeError("Por seguridad, PS5 Directo solo cambia cosas en /data y en los discos USB o ampliados. "
                          "%s es de la propia consola: tocarlo podría dejarla sin arrancar o con datos dañados." % p)
    if change and _PINNED_RX.match(p):
        raise E.PipeError("Por seguridad no borro, muevo ni renombro %s entera: es una carpeta clave (tus títulos, "
                          "el jailbreak o PS5 Directo dependen de ella). Puedes hacerlo con lo que hay dentro." % p)
    return p


def safe_dest(dest):
    """Destino de un envío: dentro de /data o de un disco, limpio (sin «..»)."""
    d = console_guard((str(dest or "").strip() or "/data/homebrew"))
    return d.rstrip("/") or "/data/homebrew"


def fm_list(path):
    cfg = cfg_snapshot()
    path = fm_clean(path)
    bf = E.BFpilot(cfg)
    out = {"path": path, "entries": [], "free": None, "total": None, "via": "bfpilot"}
    if bf.alive():
        ents = bf.listdir(path)
        out["entries"] = [{"name": e.get("name"), "dir": bool(e.get("dir")), "size": e.get("size"),
                           "mtime": e.get("mtime"), "mode": e.get("mode")} for e in ents]
        try:
            st = bf._req("GET", "/api/fs/stat", {"path": path})
            out["free"] = st.get("availableBytes")
            out["total"] = st.get("usableTotalBytes") or st.get("totalBytes")
        except Exception:
            pass
    else:
        out["via"] = "ftp"
        f = E.Ftp(cfg).connect()
        try:
            try:
                lst = E.ftp_listdir(f, path)
            except ftplib.error_perm as e:
                if str(e).startswith("550"):
                    raise E.PipeError("La carpeta %s no existe en la consola (todavía no hay nada ahí)." % path)
                raise
            for name, x in lst:
                out["entries"].append({"name": name, "dir": x["type"] == "dir", "size": x["size"],
                                       "mtime": x["mtime"], "mode": x["mode"]})
        finally:
            try:
                f.quit()
            except Exception:
                pass
    out["entries"].sort(key=lambda e: (not e["dir"], (e["name"] or "").lower()))
    return out


def fm_bf():
    bf = E.BFpilot(cfg_snapshot())
    if not bf.alive():
        raise E.PipeError("BFpilot no responde: cargalo para copiar, mover, borrar o calcular tamanos")
    return bf


def fm_bf_opt():
    """BFpilot si esta cargado, o None (entonces se hace por FTP)."""
    bf = E.BFpilot(cfg_snapshot())
    return bf if bf.alive() else None


# ---- lo mismo por FTP, para cuando BFpilot no esta cargado -------------------

def _ftp_entries(f, path):
    """[(nombre, es_carpeta, tamano)] de una carpeta remota."""
    return [(n, x["type"] == "dir", x["size"]) for n, x in E.ftp_listdir(f, path)]


def _ftp_kind(f, path):
    """'dir', 'file' o None."""
    parent, name = posixpath.dirname(path) or "/", posixpath.basename(path)
    try:
        for n, d, _ in _ftp_entries(f, parent):
            if n == name:
                return "dir" if d else "file"
    except Exception:
        pass
    return None


def _ftp_walk(f, root, cancel=None):
    """(archivos [(ruta, rel, tamano)], carpetas [rel]) de una carpeta, de arriba abajo."""
    files, dirs = [], []
    stack = [""]
    while stack:
        if cancel is not None and cancel.is_set():
            raise E.Cancelled()
        rel = stack.pop()
        cur = root + ("/" + rel if rel else "")
        for n, d, sz in _ftp_entries(f, cur):
            r = (rel + "/" + n).lstrip("/")
            if d:
                dirs.append(r)
                stack.append(r)
            else:
                files.append((cur + "/" + n, r, sz))
    return files, dirs


def ftp_du(cfg, path):
    def go(f):
        k = _ftp_kind(f, path)
        if k == "file":
            return int(f.size(path) or 0)
        files, _ = _ftp_walk(f, path)
        return sum(sz for _, _, sz in files)
    return E.Ftp(cfg).call(go)


def ftp_rmtree(cfg, path, cancel, on_item=None):
    def go(f):
        k = _ftp_kind(f, path)
        if k is None:
            return
        if k == "file":
            f.delete(path)
            return
        files, dirs = _ftp_walk(f, path, cancel)
        for i, (rp, _, _) in enumerate(files):
            if cancel.is_set():
                raise E.Cancelled()
            if on_item:
                on_item(rp, i, len(files))
            f.delete(rp)
        for d in sorted(dirs, key=lambda x: -x.count("/")):
            f.rmd(path + "/" + d)
        f.rmd(path)
    E.Ftp(cfg).call(go)


def ftp_chmod_tree(cfg, path, cancel):
    def go(f):
        n = 1
        f.sendcmd("SITE CHMOD 777 " + path)
        if _ftp_kind(f, path) == "dir":
            files, dirs = _ftp_walk(f, path, cancel)
            for d in dirs:
                f.sendcmd("SITE CHMOD 777 %s/%s" % (path, d))
            for rp, _, _ in files:
                if cancel.is_set():
                    raise E.Cancelled()
                f.sendcmd("SITE CHMOD 777 " + rp)
            n += len(files) + len(dirs)
        return n
    return E.Ftp(cfg).call(go)


def ftp_relay_copy(cfg, src, target, cancel, progress):
    """Copia dentro de la consola pasando por el PC (sin BFpilot): lee por una conexion FTP
    y escribe por otra. progress(bytes_hechos, bytes_totales, ruta_actual)."""
    a = E.Ftp(cfg).connect()
    b = E.Ftp(cfg).connect()
    try:
        k = _ftp_kind(a, src)
        if k is None:
            raise E.PipeError("No existe %s" % src)
        if k == "file":
            files, dirs = [(src, "", int(a.size(src) or 0))], []
        else:
            files, dirs = _ftp_walk(a, src, cancel)
            E.Ftp.mkdirs(b, target)
            for d in dirs:
                E.Ftp.mkdirs(b, target + "/" + d)
        total = sum(sz for _, _, sz in files)
        done = 0
        for rp, rel, sz in files:
            if cancel.is_set():
                raise E.Cancelled()
            dst = target + ("/" + rel if rel else "")
            E.Ftp.mkdirs(b, posixpath.dirname(dst))
            cr = a.transfercmd("RETR " + rp)
            cw = b.transfercmd("STOR " + dst)
            try:
                while True:
                    if cancel.is_set():
                        raise E.Cancelled()
                    chunk = cr.recv(E.MiB)
                    if not chunk:
                        break
                    cw.sendall(chunk)
                    done += len(chunk)
                    progress(done, total, rp)
            finally:
                cr.close()
                cw.close()
            a.voidresp()
            b.voidresp()
            got = E.Ftp.size(b, dst)
            if got is not None and got != sz:
                raise E.PipeError("La copia de %s salio incompleta (%s de %s)" % (rp, got, sz))
    finally:
        for f in (a, b):
            try:
                f.quit()
            except Exception:
                pass


# ---- operaciones largas con progreso -----------------------------------------

OP_DONE = {"copy": "Copiado", "move": "Movido", "delete": "Borrado", "download": "Descargado al PC",
           "chmod": "Permisos puestos", "extract": "Extraído"}
OP_FAIL = {"copy": "Error al copiar", "move": "Error al mover", "delete": "Error al borrar",
           "download": "Error al descargar", "chmod": "Error al poner permisos", "extract": "Error al extraer"}


def _fm_start(op, items_total, fn, where=None, names=None):
    with LOCK:
        if FMOP["busy"]:
            raise E.PipeError("Ya hay una operacion en marcha en el explorador")
        FMOP.update(busy=True, op=op, current="", items_done=0, items_total=items_total, bytes_done=0,
                    bytes_total=0, error="", message="", t0=time.time(), local="")
    FM_CANCEL.clear()
    what = ", ".join((names or [])[:3]) + ("…" if names and len(names) > 3 else "")
    link = {"tab": "Files", "path": where} if where else None

    def run():
        try:
            fn()
            with LOCK:
                if not FMOP["message"]:
                    FMOP["message"] = "Hecho"
                msg = FMOP["message"]
            if time.time() - FMOP["t0"] > 8 or op in ("extract",):
                notify("ok", "%s: %s" % (OP_DONE.get(op, op), what) if what else OP_DONE.get(op, op),
                       msg if msg != "Hecho" else "", link)
        except E.Cancelled:
            with LOCK:
                FMOP["error"] = "Cancelado"
        except Exception as e:
            traceback.print_exc()
            with LOCK:
                FMOP["error"] = conn_error_text(e)
            notify("err", "%s: %s" % (OP_FAIL.get(op, op), what) if what else OP_FAIL.get(op, op),
                   str(e), link)
        finally:
            with LOCK:
                FMOP["busy"] = False
    threading.Thread(target=run, daemon=True).start()


def _names_in(path):
    try:
        return {e["name"]: e["dir"] for e in fm_list(path)["entries"]}
    except Exception:
        return {}


def _free_name(name, taken):
    """'juego' -> 'juego (2)'; 'a.zip' -> 'a (2).zip'."""
    base, ext = name, ""
    m = re.match(r"^(.*?)(\.[A-Za-z0-9]{1,5})$", name)
    if m and m.group(1):
        base, ext = m.group(1), m.group(2)
    k = 2
    while "%s (%d)%s" % (base, k, ext) in taken:
        k += 1
    return "%s (%d)%s" % (base, k, ext)


def fm_conflicts(srcs, dst):
    dst = fm_clean(dst)
    have = _names_in(dst)
    out = []
    for s in srcs:
        s = fm_clean(s)
        n = posixpath.basename(s)
        if n in have:
            out.append({"name": n, "dir": have[n], "same": posixpath.dirname(s) == dst})
    return out


def fm_paste(op, srcs, dst, mode="replace"):
    """mode: replace (reemplaza archivos / combina carpetas), skip, keepboth."""
    dst = console_guard(dst)
    srcs = [console_guard(x, change=True) if op == "move" else fm_clean(x) for x in srcs]
    if mode not in ("replace", "skip", "keepboth"):
        mode = "replace"
    for s in srcs:
        if dst == s or dst.startswith(s + "/"):
            raise E.PipeError("No se puede %s una carpeta dentro de si misma" % ("mover" if op == "move" else "copiar"))
    cfg = cfg_snapshot()
    bf = fm_bf_opt()

    def bf_job(kind, s, d, overwrite):
        bf._req("POST", "/api/fs/" + kind, form={"src": s, "dst": d, "overwrite": "1" if overwrite else "0"})
        while True:
            time.sleep(0.7)
            if FM_CANCEL.is_set():
                try:
                    bf._req("GET", "/api/fs/job/cancel")
                except Exception:
                    pass
            j = bf._req("GET", "/api/fs/job/status")
            with LOCK:
                FMOP.update(bytes_done=int(j.get("copiedBytes") or 0), bytes_total=int(j.get("totalBytes") or 0),
                            current=j.get("current") or s)
            if not j.get("busy"):
                if j.get("error"):
                    raise E.PipeError(j["error"])
                break
        if FM_CANCEL.is_set():
            raise E.Cancelled()

    def relay(s, target):
        def prog(done, total, cur):
            with LOCK:
                FMOP.update(bytes_done=done, bytes_total=total, current=cur)
        ftp_relay_copy(cfg, s, target, FM_CANCEL, prog)

    def work():
        taken = set(_names_in(dst))
        for i, s in enumerate(srcs):
            if FM_CANCEL.is_set():
                raise E.Cancelled()
            name = posixpath.basename(s)
            same_dir = posixpath.dirname(s) == dst
            with LOCK:
                FMOP.update(current=s, items_done=i, bytes_done=0, bytes_total=0)
            if op == "move" and same_dir:
                continue
            new = name
            if name in taken:
                if mode == "skip":
                    continue
                if mode == "keepboth" or same_dir:
                    new = _free_name(name, taken)
            taken.add(new)
            target = dst.rstrip("/") + "/" + new
            if bf is not None:
                if new == name:
                    bf_job(op, s, dst, mode == "replace")
                else:
                    # BFpilot copia con el mismo nombre: a una carpeta temporal y luego se renombra
                    tmp = "%s/.ps5d-%s" % (dst.rstrip("/"), secrets.token_hex(3))
                    bf.mkdir(tmp)
                    try:
                        bf_job(op, s, tmp, False)
                        bf.rename(tmp + "/" + name, target)
                    finally:
                        try:
                            bf.delete(tmp)
                        except Exception:
                            pass
            else:
                if op == "move":
                    try:
                        E.Ftp(cfg).call(lambda f: f.rename(s, target))
                        continue
                    except Exception:
                        pass            # otro disco o ya existe: copia y luego borra
                relay(s, target)
                if op == "move":
                    ftp_rmtree(cfg, s, FM_CANCEL)
        with LOCK:
            FMOP["items_done"] = len(srcs)
    _fm_start(op, len(srcs), work, where=dst, names=[posixpath.basename(x) for x in srcs])


# ---------------------------------------------------------------------------
# Papelera en la consola: lo borrado (y la copia vieja al reemplazar) se aparta en una carpeta del mismo disco,
# se puede recuperar unos dias y luego se borra solo. Apartar es instantaneo, pero no libera espacio.
# ---------------------------------------------------------------------------

TRASH_FILE = os.path.join(DATA_DIR, "papelera.json")
TRASH_LOCK = threading.Lock()


def trash_root(path):
    m = re.match(r"^(/mnt/(?:ext|usb)\d+)(/|$)", path)
    if m:
        return m.group(1) + "/ps5directo-papelera"
    if path.startswith("/data/"):
        return "/data/ps5directo/papelera"
    return None


def trash_load():
    try:
        with open(TRASH_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return []


def trash_save(items):
    _save_json(TRASH_FILE, items)


def _rename_console(src, dst):
    bf = E.BFpilot(cfg_snapshot())
    if bf.alive():
        bf.mkdir(posixpath.dirname(dst))
        bf.rename(src, dst)
    else:
        def go(f):
            E.Ftp.mkdirs(f, posixpath.dirname(dst))
            f.rename(src, dst)
        E.Ftp(cfg_snapshot()).call(go)


def trash_move(path, why="borrado", size=None):
    """Aparta path en la papelera. True si se pudo (si no, quien llama lo borra del todo)."""
    root = trash_root(path)
    if not root or not SETTINGS.get("trash_on", True) or path.startswith(root):
        return False
    tid = "%d%s" % (int(time.time() * 1000), secrets.token_hex(2))
    dst = "%s/%s__%s" % (root, tid, posixpath.basename(path.rstrip("/")))
    try:
        _rename_console(path, dst)
    except Exception as e:
        print("Papelera: no pude apartar %s: %s" % (path, e))
        return False
    with TRASH_LOCK:
        items = trash_load()
        items.append({"id": tid, "orig": path, "at": dst, "t": time.time(), "why": why, "size": size})
        trash_save(items)
    return True


def _delete_console(path, cancel=None):
    bf = E.BFpilot(cfg_snapshot())
    if bf.alive():
        bf.delete(path, cancel)
    else:
        ftp_rmtree(cfg_snapshot(), path, cancel or threading.Event())


def trash_delete(ids=None, older_than=None):
    """Borra del todo lo de la papelera (todo, unos ids o lo mas viejo que older_than). Devuelve cuantos."""
    with TRASH_LOCK:
        items = trash_load()
    gone = []
    for it in items:
        if ids is not None and it["id"] not in ids:
            continue
        if older_than is not None and it["t"] > older_than:
            continue
        try:
            _delete_console(it["at"])
            gone.append(it["id"])
        except Exception as e:
            print("Papelera: no pude borrar %s: %s" % (it["at"], e))
    with TRASH_LOCK:
        trash_save([x for x in trash_load() if x["id"] not in gone])
    return len(gone)


def trash_restore(tid):
    with TRASH_LOCK:
        it = next((x for x in trash_load() if x["id"] == tid), None)
    if not it:
        raise E.PipeError("Ya no está en la papelera")
    cfg = cfg_snapshot()
    exists = E.BFpilot(cfg).exists(it["orig"]) if E.BFpilot(cfg).alive() else \
        E.Ftp(cfg).call(lambda f: _ftp_isdir(f, it["orig"]) or E.Ftp.size(f, it["orig"]) is not None)
    if exists:
        raise E.PipeError("En %s ya hay otra cosa: muévela o bórrala antes de recuperar esta." % it["orig"])
    _rename_console(it["at"], it["orig"])
    with TRASH_LOCK:
        trash_save([x for x in trash_load() if x["id"] != tid])
    return it["orig"]


def trash_list():
    items = trash_load()
    # quitar de la lista lo que ya no esta (borrado a mano, otra consola...)
    try:
        roots = sorted({posixpath.dirname(x["at"]) for x in items})

        def names(f):
            out = set()
            for r in roots:
                try:
                    out |= {r + "/" + n for n, v in E.ftp_listdir(f, r)}
                except ftplib.all_errors:
                    if disk_of(r) != "/data":       # un USB o disco que ahora no está conectado: sigue en la lista
                        out |= {x["at"] for x in items if posixpath.dirname(x["at"]) == r}
            return out
        if roots:
            have = E.Ftp(cfg_snapshot()).call(names)
            if any(x["at"] not in have for x in items):
                with TRASH_LOCK:
                    items = [x for x in trash_load() if x["at"] in have]
                    trash_save(items)
    except Exception:
        pass
    days = int(SETTINGS.get("trash_days") or 7)
    for it in items:
        it["left_days"] = max(0, round(days - (time.time() - it["t"]) / 86400, 1))
    return sorted(items, key=lambda x: -x["t"])


def trash_tidy():
    """Borra lo que lleve en la papelera mas de los dias elegidos (si la consola contesta)."""
    days = int(SETTINGS.get("trash_days") or 7)
    if trash_load():
        trash_delete(older_than=time.time() - days * 86400)


def trash_make_room(need, bf=None, disk="/data"):
    """Si no hay sitio para `need` bytes en ese disco, vacia su papelera empezando por lo mas viejo."""
    items = sorted((x for x in trash_load() if disk_of(x["at"]) == disk), key=lambda x: x["t"])
    if not items:
        return
    try:
        free = free_space(bf or E.BFpilot(cfg_snapshot()), disk)
    except Exception:
        return
    for it in items:
        if free is None or free >= need:
            return
        trash_delete(ids=[it["id"]])
        try:
            free = free_space(bf or E.BFpilot(cfg_snapshot()), disk)
        except Exception:
            return


def fm_delete(paths, trash=False):
    paths = [console_guard(x, change=True) for x in paths]
    if trash and SETTINGS.get("trash_on", True):
        rest = [p for p in paths if not trash_move(p)]
        if not rest:
            with LOCK:
                if FMOP["busy"]:
                    return                  # hay una copia en marcha: su progreso no se toca
                FMOP.update(busy=False, op="delete", items_done=len(paths), items_total=len(paths), error="",
                            message="En la papelera: se puede recuperar unos días (Espacio › Papelera)")
            return
        paths = rest
    for p in paths:
        if p.count("/") < 2:
            raise E.PipeError("Por seguridad no borro carpetas de primer nivel (%s)" % p)
    bf = fm_bf_opt()
    cfg = cfg_snapshot()

    def free_now():
        if bf is None:
            return None
        try:
            return int(bf._req("GET", "/api/fs/stat", {"path": paths[0].rsplit("/", 1)[0] or "/"},
                               timeout=8).get("availableBytes") or 0)
        except Exception:
            return None

    def work():
        start = free_now()
        last = {"t": 0.0}

        def tick():
            # Borrar un juego grande tarda: ensenamos lo que se va liberando para que se vea que avanza
            if start is None or time.time() - last["t"] < 3:
                return
            last["t"] = time.time()
            now = free_now()
            if now is not None:
                with LOCK:
                    FMOP["bytes_done"] = max(0, now - start)
                    FMOP["message"] = ""
        for i, p in enumerate(paths):
            if FM_CANCEL.is_set():
                raise E.Cancelled()
            with LOCK:
                FMOP.update(current=p, items_done=i)
            if bf is not None:
                bf.delete(p, FM_CANCEL, on_tick=tick)
            else:
                ftp_rmtree(cfg, p, FM_CANCEL,
                           lambda rp, k, n: FMOP.update(current=rp))
        tick()
        with LOCK:
            FMOP["items_done"] = len(paths)
            if FMOP["bytes_done"]:
                FMOP["message"] = "Hecho: liberados %s" % human(FMOP["bytes_done"])
    _fm_start("delete", len(paths), work, where=posixpath.dirname(paths[0]) if paths else None,
              names=[posixpath.basename(x) for x in paths])


def fm_du(path):
    path = fm_clean(path)
    bf = fm_bf_opt()
    if bf is not None:
        return bf.du(path, timeout=300)
    return ftp_du(cfg_snapshot(), path)


def fm_extract(src, folder, password="", exists="keepboth"):
    """Descomprime un .rar/.7z/.zip que ya esta en la consola, en una carpeta a su lado."""
    src = console_guard(src)             # se descomprime a su lado: tiene que poder escribirse ahí
    bf = E.BFpilot(cfg_snapshot())
    if not bf.alive():
        raise E.PipeError("Descomprimir en la consola necesita BFpilot cargado en la PS5")
    parent, name = posixpath.dirname(src) or "/", posixpath.basename(src)
    if not E.is_archive(name):
        raise E.PipeError("Eso no es un comprimido (.rar, .7z o .zip)")
    have = _names_in(parent)
    # de un .part3.rar o un .7z.002 se extrae desde el primero
    group = [n for n in have if not have[n] and E.set_key(n) == E.set_key(name) and E.is_archive(n)]
    first = E.first_volume(group or [name]) or name
    src = parent.rstrip("/") + "/" + first
    folder = (folder or "").strip().strip("/")
    if not folder or "/" in folder or folder in (".", ".."):
        raise E.PipeError("Pon un solo nombre de carpeta, sin /")
    if folder in have:          # BFpilot no extrae sobre una carpeta que ya existe
        folder = _free_name(folder, set(have))
    dst = parent.rstrip("/") + "/" + folder

    def work():
        with LOCK:
            FMOP.update(current=first)

        def st(j):
            with LOCK:
                FMOP.update(bytes_done=int(j.get("bytesWritten") or 0), bytes_total=int(j.get("totalBytes") or 0),
                            current=j.get("current") or first)
        try:
            j = bf.extract(src, dst, password, FM_CANCEL, st)
        except E.PipeError as e:
            if E.is_password_error(str(e)):
                raise E.PipeError("Contraseña incorrecta o necesaria: vuelve a intentarlo con la contraseña")
            raise
        try:
            bf.fix_perms(dst, FM_CANCEL)
        except Exception:
            pass
        with LOCK:
            FMOP.update(items_done=1, message="Extraído en %s" % dst)
    _fm_start("extract", 1, work, where=parent, names=[first])


def pc_library_dir():
    """Carpeta del PC donde llega lo que bajas de la consola desde la Biblioteca. Siempre sale en
    Biblioteca > En tu PC."""
    d = (SETTINGS.get("pc_library_dir") or "").strip().strip('"')
    return d or os.path.join(downloads_dir(), "PS5 Directo", "Biblioteca")


def lib_scan_safe():
    try:
        library_start(False)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Lo archivado en el PC: lista con fecha, ruta y suma SHA-256 de cada archivo, para comprobar mas adelante que
# sigue entero (un disco que falla, una copia a medias...).
# ---------------------------------------------------------------------------

ARCH_FILE = os.path.join(DATA_DIR, "archivados.json")
ARCH_LOCK = threading.Lock()
ARCH_STATE = {}          # id -> {"busy", "pct", "msg"}


def _arch_load():
    try:
        with open(ARCH_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return []


def _arch_save(lst):
    _save_json(ARCH_FILE, lst)


def _sha256_file(path, cancel=None, on_bytes=None):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            if cancel is not None and cancel.is_set():
                raise E.Cancelled()
            b = fh.read(4 * 1024 * 1024)
            if not b:
                break
            h.update(b)
            if on_bytes:
                on_bytes(len(b))
    return h.hexdigest()


def arch_record(console_path, root_local, files):
    """Apunta lo archivado y calcula sus sumas en segundo plano (en un disco lento puede tardar)."""
    name = posixpath.basename(console_path)
    rec = {"id": secrets.token_hex(5), "t": time.time(), "name": name, "tid": E.title_id(name) or "",
           "console": console_path, "pc": os.path.join(root_local, name),
           "size": sum(sz or 0 for _, _, sz in files),
           "files": [{"rel": rel, "size": sz} for _, rel, sz in files], "state": "sumando", "checked": None}
    titles = (lib_load().get("titles") or {})
    if rec["tid"] and (titles.get(rec["tid"]) or {}).get("title"):
        rec["title"] = titles[rec["tid"]]["title"]
    with ARCH_LOCK:
        lst = _arch_load()
        lst.append(rec)
        _arch_save(lst)
    threading.Thread(target=_arch_hash, args=(rec["id"], root_local, False), daemon=True).start()


def _arch_hash(rid, root_local=None, verify=True):
    with ARCH_LOCK:
        rec = next((r for r in _arch_load() if r["id"] == rid), None)
    if not rec:
        return
    base = os.path.dirname(rec["pc"]) if root_local is None else root_local
    total = max(1, rec.get("size") or 1)
    st = ARCH_STATE.setdefault(rid, {})
    st.update(busy=True, pct=0, msg="Comprobando…" if verify else "Calculando las sumas…")
    done = {"n": 0}

    def tick(n):
        done["n"] += n
        st["pct"] = min(99, int(done["n"] * 100 / total))
    bad, missing = [], []
    try:
        for fe in rec["files"]:
            lp = os.path.join(base, *fe["rel"].split("/"))
            if not os.path.isfile(lp):
                missing.append(fe["rel"])
                continue
            if fe.get("size") is not None and os.path.getsize(lp) != fe["size"]:
                bad.append(fe["rel"])
                continue
            hx = _sha256_file(lp, on_bytes=tick)
            if verify and fe.get("sha256"):
                if hx != fe["sha256"]:
                    bad.append(fe["rel"])
            else:
                fe["sha256"] = hx
        state = "ok" if not bad and not missing else "mal"
        msg = ("Todo entero (%d archivos)" % len(rec["files"]) if state == "ok" else
               "%s%s" % ("Cambiados o dañados: %s. " % ", ".join(bad[:4]) if bad else "",
                         "Faltan: %s." % ", ".join(missing[:4]) if missing else ""))
    except Exception as e:
        state, msg = "error", str(e)
    with ARCH_LOCK:
        lst = _arch_load()
        for r in lst:
            if r["id"] == rid:
                if not verify:
                    r["files"] = rec["files"]
                r["state"] = state
                r["msg"] = msg
                r["checked"] = time.time()
        _arch_save(lst)
    st.update(busy=False, pct=100, msg=msg)
    if verify and state != "ok":
        notify("warn", "Archivado con problemas: %s" % (rec.get("title") or rec["name"]), msg, {"tab": "Library"})


def arch_list():
    with ARCH_LOCK:
        lst = _arch_load()
    out = []
    for r in sorted(lst, key=lambda x: x.get("t", 0), reverse=True):
        it = {k: r.get(k) for k in ("id", "t", "name", "title", "tid", "console", "pc", "size", "state", "msg", "checked")}
        it["n"] = len(r.get("files") or [])
        it["exists"] = os.path.exists(r.get("pc") or "")
        st = ARCH_STATE.get(r["id"]) or {}
        it["busy"] = bool(st.get("busy"))
        it["pct"] = st.get("pct", 0)
        out.append(it)
    return {"items": out}


def arch_verify_start(rid):
    if (ARCH_STATE.get(rid) or {}).get("busy"):
        return {"busy": True}
    threading.Thread(target=_arch_hash, args=(rid, None, True), daemon=True).start()
    return {"busy": True}


def arch_forget(rid):
    with ARCH_LOCK:
        lst = [r for r in _arch_load() if r["id"] != rid]
        _arch_save(lst)
    return {"ok": True}


def fm_download(paths, dest=None, scan=True, after=None):
    cfg = cfg_snapshot()
    paths = [fm_clean(x) for x in paths]
    root_local = dest or os.path.join(downloads_dir(), "PS5 Directo")

    def walk(rpath):
        """[(ruta remota, ruta relativa, tamano)] de un archivo o carpeta."""
        out = []
        base = posixpath.basename(rpath)
        listing = None
        try:
            listing = fm_list(rpath)["entries"]
        except Exception:
            listing = None
        if listing is None:
            return [(rpath, base, None)]
        stack = [(rpath, base, listing)]
        while stack:
            cur, rel, ents = stack.pop()
            for e in ents:
                rp, rr = cur + "/" + e["name"], rel + "/" + e["name"]
                if e["dir"]:
                    stack.append((rp, rr, fm_list(rp)["entries"]))
                else:
                    out.append((rp, rr, e.get("size")))
        return out

    def work():
        files = []
        for p in paths:
            parent = fm_list(posixpath.dirname(p) or "/")["entries"]
            ent = next((e for e in parent if e["name"] == posixpath.basename(p)), None)
            if ent and not ent["dir"]:
                files.append((p, posixpath.basename(p), ent.get("size")))
            else:
                files.extend(walk(p))
        total = sum(sz or 0 for _, _, sz in files)
        with LOCK:
            FMOP.update(items_total=len(files), bytes_total=total, local=root_local)
        done, chk = 0, [None]

        def same(rp, local, sz):              # una sola conexión para comprobar todo lo que ya estaba bajado
            for k in range(max(2, int(cfg.get("retries", 8)) + 1)):
                if FM_CANCEL.is_set():
                    raise E.Cancelled()
                try:
                    if chk[0] is None:
                        chk[0] = E.Ftp(cfg).connect()
                    return E.same_content(chk[0], rp, local, sz)
                except ftplib.all_errors as e:      # corte suelto, o la consola sin puertos libres un momento
                    drop()
                    err = e
                    time.sleep(min(10, k))
            raise E.PipeError("Conexión con la PS5 perdida: %s" % err)

        def drop():
            f, chk[0] = chk[0], None
            if f is not None:
                try:
                    f.close()
                except Exception:
                    pass
        for i, (rp, rel, sz) in enumerate(files):
            if FM_CANCEL.is_set():
                raise E.Cancelled()
            with LOCK:
                FMOP.update(current=rp, items_done=i)
            local = os.path.join(root_local, *rel.split("/"))
            if sz is not None and os.path.isfile(local) and os.path.getsize(local) == sz and \
                    same(rp, local, sz):
                done += sz              # ya estaba bajado, y es el mismo (no solo pesa igual)
                continue
            drop()
            base = done
            E.ftp_download(cfg, rp, local, FM_CANCEL, lambda n: FMOP.update(bytes_done=base + n), sz)
            done = base + (sz or 0)
        drop()
        with LOCK:
            FMOP.update(items_done=len(files), bytes_done=done,
                        message="Guardado en %s" % root_local)
        if after:
            after(files, root_local)
        if dest and scan:   # bajado a la carpeta de la Biblioteca: que salga ya en «En tu PC»
            threading.Thread(target=collection_scan, daemon=True).start()
    _fm_start("download", len(paths), work, names=[posixpath.basename(x) for x in paths])


def fm_chmod(paths):
    bf = fm_bf_opt()
    cfg = cfg_snapshot()
    paths = [console_guard(x) for x in paths]

    def work():
        changed = 0
        for i, p in enumerate(paths):
            with LOCK:
                FMOP.update(current=p, items_done=i)
            if bf is not None:
                c, _, _ = bf.fix_perms(p, FM_CANCEL)
            else:
                c = ftp_chmod_tree(cfg, p, FM_CANCEL)
            changed += c
        with LOCK:
            FMOP.update(items_done=len(paths), message="Permisos 777 puestos en %d elementos" % changed)
    _fm_start("chmod", len(paths), work)


PICK_SCRIPT = r'''
import json, sys, os
import tkinter as tk
from tkinter import filedialog
r = tk.Tk(); r.withdraw()
try:
    r.attributes("-topmost", True)
except Exception:
    pass
kind, title = sys.argv[1], sys.argv[2]
if kind == "folder":
    p = filedialog.askdirectory(title=title, mustexist=True)
    res = [p] if p else []
else:
    res = list(filedialog.askopenfilenames(title=title))
print(json.dumps([os.path.normpath(x) for x in res]))
'''


# ---------------------------------------------------------------------------
# Pestana Espacio: que ocupa sitio en la consola (grafico de quesitos + lista)
# ---------------------------------------------------------------------------

SPACE = {"busy": False, "root": "", "done": 0, "total": 0, "current": "", "result": None, "error": ""}
SPACE_CANCEL = threading.Event()
IMAGE_RE = re.compile(r"\.(exfat|ffpkg|ffpfsc?|ufs|img)$", re.I)
EXPAND = ("homebrew", "pkg")     # carpetas cuyo contenido se ensena elemento a elemento


def title_name(text):
    """Nombre del juego/app en un param.json (o None)."""
    try:
        j = json.loads(text)
    except Exception:
        m = re.search(r'"titleName"\s*:\s*"([^"]+)"', text or "")
        return m.group(1) if m else None
    lp = j.get("localizedParameters") or {}
    for lang in (lp.get("defaultLanguage"), "es-ES", "en-US", "en-GB"):
        if lang and isinstance(lp.get(lang), dict) and lp[lang].get("titleName"):
            return lp[lang]["titleName"]
    for v in lp.values():
        if isinstance(v, dict) and v.get("titleName"):
            return v["titleName"]
    return j.get("titleName")


def space_scan(root):
    cfg = cfg_snapshot()
    bf = E.BFpilot(cfg)
    if not bf.alive():
        raise E.PipeError("Para analizar el espacio hace falta BFpilot cargado en la PS5")
    root = fm_clean(root or "/data")
    st = bf._req("GET", "/api/fs/stat", {"path": root})
    total = int(st.get("usableTotalBytes") or st.get("totalBytes") or 0)
    free = int(st.get("availableBytes") or 0)
    work = []                                   # (ruta, nombre, es_carpeta, tamano_listado, grupo)
    for e in bf.listdir(root):
        path = "%s/%s" % (root.rstrip("/"), e["name"])
        if e.get("dir") and e["name"].lower() in EXPAND:
            for c in bf.listdir(path):
                work.append(("%s/%s" % (path, c["name"]), c["name"], bool(c.get("dir")), c.get("size") or 0,
                             e["name"].lower()))
        else:
            work.append((path, e["name"], bool(e.get("dir")), e.get("size") or 0, ""))
    extra = []
    if root == "/data":
        extra.append(("/user/app", "Instalado desde la PS5", True, 0, "system"))
    with LOCK:
        SPACE.update(total=len(work) + len(extra), done=0)
    items = []
    for i, (path, name, is_dir, lsize, group) in enumerate(work + extra):
        if SPACE_CANCEL.is_set():
            raise E.Cancelled()
        with LOCK:
            SPACE.update(done=i, current=path)
        size = bf.du(path, timeout=300) if is_dir else int(lsize or 0)
        if size is None:
            size = int(lsize or 0)
        it = {"path": path, "name": name, "size": size, "dir": is_dir, "group": group,
              "kind": "folder" if is_dir else "file", "title": None, "tid": None,
              "deletable": True, "notes": []}
        if group == "system":
            it.update(kind="system", deletable=False)
            it["notes"].append("Bórralos desde la consola: Ajustes > Almacenamiento")
        elif group == "homebrew":
            if is_dir and bf.exists(path + "/sce_sys/param.json"):
                txt = bf.read_text(path + "/sce_sys/param.json")
                it.update(kind="app", title=title_name(txt), tid=E.title_id(txt) or E.title_id(name))
            elif IMAGE_RE.search(name):
                it.update(kind="image", tid=E.title_id(name))
            elif is_dir:
                it["kind"] = "incomplete"
                it["notes"].append("No tiene sce_sys: no es una app completa (¿envío cortado o copia a medias?)")
        elif group == "pkg":
            it["kind"] = "pkg"
            it["notes"].append("Instalador .pkg: si ya está instalado, se puede borrar")
        elif root == "/data" and name == "ps5directo":
            it["kind"] = "leftover"
            it["notes"].append("Restos de envíos de PS5 Directo")
        elif root == "/data" and is_dir:
            it["kind"] = "data"
            it["notes"].append("Datos de payloads o ajustes: bórralo solo si sabes qué es")
        if re.search(r"\.(ps5part|ava-part|part|tmp)$", name, re.I):
            it["kind"] = "leftover"
            it["notes"].append("Archivo a medias de un envío")
        if is_dir and 0 < size < 1024 * 1024 and group == "homebrew":
            it["notes"].append("Casi vacía (%s)" % human(size))
        items.append(it)
    # el mismo juego dos veces (por ejemplo la carpeta y la imagen convertida a lz4)
    by_tid = {}
    for it in items:
        if it["tid"]:
            by_tid.setdefault(it["tid"].upper(), []).append(it)
    for tid, lst in by_tid.items():
        if len(lst) > 1:
            for it in lst:
                others = [x["name"] for x in lst if x is not it]
                it["dup"] = True
                it["notes"].append("Duplicado: %s también está en %s" % (tid, ", ".join(others[:3])))
    names = {k: v.get("title") for k, v in lib_load()["titles"].items() if v.get("title")}
    names.update({it["tid"].upper(): it["title"] for it in items if it["tid"] and it["title"]})
    for it in items:
        if not it["title"] and it["tid"] and it["tid"].upper() in names:
            it["title"] = names[it["tid"].upper()]
    items.sort(key=lambda x: -x["size"])
    used = max(0, total - free)
    known = sum(x["size"] for x in items)
    if extra and known > used:                 # /user/app no comparte particion: no lo contamos
        items = [x for x in items if x["kind"] != "system"]
        known = sum(x["size"] for x in items)
    return {"root": root, "total": total, "free": free, "used": used,
            "other": max(0, used - known), "items": items, "t": time.time()}


def space_start(root):
    with LOCK:
        if SPACE["busy"]:
            raise E.PipeError("Ya se está analizando")
        SPACE.update(busy=True, root=root, done=0, total=0, current="", error="")
    SPACE_CANCEL.clear()

    def run():
        try:
            res = space_scan(root)
            with LOCK:
                SPACE["result"] = res
        except E.Cancelled:
            with LOCK:
                SPACE["error"] = "Cancelado"
        except Exception as e:
            traceback.print_exc()
            with LOCK:
                SPACE["error"] = conn_error_text(e)
        finally:
            with LOCK:
                SPACE["busy"] = False
    threading.Thread(target=run, daemon=True).start()


def fm_api(p, b):
    if p == "/api/space/scan":
        space_start(str(b.get("root") or "/data"))
        return {}
    if p == "/api/space/state":
        with LOCK:
            return {"space": dict(SPACE)}
    if p == "/api/space/cancel":
        SPACE_CANCEL.set()
        return {}
    if p == "/api/fm/stat":
        st = E.BFpilot(cfg_snapshot())._req("GET", "/api/fs/stat", {"path": fm_clean(b.get("path") or "/data")}, timeout=8)
        return {"free": st.get("availableBytes"), "total": st.get("usableTotalBytes") or st.get("totalBytes")}
    if p == "/api/fm/list":
        return fm_list(b.get("path") or "/data")
    if p == "/api/fm/du":
        return {"size": fm_du(b.get("path"))}
    if p == "/api/fm/dirs":
        path = fm_clean(b.get("path") or "/data")
        return {"path": path, "dirs": sorted([e["name"] for e in fm_list(path)["entries"] if e["dir"]],
                                             key=str.lower)}
    if p == "/api/fm/conflicts":
        return {"conflicts": fm_conflicts(b.get("srcs") or [], b.get("dst") or "/")}
    if p == "/api/fm/extract":
        fm_extract(b.get("src"), b.get("folder"), str(b.get("password") or ""), b.get("exists") or "keepboth")
        return {}
    if p == "/api/pcfs/roots":
        return {"roots": pcfs_roots()}
    if p == "/api/pcfs/list":
        return pcfs_list(str(b.get("path") or ""))
    if p == "/api/fm/drives":
        bf = fm_bf_opt()
        out = [{"path": "/data", "name": "Almacenamiento interno"}]
        if bf is not None:
            for m in (bf.places() or {}).get("mounts") or []:
                mp = (m.get("path") or "").rstrip("/")
                if re.match(r"^/mnt/(usb|ext)\d+$", mp):
                    out.append({"path": mp, "name": ("USB " if "/usb" in mp else "Disco externo ") + mp[-1]})
            for d in out:
                try:
                    st = bf._req("GET", "/api/fs/stat", {"path": d["path"]}, timeout=6)
                    d["free"] = st.get("availableBytes")
                    d["total"] = st.get("usableTotalBytes") or st.get("totalBytes")
                except Exception:
                    pass
        return {"drives": out, "bfpilot": bf is not None}
    if p == "/api/fm/mkdir":
        path = console_guard(b.get("path"))
        bf = E.BFpilot(cfg_snapshot())
        if bf.alive():
            bf.mkdir(path)
        else:
            E.Ftp(cfg_snapshot()).call(lambda f: f.mkd(path))
        return {}
    if p == "/api/report/diag":
        j = find(str(b.get("id") or ""))
        if not j:
            raise E.PipeError("No encuentro esa transferencia")
        d = diagnose(j)
        d.update(error=j.get("error") or "", phase=j.get("phase") or "", log=list(j.get("log") or [])[-40:],
                 title=_job_name(j))
        return d
    if p == "/api/report/make":
        fp = make_report(str(b.get("id") or "") or None, b.get("form"))
        return {"path": fp, "name": os.path.basename(fp), "repo": update_repo() or DEFAULT_REPO,
                "os": __import__("platform").platform(terse=True), "fw": SETTINGS.get("console_fw") or ""}
    if p == "/api/report/open":
        os.makedirs(report_dir(), exist_ok=True)
        _open_quiet(report_dir())
        return {"dir": report_dir()}
    if p == "/api/lib/checkall":
        if b.get("cancel"):
            CHECKALL_CANCEL.set()
            return {}
        with LOCK:
            if CHECKALL["busy"]:
                return {"busy": True}
            if not (LIB.get("items") or {}).get("items"):
                raise E.PipeError("Primero lee la Biblioteca de la consola")
            CHECKALL["busy"] = True
        threading.Thread(target=check_all, daemon=True).start()
        return {}
    if p == "/api/lib/checkall/state":
        with LOCK:
            return {"st": {k: (list(v) if isinstance(v, list) else v) for k, v in CHECKALL.items()}}
    if p == "/api/lib/meta":
        tid = str(b.get("tid") or "").upper()
        meta = dict((lib_load()["titles"].get(tid) or {})) if tid else {}
        meta.pop("cover", None)
        played = (played_load().get("titles") or {}).get(tid) if tid else None
        with LOCK:
            pcs = [{"path": x.get("path"), "kind": x.get("kind"), "size": x.get("size"), "version": x.get("version")}
                   for x in (COL.get("items") or []) if tid and (x.get("tid") or "").upper() == tid]
        bks = []
        try:
            for x in backup_list():
                if tid and tid in (x.get("saves") or []):
                    bks.append({"name": x["name"], "t": x["t"]})
        except Exception:
            pass
        return {"meta": meta, "played": played, "pc": pcs, "backups": bks[:10]}
    if p == "/api/lib/rename":
        if b.get("apply") or b.get("undo"):
            return rename_apply(b.get("paths") or [], undo=bool(b.get("undo")))
        return rename_plan()
    if p == "/api/lib/note":
        tid = str(b.get("tid") or "").upper()
        if not re.match(r"^[A-Z]{4}\d{5}$", tid):
            raise E.PipeError("Sin Title ID")
        d = lib_load()
        t = d["titles"].setdefault(tid, {})
        if "note" in b:
            t["note"] = str(b.get("note") or "")[:4000]
        if "tags" in b:
            t["tags"] = [str(x)[:40] for x in (b.get("tags") or [])][:20]
        lib_save(d)
        return {}
    if p == "/api/lib/check":
        return launch_check(str(b.get("path") or ""), int(b.get("minutes") or 30))
    if p == "/api/lib/checkreport":
        import zipfile
        r = launch_check(str(b.get("path") or ""), int(b.get("minutes") or 30))
        os.makedirs(report_dir(), exist_ok=True)
        tag = re.sub(r"[^\w-]+", "_", r.get("title") or r.get("tid") or "aplicacion")[:40]
        fp = os.path.join(report_dir(), "arranque-%s-%s.zip" % (tag, time.strftime("%Y-%m-%d_%H%M")))
        with zipfile.ZipFile(fp, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("comprobacion.json", json.dumps({k: v for k, v in r.items() if k != "codes"},
                                                       ensure_ascii=False, indent=1))
            z.writestr("codigo_de_error.txt", str(b.get("code") or ""))
            z.writestr("ajustes_sin_contrasenas.json", json.dumps(_clean_settings(), ensure_ascii=False, indent=1))
            for k, c in enumerate(r.get("captures") or []):
                try:
                    cp, _ = media_cached(c["path"])
                    z.write(cp, "capturas/%d_%s" % (k, c["name"]))
                except Exception:
                    pass
        return {"path": fp, "name": os.path.basename(fp)}
    if p == "/api/col/state":
        with LOCK:
            return {"col": dict(COL), "roots": list(SETTINGS.get("pc_collection") or []),
                    "libdir": pc_library_dir(), "libdir_custom": bool(SETTINGS.get("pc_library_dir"))}
    if p == "/api/col/libdir":
        d = str(b.get("path") or "").strip().strip('"')
        if d and not os.path.isabs(d):
            raise E.PipeError("Pon una ruta completa, por ejemplo D:\\PS5")
        with LOCK:
            SETTINGS["pc_library_dir"] = d
        save_settings()
        with LOCK:
            COL["items"] = None
        return {"libdir": pc_library_dir()}
    if p == "/api/col/openlibdir":
        d = pc_library_dir()
        os.makedirs(d, exist_ok=True)
        _open_quiet(d)
        return {"dir": d}
    if p == "/api/lib/archive":
        # «Archivar en el PC»: se copia a la carpeta de la Biblioteca del PC, se comprueba que ha llegado entero y
        # entonces se quita de la consola (del todo: para liberar espacio). Vuelve con «Enviar a la consola».
        path = console_guard(str(b.get("path") or ""), change=True)
        if path.count("/") < 3:
            raise E.PipeError("Eso no se puede archivar")
        d = pc_library_dir()
        os.makedirs(d, exist_ok=True)

        def after(files, root_local):
            bad = []
            for rp, rel, sz in files:
                lp = os.path.join(root_local, *rel.split("/"))
                if not os.path.isfile(lp) or (sz is not None and os.path.getsize(lp) != sz):
                    bad.append(rel)
            if bad or not files:
                raise E.PipeError("No se ha copiado entero al PC (%s): no lo quito de la consola."
                                  % (", ".join(bad[:3]) or "sin archivos"))
            with LOCK:
                FMOP["message"] = "Comprobado en tu PC: lo quito de la consola…"
            _delete_console(path, FM_CANCEL)
            total = sum(sz or 0 for _, _, sz in files)
            with LOCK:
                FMOP["message"] = "Archivado en tu PC (%s): liberados %s en la consola. Para devolverlo: Biblioteca › En tu PC › Enviar a la consola." % (os.path.join(root_local, posixpath.basename(path)), human(total))
            threading.Thread(target=lambda: lib_scan_safe(), daemon=True).start()
            arch_record(path, root_local, files)
        fm_download([path], dest=d, after=after)
        return {"dir": d}
    if p == "/api/archived/list":
        return arch_list()
    if p == "/api/archived/verify":
        return arch_verify_start(str(b.get("id") or ""))
    if p == "/api/archived/reveal":
        with ARCH_LOCK:
            r = next((x for x in _arch_load() if x["id"] == b.get("id")), None)
        if not r or not os.path.exists(r.get("pc") or ""):
            raise E.PipeError("Ya no está en tu PC (¿lo has movido o borrado?)")
        F.reveal_path(r["pc"])
        return {}
    if p == "/api/archived/forget":
        return arch_forget(str(b.get("id") or ""))
    if p == "/api/lib/download":
        paths = [str(x) for x in (b.get("paths") or []) if str(x).startswith(("/data/", "/mnt/"))]
        if not paths:
            raise E.PipeError("No hay nada que bajar")
        d = pc_library_dir()
        os.makedirs(d, exist_ok=True)
        fm_download(paths, dest=d)
        return {"dir": d}
    if p == "/api/col/scan":
        if not COL["busy"]:
            threading.Thread(target=collection_scan, daemon=True).start()
        return {}
    if p == "/api/col/set":
        roots = [str(x).strip().strip('"') for x in (b.get("roots") or []) if str(x).strip()]
        with LOCK:
            SETTINGS["pc_collection"] = roots
        save_settings()
        return {"roots": roots}
    if p == "/api/media/list":
        if b.get("saved"):                         # al momento, lo de la última vez; la app pide luego la de verdad
            return {"items": media_saved()}
        return {"items": media_list()}
    if p == "/api/media/tools":
        return {"ffmpeg": bool(ffmpeg_path()), "can_install": os.name == "nt",
                "hint": "" if os.name == "nt" else ffmpeg_hint()}
    if p == "/api/media/convert":
        paths = [fm_clean(str(x)) for x in (b.get("paths") or [])]
        paths = [x for x in paths if x.startswith(MEDIA_ROOT + "/") and re.search(r"(?i)\.(webm|mp4|mkv|mov)$", x)]
        if not paths:
            raise E.PipeError("Elige algún vídeo")
        media_convert(paths, best=b.get("q") == "max", keep=b.get("q") == "hdr")
        return {}
    if p == "/api/media/sdrview":
        return sdr_view(fm_clean(str(b.get("path") or "")), first=bool(b.get("first")), install=bool(b.get("install")))
    if p == "/api/media/download":
        paths = [fm_clean(str(x)) for x in (b.get("paths") or [])]
        paths = [x for x in paths if x.startswith(MEDIA_ROOT + "/")]
        if not paths:
            raise E.PipeError("Elige alguna captura")
        d = MEDIA_CONV_DIR()
        os.makedirs(d, exist_ok=True)
        fm_download(paths, dest=d, scan=False)
        return {"dir": d}
    if p == "/api/media/mp4ready":
        return {"ready": {x: bool(media_mp4_path(x) and os.path.isfile(media_mp4_path(x)))
                          for x in [str(v) for v in (b.get("paths") or [])][:500]}}
    if p == "/api/media/convstate":
        with LOCK:
            return {"conv": json.loads(json.dumps(CONV))}
    if p == "/api/media/convcancel":
        CONV_CANCEL.set()
        return {}
    if p == "/api/media/opendir":
        d = MEDIA_CONV_DIR()
        os.makedirs(d, exist_ok=True)
        _open_quiet(d)
        return {"dir": d}
    if p == "/api/grab/start":
        with LOCK:
            if GRAB["busy"]:
                raise E.PipeError("Ya estoy revisando enlaces")
            GRAB.update(busy=True, done=0, total=0, packages=[], error="")
        threading.Thread(target=grab_scan, args=(str(b.get("text") or "")[:500000],), daemon=True).start()
        return {}
    if p == "/api/grab/state":
        with LOCK:
            return {"grab": json.loads(json.dumps(GRAB))}
    if p == "/api/ps5/power":
        if str(b.get("action") or "") == "wake":
            return ps5_wake()
        return ps5_power(str(b.get("action") or ""), force=bool(b.get("force")))
    if p == "/api/ps5/wakeinfo":
        return wake_info()
    if p == "/api/routines":
        return rt_state()
    if p == "/api/routines/save":
        return rt_save(b)
    if p == "/api/routines/del":
        return rt_del(str(b.get("id") or ""))
    if p == "/api/routines/toggle":
        rt_patch(str(b.get("id") or ""), on=bool(b.get("on")))
        return rt_state()
    if p == "/api/routines/run":
        r = next((x for x in rt_list() if x.get("id") == b.get("id")), None)
        if not r:
            raise E.PipeError("Esa rutina ya no existe")
        if RT["running"]:
            raise E.PipeError("Ya hay otra rutina en marcha: espera a que termine")
        threading.Thread(target=rt_run, args=(r, True), daemon=True).start()
        return {"started": True}
    if p == "/api/links/scan":
        return links_scan(str(b.get("url") or ""))
    if p == "/api/clip/push":
        return clip_push(str(b.get("text") or "")[:20000])
    if p == "/api/ampr/scan":
        return ampr_scan()
    if p == "/api/ampr/update":
        return ampr_update([str(x) for x in (b.get("paths") or [])][:200])
    if p == "/api/discover":
        return discover_ps5(hint=str(b.get("hint") or "")[:80])
    if p == "/api/played":
        with PLAYED_LOCK:
            return {"titles": played_load().get("titles") or {}}
    if p == "/api/residue/scan":
        return residue_scan()
    if p == "/api/residue/delete":
        return residue_delete([str(x) for x in (b.get("ids") or [])])
    if p == "/api/media/clearcache":
        import shutil
        shutil.rmtree(MEDIA_DIR, ignore_errors=True)
        return {}
    if p == "/api/bk/state":
        with LOCK:
            st = dict(BK)
        st["dir"] = backup_dir()
        st["last_t"] = SETTINGS.get("backup_last") or 0
        return {"bk": st}
    if p == "/api/bk/list":
        return {"items": backup_list(), "dir": backup_dir()}
    if p == "/api/bk/run":
        if BK["busy"]:
            raise E.PipeError("Ya hay una copia en marcha")
        secs = [x for x in (b.get("sections") or []) if x in ("saves", "emu", "config", "appdb", "list")] or None
        tids = [str(x).upper() for x in (b.get("tids") or []) if re.match(r"^[A-Za-z]{4}\d{5}$", str(x))]
        if tids:
            def has_saves(f):
                for r in _save_roots(f):
                    try:
                        if any(v["type"] == "dir" and n.upper()[:9] in tids for n, v in E.ftp_listdir(f, r)):
                            return True
                    except ftplib.all_errors:
                        pass
                return False
            if not E.Ftp(cfg_snapshot()).call(has_saves):
                raise E.PipeError("No encuentro partidas de %s en la consola (¿no lo has jugado todavía?)"
                                  % ", ".join(tids))
            threading.Thread(target=backup_run, args=(["saves"], "partidas-" + "-".join(tids[:3]), tids),
                             daemon=True).start()
            return {"tids": tids}
        threading.Thread(target=backup_run, args=(secs,), daemon=True).start()
        return {}
    if p == "/api/bk/cancel":
        BK_CANCEL.set()
        return {}
    if p == "/api/bk/restore":
        if BK["busy"]:
            raise E.PipeError("Espera a que termine la copia en marcha")
        bpath = os.path.abspath(str(b.get("path") or ""))
        if not bpath.startswith(os.path.abspath(backup_dir(cfg_snapshot()))) or not os.path.isfile(bpath):
            raise E.PipeError("Esa copia ya no está en la carpeta de copias (¿la moviste o borraste?). "
                              "Pulsa Actualizar en la lista de copias.")
        threading.Thread(target=backup_restore, args=(bpath, b.get("ids") or [], b.get("emus") or []),
                         daemon=True).start()
        return {}
    if p == "/api/bk/open":
        d = backup_dir()
        os.makedirs(d, exist_ok=True)
        _open_quiet(d)
        return {"dir": d}
    if p == "/api/gu/status":
        return gu_status()
    if p == "/api/gu/fix":
        st = gu_status()
        src = st.get("fix_from")
        if not src:
            raise E.PipeError("No hay nada que arreglar")
        dst = "/data/homebrew/" + GU_TID
        if st.get("present"):
            raise E.PipeError("Ya existe %s" % dst)
        bf = E.BFpilot(cfg_snapshot())
        if bf.alive():
            bf.rename(src, dst)
        else:
            E.Ftp(cfg_snapshot()).call(lambda f: f.rename(src, dst))
        parent = posixpath.dirname(src)
        if parent != "/data/homebrew":
            try:
                E.Ftp(cfg_snapshot()).call(lambda f: f.rmd(parent))   # solo si se ha quedado vacia
            except ftplib.all_errors:
                pass
        return {"path": dst}
    if p == "/api/fm/rename":
        src, dst = console_guard(b.get("src"), change=True), console_guard(b.get("dst"))
        if posixpath.basename(dst) in _names_in(posixpath.dirname(dst) or "/"):
            raise E.PipeError("Ya existe algo llamado %s en esa carpeta" % posixpath.basename(dst))
        bf = E.BFpilot(cfg_snapshot())
        if bf.alive():
            bf.rename(src, dst)
        else:
            E.Ftp(cfg_snapshot()).call(lambda f: f.rename(src, dst))
        return {}
    if p == "/api/fm/paste":
        op = b.get("op")
        if op not in ("copy", "move"):
            raise E.PipeError("operacion no valida")
        fm_paste(op, b.get("srcs") or [], b.get("dst"), b.get("mode") or ("replace" if b.get("overwrite") else "replace"))
        return {}
    if p == "/api/fm/delete":
        fm_delete(b.get("paths") or [], trash=bool(b.get("trash")))
        return {}
    if p == "/api/trash/list":
        return {"items": trash_list(), "days": int(SETTINGS.get("trash_days") or 7), "on": bool(SETTINGS.get("trash_on", True))}
    if p == "/api/trash/restore":
        return {"path": trash_restore(str(b.get("id") or ""))}
    if p == "/api/trash/delete":
        ids = b.get("ids")
        return {"n": trash_delete(ids=None if b.get("all") else [str(x) for x in (ids or [])])}
    if p == "/api/fm/download":
        dest = str(b.get("dest") or "").strip()
        if dest and not os.path.isdir(dest):
            raise E.PipeError("Esa carpeta del PC no existe")
        fm_download(b.get("paths") or [], dest=dest or None)
        return {}
    if p == "/api/fm/chmod":
        fm_chmod(b.get("paths") or [])
        return {}
    if p == "/api/fm/op":
        with LOCK:
            return {"op": dict(FMOP)}
    if p == "/api/fm/cancel":
        FM_CANCEL.set()
        return {}
    if p == "/api/job/reveal":
        with LOCK:
            j = next((x for x in JOBS if x["id"] == b.get("id")), None)
            res = list((j or {}).get("result") or [])
            keep = (j or {}).get("where") == "keep"
        i = int(b.get("i") or 0)
        if not j or not keep or i >= len(res):
            raise E.PipeError("Ya no encuentro ese resultado")
        path = res[i]
        if not os.path.exists(path):
            raise E.PipeError("Ya no está en %s (¿lo has movido o borrado?)" % path)
        if b.get("open") and os.path.isdir(path):
            F.open_path(path)
        else:
            F.reveal_path(path)
        return {"path": path}
    if p == "/api/fm/open_local":
        path = FMOP.get("local") or os.path.join(downloads_dir(), "PS5 Directo")
        if os.path.isdir(path):
            _open_quiet(path)
        return {"path": path}
    if p == "/api/pick":
        return {"paths": pick_paths(b.get("kind") or "files", b.get("title") or "")}
    if p == "/api/history":
        return {"items": read_history()}
    if p == "/api/history/redo":
        h = next((x for x in read_history() if x.get("id") == b.get("id")), None)
        r = (h or {}).get("redo")
        if not r or not r.get("lines"):
            raise E.PipeError("No sé qué enlaces tenía esa transferencia (es de una versión anterior)")
        if b.get("_lan"):                    # desde el móvil, solo enlaces (como en «Añadir»)
            if any(not re.match(r"^((https?|ftp)://|magnet:\?)", str(x), re.I) for x in r["lines"]):
                raise E.PipeError("Esa transferencia era de archivos del PC: vuelve a enviarla desde el PC")
            r = dict(r, pcdir="")
        nj = new_job(r["lines"], "", h.get("dest") or SETTINGS["dest"], title=h.get("title"), where=r.get("where"),
                     raw=r.get("raw"), fmt=r.get("fmt"), comp=r.get("comp"), pcdir=r.get("pcdir") or "",
                     keep_steps=r.get("keep_steps") or "", direct_pkg=r.get("direct_pkg", False))
        nj["fmt_set"] = r.get("fmt_set", False)
        if r.get("alembic") in ALEMBIC_TO:
            nj["alembic"] = r["alembic"]
        emu_carry(nj, r)
        with WAKE:
            JOBS.append(nj)
            WAKE.notify_all()
        save_jobs()
        return {"id": nj["id"]}
    if p == "/api/notifs":
        with NOTIF_LOCK:
            return {"items": list(NOTIFS), "unread": sum(1 for n in NOTIFS if not n.get("read"))}
    if p == "/api/notifs/read":
        with NOTIF_LOCK:
            for n in NOTIFS:
                if b.get("all") or n["id"] == b.get("id"):
                    n["read"] = not b.get("unread")
        save_notifs()
        return {}
    if p == "/api/notifs/remove":
        with NOTIF_LOCK:
            NOTIFS[:] = [n for n in NOTIFS if n["id"] != b.get("id")]
        save_notifs()
        return {}
    if p == "/api/notifs/clear":
        with NOTIF_LOCK:
            NOTIFS[:] = []
        save_notifs()
        return {}
    if p == "/api/history/clear":
        _save_json(HISTORY_FILE, [])
        return {}
    raise E.PipeError("no existe")


_DL_DIR = []


def phone_shared(sub):
    """Android «sin PC»: la carpeta compartida del movil (Download, Documents) si se puede escribir en ella,
    para que lo bajado salga en «Archivos» y en la galeria y no se quede escondido dentro de la app."""
    for root in ("/storage/emulated/0", "/sdcard"):
        d = os.path.join(root, sub)
        try:
            if os.path.isdir(d):
                t = os.path.join(d, ".ps5d_test")
                with open(t, "w") as fh:
                    fh.write("1")
                os.remove(t)
                return d
        except OSError:
            pass
    return None


def pcfs_roots():
    """Sitios del PC para el panel del PC en Archivos de la consola: Descargas, Escritorio, la carpeta de usuario y
    las unidades."""
    home = os.path.expanduser("~")
    out = []
    for name, p in (("Descargas", downloads_dir()), ("Escritorio", os.path.join(home, "Desktop")),
                    ("Tu carpeta", home)):
        if os.path.isdir(p) and all(x["path"] != p for x in out):
            out.append({"name": name, "path": p})
    if os.name == "nt":
        import string
        for L in string.ascii_uppercase:
            d = L + ":\\"
            if os.path.exists(d):
                out.append({"name": "%s:" % L, "path": d, "drive": True})
    else:
        out.append({"name": "/", "path": "/", "drive": True})
        for base in ("/Volumes", "/media", "/mnt"):
            try:
                for n in sorted(os.listdir(base)):
                    if os.path.isdir(os.path.join(base, n)):
                        out.append({"name": n, "path": os.path.join(base, n), "drive": True})
            except OSError:
                pass
    return out


def pcfs_list(path):
    """Lo que hay en una carpeta del PC (solo para verlo y elegir qué enviar: no se cambia nada)."""
    path = os.path.abspath(os.path.expanduser(path or downloads_dir()))
    if not os.path.isdir(path):
        raise E.PipeError("Esa carpeta del PC no existe")
    ents = []
    try:
        names = os.listdir(path)
    except PermissionError:
        raise E.PipeError("Windows no deja ver esa carpeta")
    for n in names:
        if n.startswith(".") or n.lower() in ("desktop.ini", "thumbs.db", "$recycle.bin", "system volume information"):
            continue
        fp = os.path.join(path, n)
        try:
            st = os.stat(fp)
        except OSError:
            continue
        d = os.path.isdir(fp)
        ents.append({"name": n, "dir": d, "size": None if d else st.st_size, "mtime": int(st.st_mtime)})
    ents.sort(key=lambda e: (not e["dir"], e["name"].lower()))
    parent = os.path.dirname(path.rstrip("\\/")) or path
    return {"path": path, "parent": parent if parent != path else "", "entries": ents[:5000],
            "more": max(0, len(ents) - 5000)}


def downloads_dir():
    """Carpeta de Descargas del usuario. En Linux puede llamarse "Descargas" (xdg-user-dir)."""
    if _DL_DIR:
        return _DL_DIR[0]
    d = os.path.join(os.path.expanduser("~"), "Downloads")
    if PHONE:
        _DL_DIR.append(phone_shared("Download") or d)
        return _DL_DIR[0]
    if sys.platform.startswith("linux"):
        try:
            import subprocess
            r = subprocess.run(["xdg-user-dir", "DOWNLOAD"], capture_output=True, timeout=5)
            x = r.stdout.decode("utf-8", "replace").strip()
            if r.returncode == 0 and x and x != os.path.expanduser("~") and os.path.isdir(x):
                d = x
        except Exception:
            pass
    _DL_DIR.append(d)
    return d


def _open_quiet(path):
    try:
        F.open_path(path)
    except Exception as e:
        print("No pude abrir %s: %s" % (path, e))


def pick_paths(kind, title):
    """Abre el dialogo del sistema para elegir archivos o una carpeta del PC."""
    import subprocess
    if os.name == "nt":
        try:
            return F.pick_windows(kind, title)
        except Exception as e:
            print("Selector de PowerShell:", e)
    else:
        try:
            r = F.pick_native(kind, title)
            if r is not None:
                return r
        except Exception as e:
            print("Selector del sistema:", e)
    exe = sys.executable
    if os.name == "nt" and exe.lower().endswith("pythonw.exe"):
        alt = exe[:-len("pythonw.exe")] + "python.exe"
        exe = alt if os.path.isfile(alt) else exe
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
    p = subprocess.run([exe, "-c", PICK_SCRIPT, kind, title or ""], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=3600, **kw)
    if p.returncode != 0:
        raise E.PipeError("No pude abrir el selector de archivos: %s"
                          % (p.stderr.decode("utf-8", "replace").strip().splitlines() or ["?"])[-1])
    return json.loads(p.stdout.decode("utf-8", "replace").strip() or "[]")


# ---------------------------------------------------------------------------
# Carpetas del PC: se mandan tal cual, saltando lo que ya este en la consola
# ---------------------------------------------------------------------------

def folder_job(job, src, cancel):
    cfg = cfg_snapshot()
    cfg["_limit_bps"] = live_limit_bps
    dest = (job.get("dest") or cfg["dest"]).rstrip("/")
    tid = None
    pj = os.path.join(src.path, "sce_sys", "param.json")
    if os.path.isfile(pj):
        try:
            with open(pj, encoding="utf-8", errors="replace") as fh:
                tid = E.title_id(fh.read())
        except Exception:
            pass
        tid = tid or E.title_id(src.name)
    name = (tid + "-app") if tid else src.name
    target = dest + "/" + name
    total = src.size
    jlog(job, "Carpeta con %d archivos (%s) -> %s" % (len(src.files), human(total), target))
    bf = E.BFpilot(cfg)
    disk = disk_of(dest)
    margin = margin_bytes(disk)
    free = free_space(bf, disk)
    if free is not None:
        jlog(job, "Espacio libre en %s: %s" % ("la PS5" if disk == "/data" else disk, human(free)))
        if free < margin:
            raise no_space(job, total, free,
                           "No hay sitio en la PS5: quedan %s libres y el margen es %s. Libera espacio "
                           "y pulsa Reintentar." % (human(free), human(margin)), disk)
    if tid and job_fmt(job) and not job.get("raw"):
        # carpeta de un juego del PC -> imagen (o LZ4) con PS5 Dump Forge
        res = forge_job(job, [src], cfg, cancel, src.path, [], "", Meter())
        if res is not None:
            return res
        jlog(job, "La mando como carpeta normal")
    if tid:
        check_duplicates_first(job, bf, tid, exclude=target)
        claim_target(job, target)
    up = Meter()
    last = {"v": 0, "t": 0.0}
    stop_speed = threading.Event()

    def speed_loop():
        while not stop_speed.wait(1):
            setj(job, speed=up.rate(), dl_speed=0.0)
    threading.Thread(target=speed_loop, daemon=True).start()

    def progress(v, rel):
        if v > last["v"]:
            up(v - last["v"])
            last["v"] = v
        now = time.time()
        if now - last["t"] > 0.5:
            last["t"] = now
            setj(job, sent=v, phase="Enviando carpeta: %s" % rel[-80:])

    setj(job, status="enviando", total=total, sent=0, phase="Comparando con lo que ya hay en la PS5")
    def plan(need):
        jlog(job, "Falta por enviar: %s" % human(need))
        if free is not None and need > 0 and free - need < margin:
            raise no_space(job, need, free,
                           "No cabe en la PS5: faltan %s por enviar, hay %s libres y el margen es %s. "
                           "Libera espacio y pulsa Reintentar." % (human(need), human(free), human(margin)), disk)

    watch = start_space_watch(job, bf, cancel, "el envio", disk)
    try:
        sent, skipped, resumed = E.upload_tree(dict(cfg, _memo_dir=SENT_DIR), src, target, cancel, lambda m: jlog(job, m), progress,
                                               on_plan=plan)
    finally:
        stop_speed.set()
        watch.set()
        setj(job, speed=0.0)
    setj(job, sent=total)
    jlog(job, "Carpeta enviada: %d archivos nuevos, %d ya estaban iguales, %d continuados"
         % (sent, skipped, resumed))
    if bf.alive():
        fix_game_perms(job, bf, target, cancel)
    return {"mode": "done", "placed": [target], "game": bool(tid)}


# ---------------------------------------------------------------------------
# Alternativa: descomprimir en el PC con 7-Zip y mandar el contenido ya suelto
# ---------------------------------------------------------------------------

PCX_DIR = os.path.join(DATA_DIR, "pc_extract")


def job_where(job):
    with LOCK:
        w = job.get("where") or SETTINGS.get("extract_where") or "ps5"
    return "pc" if w == "pc" else "ps5"


def job_fmt(job):
    """Formato con PS5 Dump Forge ('' = carpeta normal). Solo para lo que se prepara en el PC."""
    with LOCK:
        f = job.get("fmt")
        if f is None or f == "" and not job.get("fmt_set"):
            f = SETTINGS.get("pc_format") if job_where(job) == "pc" else ""
    if job.get("_force_plain"):
        return "plain"     # sin 7-Zip: PS5 Dump Forge tambien sabe sacar el contenido a una carpeta
    if f == "plain" and not job.get("_plain_conv"):
        return ""          # un comprimido normal ya acaba en carpeta: no hace falta Forge
    return f if f in F.FORGE_FORMATS else ""


CONV_SRC_EXTS = E.IMAGE_EXTS + (".pkg",)      # lo que Forge sabe deshacer o pasar a otro formato


# ---------------------------------------------------------------------------
# PS5 Dump Forge: imagen .ffpkg / .ffpfsc o empaquetado LZ4, preparado en el PC
# ---------------------------------------------------------------------------

FORGE_LOCK = threading.Lock()
LIB_FILE = os.path.join(DATA_DIR, "library.json")
LIB_LOCK = threading.Lock()
COVER_DIR = os.path.join(DATA_DIR, "covers")
E.DIAG_DIR = os.path.join(DATA_DIR, "diagnostico")
E.DIAG_VERSION = VERSION
MEDIA_DIR = os.path.join(DATA_DIR, "media")
MEDIA_LIST_FILE = os.path.join(DATA_DIR, "media_list.json")
MEDIA_ROOT = "/user/av_contents"
MEDIA_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
               ".jxr": "image/vnd.ms-photo",   # capturas con la pantalla en HDR
               ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime"}


# ---------------------------------------------------------------------------
# Diagnostico e informe de fallo
# ---------------------------------------------------------------------------

_CONN_RX = re.compile(r"(?i)10054|10053|10060|10061|10065|connection (reset|refused|aborted)|timed out|"
                      r"no route|unreachable|broken pipe|forzado la interrupci|denegado expresamente|"
                      r"no respondi|errno (32|54|60|61|64|65|104|110|111|113)")


MAC_LAN_MSG = ("macOS no deja a PS5 Directo usar la red local. Ve a Ajustes del Sistema → Privacidad y seguridad → Red local, activa «PS5 Directo» (o «python3») y vuelve a abrir el programa. Si no sale en esa lista, cierra PS5 Directo (Salir) y ábrelo otra vez desde Aplicaciones: macOS pregunta la primera vez que intenta conectar con la consola.")


def mac_lan_text():
    """El aviso de «Red local» con el paso que toca según cómo se ha abierto la app (issue #41)."""
    b = os.environ.get("PS5D_BUNDLE") or ""
    if "/AppTranslocation/" in b or (b and not (b.startswith("/Applications/") or "/Applications/" in b)):
        return ("macOS no deja a PS5 Directo usar la red local porque la app se está abriendo desde fuera de "
                "Aplicaciones (macOS la ejecuta desde una copia temporal y el permiso no le vale). Arrastra «PS5 Directo» "
                "a la carpeta Aplicaciones, ábrela desde ahí y, en Ajustes del Sistema → Privacidad y seguridad → Red "
                "local, activa «PS5 Directo».")
    if not b:
        return ("macOS no deja usar la red local. Has abierto PS5 Directo desde Terminal (o con python3): el permiso "
                "se lo tienes que dar a Terminal en Ajustes del Sistema → Privacidad y seguridad → Red local, o abrir "
                "la app «PS5 Directo» desde Aplicaciones.")
    return (MAC_LAN_MSG + " Si ya estaba activado y sigue igual: desactívalo, vuelve a activarlo y reinicia el Mac "
            "(algunas versiones de macOS no lo aplican hasta reiniciar). Si hay dos entradas («PS5 Directo» y "
            "«python3»), activa las dos.")


def mac_lan_blocked(host=None):
    """En macOS 15+ hace falta el permiso «Red local». Si no lo tiene, conectar con la consola falla al
    instante con "No route to host" (errno 65), aunque la PS5 este encendida."""
    if sys.platform != "darwin":
        return False
    host = E.clean_host(host or cfg_snapshot().get("ps5_ip") or "")[0]
    if not host:
        return False
    t0 = time.time()
    try:
        socket.create_connection((host, 2121), timeout=2).close()
        return False
    except OSError as e:
        return getattr(e, "errno", None) == 65 and time.time() - t0 < 0.5


def conn_reason(t):
    """El «[Errno 111] Connection refused» de turno, dicho con palabras normales."""
    tl = t.lower()
    if re.search(r"refused|rechaz|10061|errno 111\b|errno 61\b", tl):
        return "la consola contesta, pero el FTP no: ¿está cargado ftpsrv?"
    if re.search(r"timed out|timeout|10060|no contesta|errno 110\b|errno 60\b|host is down|errno 64\b|errno 112\b", tl):
        return "la consola no contesta: ¿está apagada o en otra red?"
    if re.search(r"unreachable|no route|10065|10051|errno 113\b|errno 65\b|errno 101\b", tl):
        return "no hay camino hasta la consola: el PC y la PS5 tienen que estar en la misma red"
    if re.search(r"reset|10054|10053|aborted|broken pipe|remote end closed|eof", tl):
        return "se cortó la conexión con la consola"
    return t


_ERRNO_RX = re.compile(r"\[(?:Errno|WinError) -?\d+\]\s*")


def clean_err(t):
    """«[Errno 10064] La PS5 no contesta…» → «La PS5 no contesta…»; y si lo de detrás es el inglés del sistema
    («Connection refused», «timed out»…), dicho con palabras normales."""
    if not isinstance(t, str) or not _ERRNO_RX.search(t):
        return t
    rest = _ERRNO_RX.sub("", t).strip()
    nice = conn_reason(t)
    if nice != t:                              # era un error de red: se explica
        return rest if rest == E.DOWN_TEXT else nice[:1].upper() + nice[1:]
    return rest or t


def _clean_errors(o, depth=0):
    """Repasa las claves «error» de lo que se manda a la pantalla (hasta 3 niveles)."""
    if depth > 3:
        return o
    if isinstance(o, dict):
        return {k: (clean_err(v) if k in ("error", "err", "msg", "last_error") else _clean_errors(v, depth + 1))
                for k, v in o.items()}
    if isinstance(o, list) and len(o) < 2000:
        return [_clean_errors(v, depth + 1) for v in o]
    return o


def conn_error_text(e):
    """Los errores de red de Windows ("[WinError 10054] Se ha forzado la interrupción...") dicen poco:
    se cambian por un mensaje claro sobre la conexión con la consola."""
    t = str(e) or e.__class__.__name__
    if sys.platform == "darwin" and re.search(r"(?i)no route to host|errno 65", t):
        return mac_lan_text() + " (%s)" % t
    if isinstance(e, E.ConsoleDown):
        return ("No hay conexión con la consola: no contesta. Comprueba que la PS5 está encendida y en la misma red, "
                "y que el FTP está cargado.")
    if isinstance(e, (ConnectionError, TimeoutError, socket.timeout)) or _CONN_RX.search(t):
        return ("No hay conexión con la consola. Comprueba que la PS5 está encendida, que el FTP está cargado "
                "(arriba el punto «FTP» tiene que estar en verde) y pulsa Actualizar. (%s)" % conn_reason(t))
    return t


DIAG_RULES = [
    (r"(?i)10061|refused|rechaz|No route|timed out|unreachable|No puedo conectar con el FTP|conexi[oó]n con la PS5",
     "No se pudo hablar con la consola por FTP.",
     ["Comprueba que la PS5 está encendida y que el servidor FTP (ftpsrv) está cargado: el punto de FTP arriba tiene que "
      "estar en verde.", "Revisa la IP de la PS5 en Ajustes.",
      "Si el PC y la PS5 están en redes distintas (por ejemplo 192.168.50.x y 192.168.1.x), conéctalos al mismo router.",
      "En Ajustes, «Revisión completa» te dice qué falla."]),
    (r"(?i)BFpilot", "BFpilot no responde o no está cargado.",
     ["Carga BFpilot en la consola (pulsa el punto de BFpilot arriba) y pulsa Reintentar.",
      "Si no puedes usar BFpilot, elige «En el PC (7-Zip)» en «Dónde descomprimir»."]),
    (r"(?i)No (cabe|hay sitio) en la PS5|Parado para no llenar|ESPACIO", "No hay espacio suficiente en la consola.",
     ["Libera espacio (pestaña Espacio → «Hacer sitio») y pulsa Reintentar: sigue donde iba.",
      "O baja el margen que se deja libre en Ajustes."]),
    (r"(?i)No cabe en el PC|No space left|Errno 28", "No hay espacio suficiente en el disco del PC.",
     ["Libera espacio en el PC o cambia la carpeta temporal en Ajustes a otro disco.",
      "Sin convertir y descomprimiendo en la PS5 no hace falta sitio en el PC."]),
    (r"(?i)contrase|password|encrypt", "El comprimido tiene contraseña y no se ha encontrado la buena.",
     ["Escribe la contraseña en la transferencia (o en Ajustes → contraseñas) y pulsa Reintentar."]),
    (r"(?i)CRC|da[nñ]ad|corrupt|checksum|sumas", "Algún archivo ha llegado dañado o no cuadra con su comprobación.",
     ["Pulsa «Descargar de nuevo»: si vuelve a pasar, el archivo de origen está mal.",
      "Si tiene contraseña, comprueba que es la correcta (una contraseña mala también da error de CRC)."]),
    (r"(?i)HTTP (403|404|410)|caduc|expired|Forbidden|Not Found", "El enlace de descarga ya no vale (caducado o borrado).",
     ["Saca un enlace nuevo en la web de descarga y pégalo otra vez."]),
    (r"(?i)Name or service not known|getaddrinfo|nodename nor servname|No se puede abrir el enlace|11001",
     "El PC no ha podido llegar al servidor del enlace.",
     ["Comprueba que el PC tiene internet.", "Revisa que el enlace está bien copiado, entero y sin espacios.",
      "Si es de tu NAS, comprueba que está encendido y que el nombre o la IP son correctos."]),
    (r"(?i)quedo corta|se cort|Conexion cortada|connection reset|reset by peer|incompleta", "La descarga o el envío se cortó a medias.",
     ["Pulsa Reintentar: sigue donde iba, no empieza de cero.",
      "Si pasa a menudo, prueba con cable de red o baja «Conexiones por archivo» en Ajustes."]),
    (r"(?i)HTTP 429|limita las conexiones|Too Many", "El servidor de descarga está limitando las conexiones.",
     ["Espera unos minutos y pulsa Reintentar, o baja «Conexiones por archivo» en Ajustes."]),
    (r"(?i)CE-107750|permis", "Problema de permisos: la consola no deja abrir los archivos.",
     ["En la Biblioteca pulsa «Permisos» en esa aplicación (pone 777)."]),
    (r"(?i)pide (un )?firmware m[aá]s|no arrancar|solo funcionan con firmware|no te funcionar", "Pide un firmware más nuevo que el de tu PS5.",
     ["Busca una versión con backport para tu firmware o una versión anterior."]),
    (r"(?i)Dump Forge|Forge:|convert", "Ha fallado la conversión de formato en el PC.",
     ["Prueba «Sin convertir» o «Carpeta»: el contenido se envía igual.",
      "Si quieres convertir, prueba otro formato (.exfat suele ser el más compatible)."]),
    (r"(?i)AMPR|LZ4", "LZ4 no vale para este contenido.",
     ["Elige «Sin convertir», «Carpeta» o «Imagen .exfat»."]),
    (r"(?i)torrent|aria2", "No se pudo bajar el torrent.",
     ["Comprueba que el torrent tiene gente compartiendo (pares) y que el PC tiene internet.",
      "Si el antivirus o el firewall bloquean aria2, dale permiso."]),
    (r"(?i)Ya existe", "En la consola ya hay algo con ese nombre.",
     ["Elige en la cola si lo colocas igualmente con otro nombre, reemplazas lo que hay o cancelas."]),
]


def diagnose(job):
    bad = [x for x in list(job.get("log") or [])[-60:]
           if re.search(r"(?i)error|fallo|no pude|no se pudo|no puedo|aviso|warning|ojo|no cabe|no hay sitio|aria2:|HTTP \d{3}|corta", x)]
    text = " ".join([job.get("error") or "", job.get("phase") or ""] + bad)
    first = job.get("error") or ""
    found, seen = [], set()
    # primero lo que explica el error final; luego lo que sale en el registro
    for src in (first, text):
        for rx, cause, fixes in DIAG_RULES:
            if cause in seen or not re.search(rx, src):
                continue
            # las causas de conversión solo si este trabajo convertía algo (issue #12: salían sin haber elegido formato)
            if cause in ("Ha fallado la conversión de formato en el PC.", "LZ4 no vale para este contenido.") \
                    and (job.get("fmt") or "") in ("", "plain", "folder"):
                continue
            seen.add(cause)
            found.append({"cause": cause, "fixes": fixes})
    if not found:
        found.append({"cause": "No reconozco este error.",
                      "fixes": ["Pulsa Reintentar: muchos fallos de red se arreglan solos.",
                                "Si sigue fallando, guarda el informe y pásaselo a quien te ayude."]})
    codes = sorted(set(re.findall(r"\b(CE-\d{6}-\d|HTTP \d{3}|Errno \d+|WinError \d+|errorCode=\d+|codigo -?\d+|código -?\d+|0x[0-9a-fA-F]{6,8})\b",
                                  text)))
    return {"items": found[:4], "codes": codes}


SECRET_KEYS = ("ftp_pass", "passwords", "lan_token", "token", "password", "secret", "hook")


def _clean_settings():
    with LOCK:
        st = dict(SETTINGS)
    for k in list(st):
        if any(x in k.lower() for x in SECRET_KEYS):
            st[k] = "(oculto)" if st[k] else ""
    return st


def _clean_job(j):
    d = {k: v for k, v in j.items() if k not in ("password", "info")}
    d["has_password"] = bool(j.get("password"))
    return d


EXT_DIR = os.path.join(DATA_DIR, "extension")      # copia fija de la extension: el navegador la carga desde aqui
EXT_SEEN = {"version": None, "t": 0}


def _ext_version(folder):
    try:
        with open(os.path.join(folder, "manifest.json"), encoding="utf-8") as f:
            return str(json.load(f).get("version") or "")
    except Exception:
        return ""


def ext_secret():
    """Secreto que comparten PS5 Directo y su extensión (issue #10). Se crea una vez y va en pair.json, dentro de la
    carpeta de la extensión que copia PS5 Directo. Nunca va al repositorio ni al móvil."""
    with LOCK:
        if not SETTINGS.get("ext_secret"):
            SETTINGS["ext_secret"] = secrets.token_hex(32)
            changed = True
        else:
            changed = False
        sec = SETTINGS["ext_secret"]
    if changed:
        save_settings()
    return sec


def ext_proof(msg):
    import hmac as _hm
    return _hm.new(ext_secret().encode(), msg.encode(), hashlib.sha256).hexdigest()


def ext_auth_ok(h):
    """La petición viene de NUESTRA extensión (lleva la firma del secreto compartido)."""
    import hmac as _hm
    return _hm.compare_digest(str(h.headers.get("X-Ext-Auth") or ""), ext_proof("ps5d-ext"))


def _write_pair():
    try:
        os.makedirs(EXT_DIR, exist_ok=True)
        fp = os.path.join(EXT_DIR, "pair.json")
        want = json.dumps({"secret": ext_secret()})
        try:
            with open(fp, encoding="utf-8") as f:
                if f.read() == want:
                    return
        except OSError:
            pass
        with open(fp + ".tmp", "w", encoding="utf-8") as f:
            f.write(want)
        os.replace(fp + ".tmp", fp)
    except Exception as e:
        print("No pude emparejar la extension:", e)


def sync_extension():
    """Copia la extension a una carpeta que no cambia (~/.ps5directo/extension). Asi, aunque PS5 Directo se
    mueva o se actualice, el navegador siempre la carga del mismo sitio y basta recargarla (lo hace ella sola)."""
    import shutil
    src = os.path.join(HERE, "extension")
    if not os.path.isdir(src):
        return
    _write_pair()
    if _ext_version(src) and _ext_version(src) == _ext_version(EXT_DIR):
        return
    try:
        os.makedirs(EXT_DIR, exist_ok=True)
        for n in os.listdir(src):
            if os.path.isfile(os.path.join(src, n)):
                shutil.copy2(os.path.join(src, n), os.path.join(EXT_DIR, n))
    except Exception as e:
        print("No pude copiar la extension:", e)


def _vt(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v or ""))[:3])


def job_pct(j):
    """Porcentaje de un trabajo para la extension (la fase que este haciendo)."""
    st = j.get("status")
    if st == "hecho":
        return 100
    if st == "extrayendo":
        return int(j.get("extract_pct") or 0)
    if st == "convirtiendo":
        return int(j.get("conv_pct") or 0)
    tot, sent = j.get("total") or 0, j.get("sent") or 0
    return int(min(100, sent * 100 / tot)) if tot > 0 else 0


def _job_name(j):
    if j.get("title"):
        return j["title"]
    src = (j.get("sources") or [{}])[0].get("name") or ((j.get("lines") or [""])[0].replace("\\", "/").rsplit("/", 1)[-1])
    return src or "transferencia"


def report_dir():
    return os.path.join(downloads_dir(), "PS5 Directo", "Informes")


def make_report(job_id=None, form=None):
    """Un .zip para pasar a quien te ayuda: registro, ajustes (sin contraseñas), versiones y estado."""
    import zipfile
    import platform
    with LOCK:
        jobs = [dict(j) for j in JOBS if job_id is None or j["id"] == job_id]
    if job_id and not jobs:
        raise E.PipeError("No encuentro esa transferencia")
    os.makedirs(report_dir(), exist_ok=True)
    tag = re.sub(r"[^\w-]+", "_", _job_name(jobs[0]) if job_id else "general")[:40]
    fp = os.path.join(report_dir(), "informe-%s-%s.zip" % (tag, time.strftime("%Y-%m-%d_%H%M")))
    forge = F.find_forge(SETTINGS.get("forge_path"), DATA_DIR)
    info = {"app": "PS5 Directo", "version": VERSION, "date": time.strftime("%Y-%m-%d %H:%M:%S"),
            "os": platform.platform(), "python": sys.version.split()[0],
            "forge": os.path.basename(os.path.dirname(forge)) if forge else None,
            "console_fw": SETTINGS.get("console_fw")}
    if sys.platform == "darwin":       # para el permiso de «Red local» (issue #41)
        info["mac_bundle"] = os.environ.get("PS5D_BUNDLE") or "(sin app: Terminal o python3)"
        try:
            info["mac_lan_blocked"] = mac_lan_blocked()
        except Exception:
            pass
    try:
        info["connection"] = test_connection(cfg_snapshot())
    except Exception as e:
        info["connection"] = str(e)
    try:
        info["network"] = net_mismatch(cfg_snapshot()) or "PC y PS5 en la misma red"
    except Exception:
        pass
    summary = []
    form = form if isinstance(form, dict) else {}
    told = ""
    if any(str(form.get(k) or "").strip() for k in ("doing", "what", "steps")):
        told = ("Qué estaba haciendo: %s\n\nQué pasó:\n%s\n\nPasos para que vuelva a pasar:\n%s\n"
                % (str(form.get("doing") or "-")[:200], str(form.get("what") or "-")[:5000],
                   str(form.get("steps") or "-")[:5000]))
    with zipfile.ZipFile(fp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("version_y_conexion.json", json.dumps(info, ensure_ascii=False, indent=1))
        if told:
            z.writestr("lo_que_paso.txt", told)
        z.writestr("ajustes_sin_contrasenas.json", json.dumps(_clean_settings(), ensure_ascii=False, indent=1))
        for j in jobs:
            name = re.sub(r"[^\w-]+", "_", (j.get("title") or j["id"]))[:40] + "_" + j["id"]
            z.writestr("transferencias/%s.json" % name, json.dumps(_clean_job(j), ensure_ascii=False, indent=1))
            z.writestr("transferencias/%s.txt" % name, "\n".join(j.get("log") or []))
            dg = diagnose(j) if j.get("status") in ("error", "pausado", "cancelado") else None
            summary.append("%s [%s]%s" % (j.get("title") or j["id"], j.get("status"),
                                          (": " + (j.get("error") or "")) if j.get("error") else ""))
            if dg:
                for it in dg["items"]:
                    summary.append("  - " + it["cause"])
        if job_id is None:
            z.writestr("actividad.json", json.dumps(read_history()[-60:], ensure_ascii=False, indent=1))
            with NOTIF_LOCK:
                z.writestr("avisos.json", json.dumps(NOTIFS[:60], ensure_ascii=False, indent=1))
        try:   # registro tecnico del programa (sin el codigo de acceso de la sesion)
            with open(os.path.join(DATA_DIR, "ps5directo.log"), encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()[-400:]
            z.writestr("registro_del_programa.txt",
                       "".join(re.sub(r"([#?&]t=)[\w-]+", r"\1(oculto)", ln) for ln in lines))
        except OSError:
            pass
        if sys.platform == "darwin":   # registro del lanzador de la app de Mac (cómo arrancó, Rosetta, Aplicaciones…)
            try:
                with open(os.path.expanduser("~/Library/Application Support/PS5 Directo/lanzador.log"),
                          encoding="utf-8", errors="replace") as fh:
                    z.writestr("lanzador_mac.txt", "".join(fh.readlines()[-200:]))
            except OSError:
                pass
        with AUTOBUG_LOCK:
            if AUTOBUG["items"]:
                z.writestr("fallos_detectados.json", json.dumps(AUTOBUG["items"], ensure_ascii=False, indent=1))
        z.writestr("LEEME.txt", "Informe de PS5 Directo %s (%s)\n\n%s%s\n\nNo lleva contraseñas. Pásaselo a quien te "
                   "ayude.\n" % (VERSION, info["date"], (told + "\n") if told else "", "\n".join(summary)))
    return fp


# ---------------------------------------------------------------------------
# Comprobar arranque: por que una aplicacion de la Biblioteca no abre (solo lectura)
# ---------------------------------------------------------------------------

LAUNCH_CODES = {
    "SIGBUS": "La aplicación leyó memoria que no podía. Si está en LZ4, casi seguro que ese ejecutable no usa AMPR y "
              "no es compatible: vuelve a ponerla sin LZ4 (carpeta o .exfat) o usa «Imagen comprimida .ffpfsc».",
    "SIGSEGV": "La aplicación se ha cerrado por un fallo de memoria. Si está en LZ4, prueba la versión sin convertir. "
               "Si no, puede faltar un backport para tu firmware o estar dañada: vuelve a enviarla.",
    "CE-107750-0": "La consola no puede abrir los archivos: suele ser un problema de permisos. Pulsa «Permisos» "
                   "en la tarjeta (pone 777) y prueba otra vez.",
    "CE-108255-1": "La aplicación se ha cerrado por un error al arrancar. Si es LZ4, prueba la versión sin convertir "
                   "o .exfat; si no, mira el firmware que pide y el backport.",
    "CE-100005-6": "La consola no puede leer los datos: pueden estar incompletos o dañados. Vuelve a enviarla.",
    "CE-100002-3": "Pide una versión del sistema más nueva. Busca una versión con backport para tu firmware.",
    "CE-34878-0": "La aplicación se ha cerrado por un error. Prueba a reiniciar la consola y vuelve a abrirla; si "
                  "sigue, vuelve a enviarla o prueba otro formato.",
    "CE-30005-8": "Error al leer los datos de la aplicación. Vuelve a enviarla.",
}
LOG_RX = re.compile(r"(?i)\.(log|txt)$")


def _console_now(f):
    """La hora segun la consola (su FTP puede ir con otra zona horaria que el PC): crea un archivo vacio en la
    carpeta de trabajo, mira la fecha que le pone y lo borra."""
    import io
    p = WORK_ROOT + "/.reloj"
    try:
        E.Ftp.mkdirs(f, WORK_ROOT)
        f.storbinary("STOR " + p, io.BytesIO(b""))
        mt = dict(E.ftp_listdir(f, WORK_ROOT)).get(".reloj", {}).get("mtime")
        try:
            f.delete(p)
        except ftplib.all_errors:
            pass
        return mt or time.time()
    except ftplib.all_errors:
        return time.time()


def _recent_logs(f, roots, since, limit=6):
    """Archivos .log/.txt modificados despues de 'since' (hasta 3 niveles), con sus ultimas lineas."""
    found = []

    def walk(path, depth):
        try:
            ls = E.ftp_listdir(f, path)
        except ftplib.all_errors:
            return
        for n, v in ls:
            p = path.rstrip("/") + "/" + n
            if v["type"] == "dir":
                if depth < 3 and n not in ("homebrew", "pkg", "ps5directo") and not n.startswith("."):
                    walk(p, depth + 1)
            elif LOG_RX.search(n) and (v.get("mtime") or 0) >= since and (v.get("size") or 0) < 64 * 1024 * 1024:
                found.append((v.get("mtime") or 0, p, v.get("size") or 0))
    for r in roots:
        walk(r, 0)
    found.sort(reverse=True)
    out = []
    for mt, p, sz in found[:limit]:
        try:
            raw = F.ftp_read(f, p, max(0, sz - 6000), 6000).decode("utf-8", "replace")
        except Exception:
            raw = ""
        out.append({"path": p, "mtime": mt, "tail": raw[-6000:]})
    return out


def launch_check(path, minutes=30, quick=False):
    cfg = cfg_snapshot()
    path = fm_clean(path)
    checks = []

    def add(level, text, fix=""):
        checks.append({"level": level, "text": text, "fix": fix})
    info = {}

    def run(f):
        is_dir = True
        try:
            ls = {n: v for n, v in E.ftp_listdir(f, path)}
        except ftplib.all_errors:
            is_dir = False
            ls = {}
        if not is_dir:
            add("info", "Es una imagen (%s): lo de dentro solo se puede revisar cuando ShadowMountPlus la monta."
                % posixpath.basename(path), "Si no aparece en el menú, prueba a enviarla como carpeta o .exfat.")
        else:
            sce = {}
            if "sce_sys" in ls:
                sce = {n: v for n, v in E.ftp_listdir(f, path + "/sce_sys")}
            if "eboot.bin" in ls:
                add("ok", "Tiene eboot.bin (el ejecutable principal).")
                mode = ls["eboot.bin"].get("mode")
                if mode is not None and (mode & 0o111) == 0:
                    add("bad", "eboot.bin no tiene permiso de ejecución.", "Pulsa «Permisos» en la tarjeta (pone 777).")
            else:
                add("bad", "Falta eboot.bin: la aplicación no puede arrancar.", "Vuelve a enviarla: está incompleta.")
            if "param.json" in sce or "param.sfo" in sce:
                add("ok", "Tiene sce_sys/param.json.")
            else:
                add("bad", "Falta sce_sys/param.json: la consola no sabe qué es.", "Vuelve a enviarla: está incompleta.")
            if "icon0.png" not in sce:
                add("warn", "Falta la portada (icon0.png). No impide arrancar.")
            facts = {}
            if "param.json" in sce:
                try:
                    facts = F.param_facts(F.ftp_read(f, path + "/sce_sys/param.json", 0, 512 * 1024)
                                          .decode("utf-8-sig", "replace"))
                except Exception:
                    pass
            info.update(tid=facts.get("tid") or E.title_id(posixpath.basename(path)), title=facts.get("title"))
            fw_exe = None
            if "eboot.bin" in ls:
                try:
                    fw_exe = F.exe_firmware(lambda off, n: F.ftp_read(f, path + "/eboot.bin", off, n))
                except Exception:
                    pass
            backport = "fakelib" in ls or "fakelib2" in ls
            info["fakelib"] = backport
            need = (fw_exe if backport else None) or facts.get("fw_param") or fw_exe
            mine = (SETTINGS.get("console_fw") or "").strip()
            if need and mine:
                ok = F.fw_ok(mine, need)
                if ok is False:
                    add("bad", "Pide firmware %s y tu PS5 tiene %s." % (need, mine),
                        "Necesitas una versión con backport para tu firmware.")
                elif ok:
                    add("ok", "Firmware: pide %s y tu PS5 tiene %s." % (need, mine))
            elif need:
                add("info", "Pide firmware %s. Pon el de tu PS5 en Ajustes para comprobarlo." % need)
            if backport:
                add("info", "Lleva backport (carpeta fakelib).")
                # ampr-emu-ng de los empaquetados con PS5 Dump Forge: si es vieja, suele ser lo que hace fallar el título
                for fl in [d for d in ("fakelib", "fakelib2") if d in ls]:
                    buf = bytearray()
                    try:
                        f.retrbinary("RETR %s/%s/libSceAmpr.sprx" % (path, fl), buf.extend, 65536)
                    except ftplib.all_errors:
                        continue
                    cur = _ampr_ver(bytes(buf))
                    try:
                        last = ampr_latest()[0] if cur else ""
                    except Exception:
                        last = ""
                    if cur and last and _ver_tuple(cur) < _ver_tuple(last):
                        add("warn", "Lleva ampr-emu-ng %s y ya hay la %s. Si se cierra al arrancar o al cargar partida, "
                                    "suele arreglarlo la nueva." % (cur, last),
                            "Ponla en Sistema › «AMPR de tus títulos empaquetados» (o deja que PS5 Directo lo haga solo).")
                    elif cur:
                        add("ok", "ampr-emu-ng %s, al día." % cur)
            # LZ4 / AMPR
            amp = [n for n in ls if n.lower().startswith("ampr_assets")]
            if amp:
                vols = [n for n in amp if n.lower() != "ampr_assets.index" and not n.lower().endswith((".crc", ".runtime"))]
                if "ampr_assets.index" not in [n.lower() for n in amp]:
                    add("bad", "Está empaquetada en LZ4 pero falta ampr_assets.index.", "Vuelve a convertirla o envíala sin convertir.")
                else:
                    add("ok", "LZ4: tiene el índice de paquetes (%d archivos de datos)." % len(vols))
                if not any(n.lower() == "ampr_emu.index" for n in ls):
                    add("warn", "LZ4: falta ampr_emu.index.", "Si no arranca, vuelve a convertirla o envíala sin convertir.")
                if not any(n.lower().endswith(".runtime") for n in amp):
                    add("info", "LZ4: no lleva perfil .runtime (usa los valores por defecto). Si se cierra al arrancar, "
                        "es una causa habitual.", "Prueba a enviarla sin convertir, como carpeta o .exfat.")
                empty = [n for n in vols if not ls[n].get("size")]
                if empty:
                    add("bad", "LZ4: hay archivos de datos vacíos (%s)." % ", ".join(empty[:4]), "Vuelve a enviarla.")
                fl = [d for d in ("fakelib", "fakelib2") if d in ls]
                has_ampr = False
                for d in fl:
                    try:
                        has_ampr |= any("ampr" in n.lower() for n, _ in E.ftp_listdir(f, path + "/" + d))
                    except ftplib.all_errors:
                        pass
                if has_ampr:
                    add("ok", "LZ4: lleva el emulador AMPR en su fakelib.")
                else:
                    add("warn", "LZ4: no encuentro el emulador AMPR (libSceAmpr) en fakelib.",
                        "Sin él los datos empaquetados no se pueden leer. Vuelve a convertirla.")
                info["lz4"] = True
                # LZ4 solo funciona si cada ejecutable lee sus datos con AMPR (las colecciones llevan varios)
                exes = [n for n in ls if not ls[n].get("type") == "dir" and
                        (n.lower() == "eboot.bin" or n.lower().endswith((".elf", ".self")))]
                no_ampr = []
                for n in sorted(exes, key=lambda x: x.lower() != "eboot.bin")[:8]:
                    try:
                        r = F.exe_uses_ampr(lambda off, k, n=n: F.ftp_read(f, path + "/" + n, off, k))
                    except Exception:
                        r = None
                    if r is False:
                        no_ampr.append(n)
                tid0 = (facts.get("tid") or E.title_id(posixpath.basename(path)) or "").upper()
                forge_no = bool((lib_load()["titles"].get(tid0) or {}).get("no_ampr"))
                if no_ampr or forge_no:
                    who = ", ".join(no_ampr) if no_ampr else "el título"
                    verb = "no leen" if len(no_ampr) > 1 else "no lee"
                    add("bad", "LZ4 no sirve con este título: %s %s sus datos con AMPR, así que con LZ4 recibe "
                        "los datos comprimidos sin descomprimir y se cierra (suele salir SIGBUS o «general "
                        "protection fault»)." % (who, verb),
                        "Vuelve a ponerlo sin LZ4 (carpeta o .exfat). Para ahorrar espacio con este título, usa "
                        "«Imagen comprimida .ffpfsc», que no depende de AMPR.")
                    info["lz4_bad"] = True
                elif len(exes) > 1:
                    add("info", "Tiene varios ejecutables (%s): en las colecciones, si uno no usa AMPR se cierra "
                        "al elegirlo aunque el menú arranque bien." % ", ".join(exes[:5]))
            # zstd (PS5 Dump Forge 0.5): ampr_zstd.index + ampr_zstd-NNN.pak, leidos por ampr-emu-ng
            zst = [n for n in ls if n.lower().startswith("ampr_zstd")]
            if zst:
                vols = [n for n in zst if n.lower().endswith(".pak")]
                if "ampr_zstd.index" not in [n.lower() for n in zst]:
                    add("bad", "Está empaquetada en zstd pero falta ampr_zstd.index.", "Vuelve a convertirla o envíala sin convertir.")
                else:
                    add("ok", "zstd: tiene el índice de paquetes (%d archivos de datos)." % len(vols))
                empty = [n for n in vols if not ls[n].get("size")]
                if empty:
                    add("bad", "zstd: hay archivos de datos vacíos (%s)." % ", ".join(empty[:4]), "Vuelve a enviarla.")
                has_rt = False
                for d in [d for d in ("fakelib", "fakelib2") if d in ls]:
                    try:
                        has_rt |= any(n.lower() == "libsceampr.sprx" for n, _ in E.ftp_listdir(f, path + "/" + d))
                    except ftplib.all_errors:
                        pass
                if has_rt:
                    add("ok", "zstd: lleva el emulador AMPR (ampr-emu-ng) en su fakelib.")
                else:
                    add("bad", "zstd: no encuentro el emulador AMPR (fakelib/libSceAmpr.sprx).",
                        "Sin él no puede leer sus datos. Vuelve a convertirla.")
                info["lz4"] = True
            if amp or zst:
                add("info", "Si ShadowMountPlus tiene activada la actualización de fakelib, puede cambiar el emulador AMPR "
                    "de este título por el suyo y entonces no lee sus datos empaquetados.",
                    "Si se cierra al arrancar, desactiva esa opción en ShadowMountPlus y vuelve a enviarlo.")
        # backports de otras carpetas que pueden pisar los de esta
        tid = (info.get("tid") or E.title_id(posixpath.basename(path)) or "").upper()
        if tid:
            for base in ("/data/shadowmount/backports", "/data/shadowmountplus/backports", WORK_ROOT + "/backports"):
                try:
                    names = [n for n, v in E.ftp_listdir(f, base) if tid in n.upper()]
                except ftplib.all_errors:
                    continue
                for n in names:
                    add("warn", "Hay un backport aparte para este título en %s/%s, que puede sustituir al suyo." % (base, n),
                        "Si se cierra al arrancar, prueba a apartar esa carpeta.")
        since = _console_now(f) - minutes * 60
        info["logs"] = [] if quick else _recent_logs(f, ([path] if is_dir else []) + ["/data"], since)
    E.Ftp(cfg).call(run)
    # cierres que ha visto ShadowMountPlus (signal / general protection fault) en los registros recientes
    tid = (info.get("tid") or "").upper()
    if not quick and tid and info.get("fakelib"):
        g = smp_game(tid)
        if g and g.get("fakelib_effective_enabled") is False:
            add("bad", "ShadowMountPlus tiene el fakelib desactivado para este título, así que su backport y su AMPR no se "
                       "aplican al abrirlo.", "Actívalo en la web de ShadowMountPlus (ficha del título › fakelib) y vuelve a abrirlo.")
    for lg in info.get("logs") or []:
        m = None
        for m in re.finditer(r"game error: ([A-Z]{4}\d{5})[^\n]*?: signal: (\d+) \((\w+)\)(?:\s*thread name: (\S+))?",
                             lg.get("tail") or ""):
            pass
        if m and (not tid or m.group(1).upper() == tid):
            sig, thread = m.group(3), m.group(4) or ""
            if info.get("lz4") and sig in ("SIGBUS", "SIGSEGV"):
                if not info.get("lz4_bad"):
                    add("bad", "Se cerró con %s%s y está empaquetado en LZ4: lo más probable es que ese ejecutable no "
                        "lea sus datos con AMPR y no sea compatible con LZ4." % (sig, " en " + thread if thread else ""),
                        "Vuelve a ponerlo sin LZ4 (carpeta o .exfat), o usa «Imagen comprimida .ffpfsc» para ahorrar "
                        "espacio.")
            else:
                add("warn", "ShadowMountPlus vio que se cerró con %s%s." % (sig, " en " + thread if thread else ""),
                    "Mira el registro de abajo. Si acabas de convertirlo, prueba la versión sin convertir.")
            break
    lib = (LIB.get("items") or {}).get("items") or []
    me = next((x for x in lib if x.get("path") == path), {})
    if me.get("dup"):
        add("warn", "Está repetida en %s: dos copias con el mismo Title ID pueden liar a ShadowMountPlus." % ", ".join(me["dup"]),
            "Deja solo una.")
    try:
        caps = [] if quick else media_list()[:4]
    except Exception:
        caps = []
    info.update(path=path, checks=checks, captures=caps, codes=LAUNCH_CODES)
    return info


CHECKALL = {"busy": False, "done": 0, "total": 0, "current": "", "results": [], "error": "", "t": 0}
CHECKALL_CANCEL = threading.Event()


def check_all():
    """«Revisar todo»: «Comprobar arranque» de cada cosa de la Biblioteca, de una vez (sin registros ni capturas)."""
    items = [x for x in ((LIB.get("items") or {}).get("items") or [])
             if x.get("kind") in ("folder", "image") and not x.get("extra") and str(x.get("path", "")).startswith(("/data/", "/mnt/"))]
    with LOCK:
        CHECKALL.update(busy=True, done=0, total=len(items), current="", results=[], error="")
    CHECKALL_CANCEL.clear()
    rank = {"bad": 3, "warn": 2, "info": 1, "ok": 0}
    try:
        for i, it in enumerate(items):
            if CHECKALL_CANCEL.is_set():
                break
            with LOCK:
                CHECKALL.update(done=i, current=it.get("title") or it.get("path"))
            try:
                r = launch_check(it["path"], 0, quick=True)
                probs = [c for c in r.get("checks") or [] if c["level"] in ("bad", "warn")
                         and not c["text"].startswith("Falta la portada")]     # no impide arrancar
                probs.sort(key=lambda c: -rank[c["level"]])
                res = {"path": it["path"], "title": it.get("title") or posixpath.basename(it["path"]), "tid": it.get("tid"),
                       "level": probs[0]["level"] if probs else "ok", "issues": probs[:4]}
            except Exception as e:
                res = {"path": it["path"], "title": it.get("title") or it["path"], "tid": it.get("tid"), "level": "warn",
                       "issues": [{"level": "warn", "text": "No pude revisarlo: %s" % e, "fix": ""}]}
            with LOCK:
                CHECKALL["results"].append(res)
    except Exception as e:
        with LOCK:
            CHECKALL["error"] = str(e)
    finally:
        with LOCK:
            CHECKALL.update(busy=False, done=CHECKALL["total"], current="", t=time.time())


COL = {"busy": False, "items": None, "error": "", "t": 0, "current": ""}
COL_EXT = re.compile(r"(?i)\.(exfat|ffpkg|ffpfs|ffpfsc|pkg|zip|7z|rar|001)$")


def _local_dir_size(path, limit_s=8.0):
    t0, total = time.time(), 0
    for d, _dirs, fs in os.walk(path):
        for n in fs:
            try:
                total += os.path.getsize(os.path.join(d, n))
            except OSError:
                pass
        if time.time() - t0 > limit_s:
            return None
    return total


def collection_scan():
    """Lee las carpetas de la coleccion del PC: aplicaciones en carpeta (sce_sys), imagenes, .pkg y comprimidos."""
    lib = pc_library_dir()
    roots = [lib] + [r for r in (SETTINGS.get("pc_collection") or [])
                     if r and os.path.normcase(os.path.abspath(r)) != os.path.normcase(os.path.abspath(lib))]
    with LOCK:
        COL.update(busy=True, error="", current="")
    items = []
    try:
        known = lib_load().get("titles") or {}
        for root in roots:
            if root == lib and not os.path.isdir(root):
                continue   # la carpeta de la Biblioteca se crea al bajar lo primero
            if not os.path.isdir(root):
                items.append({"path": root, "kind": "missing", "name": root})
                continue
            unread = []
            for d, dirs, fs in os.walk(root, onerror=lambda e: unread.append(getattr(e, "filename", "") or str(e))):
                depth = d[len(root):].count(os.sep)
                with LOCK:
                    COL["current"] = d
                if "sce_sys" in dirs:
                    facts = {}
                    pj = os.path.join(d, "sce_sys", "param.json")
                    if os.path.isfile(pj):
                        try:
                            with open(pj, encoding="utf-8-sig", errors="replace") as fh:
                                facts = F.param_facts(fh.read())
                        except OSError:
                            pass
                    sfo = os.path.join(d, "sce_sys", "param.sfo")
                    if not facts.get("tid") and os.path.isfile(sfo):
                        with open(sfo, "rb") as fh:
                            facts = F.sfo_facts(fh.read())
                    items.append({"path": d, "kind": "folder", "name": os.path.basename(d),
                                  "tid": facts.get("tid") or E.title_id(os.path.basename(d)),
                                  "title": facts.get("title"), "version": facts.get("version"),
                                  "need_fw": facts.get("fw_param") or facts.get("need_fw"),
                                  "size": _local_dir_size(d), "icon": os.path.isfile(os.path.join(d, "sce_sys", "icon0.png"))})
                    dirs[:] = []
                    continue
                if depth >= 4:
                    dirs[:] = []
                for n in sorted(fs):
                    if not COL_EXT.search(n):
                        continue
                    low = n.lower()
                    # de los comprimidos por partes solo cuenta la primera (.part1.rar / .001)
                    if re.search(r"\.part0*([2-9]|[1-9]\d+)\.rar$", low):
                        continue
                    fp = os.path.join(d, n)
                    try:
                        sz = os.path.getsize(fp)
                    except OSError:
                        sz = None
                    kind = "image" if re.search(r"(?i)\.(exfat|ffpkg|ffpfs|ffpfsc)$", n) else (
                        "pkg" if low.endswith(".pkg") else "archive")
                    tid = E.title_id(n)
                    t = known.get((tid or "").upper()) or {}
                    items.append({"path": fp, "kind": kind, "name": n, "tid": tid, "title": t.get("title"),
                                  "size": sz, "ext": posixpath.splitext(low)[1].lstrip(".")})
            # una carpeta que no se pudo leer (disco dormido, NAS caído, permisos): se dice, para no creer que no está
            for u in unread[:20]:
                items.append({"path": u, "kind": "missing", "name": u, "unread": True})
        with LOCK:
            COL.update(items=items, t=time.time())
    except Exception as e:
        traceback.print_exc()
        with LOCK:
            COL["error"] = conn_error_text(e)
    finally:
        with LOCK:
            COL.update(busy=False, current="")


def col_icon(path):
    path = os.path.abspath(path)
    if not any(path.startswith(os.path.abspath(r).rstrip("\\/") + os.sep)
               for r in [pc_library_dir()] + list(SETTINGS.get("pc_collection") or []) if r):
        return None
    fp = os.path.join(path, "sce_sys", "icon0.png")
    if os.path.isfile(fp):
        with open(fp, "rb") as fh:
            return fh.read()
    return None


def media_list():
    """Capturas y videos de la consola (los mas nuevos primero). La PS5 los guarda en
    /user/av_contents/{photo,video}/NPXS40087/<Title ID>/<carpeta>/<fecha>.jpg|jxr|webm."""
    cfg = cfg_snapshot()
    out = []
    files = E.Ftp(cfg).call(lambda f: _ftp_walk_sizes(f, MEDIA_ROOT, [], threading.Event(), skip=("content_tmp",)))
    titles = lib_load().get("titles") or {}
    # la consola guarda una miniatura de cada una: thumbnails/video/…/X.webm.jxr, thumbnails/photo/…/X.jpg.jpeg
    thumbs = {}
    for p, sz in files:
        if "/thumbnail" in p.lower() and sz and posixpath.splitext(p)[1].lower() in MEDIA_TYPES:
            thumbs[posixpath.splitext(posixpath.basename(p))[0].lower()] = p
    for p, sz in files:
        ext = posixpath.splitext(p)[1].lower()
        low = p.lower()
        # miniaturas y copias temporales que hace la consola al compartir
        if ext not in MEDIA_TYPES or "/thumbnail" in low or "/content_tmp/" in low:
            continue
        name = posixpath.basename(p)
        tids = [c for c in p.split("/") if re.match(r"^[A-Z]{4}\d{5}$", c) and c != "NPXS40087"]
        tid = tids[-1] if tids else ""
        m = re.search(r"(20\d{2})(\d{2})(\d{2})_?(\d{2})(\d{2})(\d{2})?", name)
        when = "%s-%s-%sT%s:%s:%s" % (m.group(1), m.group(2), m.group(3), m.group(4), m.group(5),
                                       m.group(6) or "00") if m else ""
        out.append({"path": p, "name": name, "size": sz,
                    "video": MEDIA_TYPES[ext].startswith("video"), "hdr": ext == ".jxr",
                    "thumb": thumbs.get(name.lower()) or "",
                    "tid": tid, "app": (titles.get(tid) or {}).get("title") or "",
                    "when": when, "folder": posixpath.basename(posixpath.dirname(p))})
    # en HDR la consola guarda dos archivos de la misma captura (.jxr y, en sdr/, un .jpg): aquí es una sola, que se
    # enseña y se envía con el .jpg (los colores son los buenos) y, al bajarla al PC, van los dos como siempre
    sdr = {posixpath.splitext(x["name"])[0]: x for x in out if "/av_contents/sdr/" in x["path"] and not x["video"]}
    keep = []
    for x in out:
        twin = sdr.get(posixpath.splitext(x["name"])[0]) if x["hdr"] else None
        if twin is not None and twin is not x:
            twin.update(hdr=True, pair=x["path"], size=twin["size"] + x["size"], thumb=twin["thumb"] or x["thumb"])
        else:
            keep.append(x)
    keep.sort(key=lambda x: (x["when"] or "", x["name"]), reverse=True)
    keep = keep[:3000]
    try:
        _save_json(MEDIA_LIST_FILE, {"ip": cfg.get("ps5_ip") or "", "items": keep})
    except Exception:
        pass
    return keep


def media_saved():
    """La lista de capturas de la última vez, si es de esta consola (para enseñarla al momento)."""
    try:
        with open(MEDIA_LIST_FILE, encoding="utf-8") as fh:
            d = json.load(fh)
        return d["items"] if d.get("ip") == (cfg_snapshot().get("ps5_ip") or "") else []
    except Exception:
        return []


# Un solo PowerShell abierto que va convirtiendo las .jxr que se le piden: arrancar uno por miniatura (casi un segundo cada
# vez) era lo que hacía que la galería tardara tanto la primera vez. Se cierra solo tras un rato sin usarse.
_JXR_PS = (
    "Add-Type -AssemblyName PresentationCore;"
    "$u=[Text.Encoding]::UTF8;"
    "while($null -ne ($l=[Console]::In.ReadLine())){ try{"
    " $p=$l.Split('|'); $a=$u.GetString([Convert]::FromBase64String($p[0])); $b=$u.GetString([Convert]::FromBase64String($p[1]));"
    " $s=[IO.File]::OpenRead($a);"
    " try{ $d=[System.Windows.Media.Imaging.BitmapDecoder]::Create($s,"
    " [System.Windows.Media.Imaging.BitmapCreateOptions]::None,"
    " [System.Windows.Media.Imaging.BitmapCacheOption]::OnLoad) } finally { $s.Close() };"
    " $c=New-Object System.Windows.Media.Imaging.FormatConvertedBitmap($d.Frames[0],"
    " [System.Windows.Media.PixelFormats]::Bgr24, $null, 0);"
    " $e=New-Object System.Windows.Media.Imaging.JpegBitmapEncoder; $e.QualityLevel=90;"
    " $e.Frames.Add([System.Windows.Media.Imaging.BitmapFrame]::Create($c));"
    " $o=[IO.File]::Create($b); try{ $e.Save($o) } finally { $o.Close() };"
    " [Console]::Out.WriteLine('OK') } catch { [Console]::Out.WriteLine('NO') }; [Console]::Out.Flush() }")


class _JxrWorker:
    broken = False              # este PC no se lleva bien con esto: se convierte como siempre, de una en una

    def __init__(self):
        self.p, self.timer = None, None

    def _open(self):
        import queue
        import subprocess
        self.p = subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _JXR_PS],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.q = queue.Queue()

        def reader(p=self.p, q=self.q):
            for ln in p.stdout:
                q.put(ln.strip())
            q.put("")
        threading.Thread(target=reader, daemon=True).start()

    def close(self):
        p, self.p = self.p, None
        if p:
            for fn in (p.stdin.close, p.kill):
                try:
                    fn()
                except Exception:
                    pass

    def run(self, src, dst, timeout=30):
        """True si ha dejado la imagen hecha."""
        import base64
        if self.timer:
            self.timer.cancel()
        try:
            if not self.p or self.p.poll() is not None:
                self._open()
            e = lambda t: base64.b64encode(t.encode("utf-8")).decode("ascii")
            self.p.stdin.write(e(src) + "|" + e(dst) + "\n")
            self.p.stdin.flush()
            ok = self.q.get(timeout=timeout) == "OK" and os.path.isfile(dst) and os.path.getsize(dst) > 0
        except Exception:
            ok = False
        if not ok:
            self.close()                     # por si se ha quedado a medias: la siguiente empieza de limpio
        return ok


_JXR_IDLE = [_JxrWorker(), _JxrWorker()]


def _jxr_view(src, dst):
    """La vista en JPG de una .jxr. Se escribe con otro nombre y se cambia al acabar: nunca se sirve una a medias."""
    tmp = "%s.%d.tmp.jpg" % (dst[:-4], threading.get_ident())
    ok = False
    try:
        if os.name == "nt" and not _JxrWorker.broken:
            with LOCK:
                w = _JXR_IDLE.pop() if _JXR_IDLE else _JxrWorker()
            ok = w.run(src, tmp)
            with LOCK:
                if len(_JXR_IDLE) < 2:
                    _JXR_IDLE.append(w)
                    w.timer = threading.Timer(60, lambda: _jxr_rest(w))
                    w.timer.daemon = True
                    w.timer.start()
                    w = None
            if w:
                w.close()
        if not ok:
            ok = _jxr_to_jpg(src, tmp)
            if ok and os.name == "nt":
                _JxrWorker.broken = True
        if ok:
            os.replace(tmp, dst)
        return ok
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _jxr_rest(w):
    with LOCK:
        if w not in _JXR_IDLE:
            return                           # justo se está usando
        _JXR_IDLE.remove(w)
    w.close()
    with LOCK:
        _JXR_IDLE.insert(0, _JxrWorker())


def _jxr_to_jpg(src, dst):
    """Vista previa de una captura HDR (.jxr): Windows trae el decodificador de JPEG XR
    (y en Mac se intenta con sips, la herramienta de imagenes del sistema)."""
    if sys.platform == "darwin":
        import subprocess
        try:
            r = subprocess.run(["sips", "-s", "format", "jpeg", src, "--out", dst], capture_output=True, timeout=60)
            return r.returncode == 0 and os.path.isfile(dst) and os.path.getsize(dst) > 0
        except Exception:
            return False
    if os.name != "nt":
        return False
    q = lambda t: "'" + t.replace("'", "''") + "'"
    script = (
        "Add-Type -AssemblyName PresentationCore;"
        "$s=[IO.File]::OpenRead(%s);"
        "try{ $d=[System.Windows.Media.Imaging.BitmapDecoder]::Create($s,"
        " [System.Windows.Media.Imaging.BitmapCreateOptions]::None,"
        " [System.Windows.Media.Imaging.BitmapCacheOption]::OnLoad) } finally { $s.Close() };"
        "$c=New-Object System.Windows.Media.Imaging.FormatConvertedBitmap($d.Frames[0],"
        " [System.Windows.Media.PixelFormats]::Bgr24, $null, 0);"
        "$e=New-Object System.Windows.Media.Imaging.JpegBitmapEncoder; $e.QualityLevel=90;"
        "$e.Frames.Add([System.Windows.Media.Imaging.BitmapFrame]::Create($c));"
        "$o=[IO.File]::Create(%s); try{ $e.Save($o) } finally { $o.Close() }"
    ) % (q(src), q(dst))
    r = _powershell(script, timeout=60)
    return r.returncode == 0 and os.path.isfile(dst) and os.path.getsize(dst) > 0


MEDIA_GET = {}          # lo que se está bajando de la consola: ruta -> {"part", "got", "ev", "err"}
_JXR_SLOTS = threading.BoundedSemaphore(2)      # las vistas de las .jxr se convierten de dos en dos


def _media_fp(path):
    import hashlib
    return os.path.join(MEDIA_DIR, hashlib.sha1(path.encode("utf-8")).hexdigest()[:20] + posixpath.splitext(path)[1].lower())


def media_fetch(path):
    """Empieza (o sigue) la bajada de una captura a la caché del PC. Una sola por archivo aunque la pidan varios."""
    fp = _media_fp(path)
    with LOCK:
        g = MEDIA_GET.get(path)
        if g and not g["ev"].is_set():
            return g
        g = MEDIA_GET[path] = {"part": fp + ".part", "got": 0, "ev": threading.Event(), "err": None}

    def run():
        try:
            os.makedirs(MEDIA_DIR, exist_ok=True)

            def go(f):
                g["got"] = 0
                with open(g["part"], "wb", buffering=0) as fo:
                    def cb(d):
                        fo.write(d)
                        g["got"] += len(d)
                    f.retrbinary("RETR " + path, cb, 256 * 1024)
            E.Ftp(cfg_snapshot()).call(go)
            for i in range(40):          # en Windows no se puede renombrar mientras alguien lo está leyendo
                try:
                    os.replace(g["part"], fp)
                    break
                except PermissionError:
                    if i == 39:
                        raise
                    time.sleep(0.25)
        except Exception as e:
            g["err"] = e
        finally:
            g["ev"].set()
            with LOCK:
                if MEDIA_GET.get(path) is g:
                    del MEDIA_GET[path]
    threading.Thread(target=run, daemon=True).start()
    return g


def media_stream(path):
    """(tamaño, leer(desde, n)) de un vídeo de la consola que se puede ver mientras baja: lo ya bajado sale del PC y,
    si se adelanta el vídeo, ese trozo se pide directamente a la consola. leer = None si ya está entero en el PC."""
    fp = _media_fp(path)
    if os.path.isfile(fp):
        return os.path.getsize(fp), None
    size = E.Ftp(cfg_snapshot()).call(lambda f: E.Ftp.size(f, path))
    if not size:
        raise E.PipeError("No encuentro ese vídeo en la consola")
    g = media_fetch(path)

    def read(off, n):
        end = time.monotonic() + 40
        last = g["got"]
        while True:
            if g["ev"].is_set():
                if g["err"]:
                    raise g["err"]
                with open(fp, "rb") as fh:
                    fh.seek(off)
                    return fh.read(n)
            if g["got"] >= min(size, off + n):
                try:
                    with open(g["part"], "rb") as fh:
                        fh.seek(off)
                        return fh.read(n)
                except OSError:
                    pass                          # justo ha terminado y ya tiene su nombre
            elif off > g["got"] + 8 * 1024 * 1024:
                return E.Ftp(cfg_snapshot()).call(lambda f: F.ftp_read(f, path, off, n))
            if g["got"] != last:
                last, end = g["got"], time.monotonic() + 40
            if time.monotonic() > end:
                raise E.PipeError("La consola ha dejado de mandar el vídeo")
            time.sleep(0.05)
    return size, read


def media_cached(path, preview=False):
    """Copia local (cache) de una captura o video, para verla en el navegador. Con preview,
    una captura HDR (.jxr, que los navegadores no abren) se da convertida a JPG."""
    path = fm_clean(path)
    if not path.startswith(MEDIA_ROOT + "/"):
        raise E.PipeError("Ruta no permitida")
    ext = posixpath.splitext(path)[1].lower()
    if ext not in MEDIA_TYPES:
        raise E.PipeError("Tipo no admitido")
    fp = _media_fp(path)
    if not os.path.isfile(fp):
        g = media_fetch(path)
        g["ev"].wait()
        if g["err"]:
            raise g["err"]
    if preview and ext == ".jxr":
        jpg = fp[:-4] + "_vista.jpg"
        with _JXR_SLOTS:
            if os.path.isfile(jpg) or _jxr_view(fp, jpg):
                return jpg, "image/jpeg"
    return fp, MEDIA_TYPES[ext]
FMT_LABEL = {"plain": "carpeta normal", "ffpkg": "imagen .ffpkg", "exfat": "imagen .exfat", "ffpfs": "imagen .ffpfs",
             "ffpfsc": "imagen comprimida .ffpfsc", "fpkg": "paquete .fpkg", "lz4": "carpeta LZ4",
             "lz4ffpkg": "imagen .ffpkg con LZ4", "zstd": "carpeta zstd", "zstdffpkg": "imagen .ffpkg con zstd"}
FPKG_MAX_FW = "11.60"       # hasta aquí se pueden INSTALAR
KRAKEN_MAX_FW = "14.42"     # hasta aquí se pueden ABRIR sin instalar con Kraken Mount (quer3q, desde la 0.6.2)
FPKG_NG_MAX_FW = "14.42"    # hasta aquí se instalan con kstuff-ng (EchoStretch, v1.06: de 14.00 en adelante, kstuff-14xx.elf)


def fpkg_range():
    """De 12.00 a 14.42: el .fpkg se instala con el kstuff nuevo (kstuff-ng) o se abre sin instalar con Kraken Mount; lo elige el usuario (fpkg_mode)."""
    mine = (SETTINGS.get("console_fw") or "").strip()
    return bool(mine) and F.fw_ok(FPKG_MAX_FW, mine) is False and F.fw_ok(FPKG_NG_MAX_FW, mine) is not False


def fpkg_kraken():
    """True si el .fpkg se deja para Kraken Mount (sin instalar) en vez de para el Instalador de paquetes."""
    return (fpkg_range() and SETTINGS.get("fpkg_mode") != "install"
            and F.fw_ok(KRAKEN_MAX_FW, (SETTINGS.get("console_fw") or "").strip()) is not False)


def lib_load():
    try:
        with open(LIB_FILE, encoding="utf-8") as f:
            d = json.load(f)
        d.setdefault("entries", {})
        d.setdefault("titles", {})
        return d
    except Exception:
        return {"entries": {}, "titles": {}}


def lib_save(d):
    try:
        with LIB_LOCK:
            _save_json(LIB_FILE, d)
    except Exception:
        pass


def remember_title(tid, title=None, need_fw=None, fw_param=None, cover_data_url=None, extra=None):
    """Guarda lo que se sabe de un juego por su Title ID (para ensenar imagenes con nombre y portada)."""
    if not tid:
        return
    import base64
    d = lib_load()
    t = d["titles"].get(tid.upper(), {})
    if title:
        t["title"] = title
    if need_fw:
        t["need_fw"] = need_fw
    if fw_param:
        t["fw_param"] = fw_param
    if extra:
        t.update(extra)
    if cover_data_url and cover_data_url.startswith("data:image/png;base64,"):
        try:
            os.makedirs(COVER_DIR, exist_ok=True)
            fn = "tid-%s.png" % re.sub(r"[^\w]", "", tid.upper())
            with open(os.path.join(COVER_DIR, fn), "wb") as fo:
                fo.write(base64.b64decode(cover_data_url.split(",", 1)[1]))
            t["cover"] = fn
        except Exception:
            pass
    d["titles"][tid.upper()] = t
    lib_save(d)


def forge_maybe_update(job, cfg, exe):
    """Una vez al dia, al convertir: si hay un PS5 Dump Forge mas nuevo en GitHub, lo baja y lo usa. Antes comprueba
    que entiende las opciones que usa PS5 Directo; si no, sigue con la version que ya funcionaba."""
    import shutil
    if (cfg.get("forge_path") or "").strip() or not cfg.get("forge_auto_update", False):
        return exe
    now = time.time()
    if now - float(SETTINGS.get("forge_checked") or 0) < 24 * 3600:
        return exe
    with LOCK:
        SETTINGS["forge_checked"] = now
    save_settings()
    try:
        tag, assets = F.github_release(F.FORGE_REPO)
    except Exception as e:
        jlog(job, "No pude mirar si hay PS5 Dump Forge nuevo (%s): sigo con el que hay" % e)
        return exe
    safe = re.sub(r"[^\w.-]", "_", tag or "")
    bad = set(SETTINGS.get("forge_bad") or [])
    have = os.path.basename(os.path.dirname(exe))
    if not safe or safe == have or safe in bad or os.path.isdir(os.path.join(DATA_DIR, "tools", "forge", safe)):
        return exe
    setj(job, phase="Actualizando PS5 Dump Forge a la %s" % tag)
    try:
        new, _ = F.download_forge(DATA_DIR, log=lambda m: jlog(job, m), release=(tag, assets))
    except Exception as e:
        jlog(job, "No pude bajar PS5 Dump Forge %s (%s): sigo con el que hay" % (tag, e))
        return exe
    ok = F.forge_cli_ok(new)
    if ok is False:
        with LOCK:
            SETTINGS["forge_bad"] = sorted(bad | {safe})
        save_settings()
        shutil.rmtree(os.path.dirname(new), ignore_errors=True)
        jlog(job, "PS5 Dump Forge %s ha cambiado sus opciones y PS5 Directo aún no las conoce: sigo con %s" % (tag, have))
        notify("warn", "PS5 Dump Forge %s no es compatible todavía" % tag,
               "Sigo usando la %s, que funciona. Saldrá una versión de PS5 Directo que la admita." % have,
               key="forgebad:" + safe)
        return exe
    jlog(job, "PS5 Dump Forge actualizado a la %s (antes %s)" % (tag, have))
    # se guardan las dos ultimas versiones; las mas viejas se borran
    root = os.path.join(DATA_DIR, "tools", "forge")
    olds = sorted((d for d in os.listdir(root) if d not in (safe, have)),
                  key=lambda d: os.path.getmtime(os.path.join(root, d)))
    for d in olds:
        shutil.rmtree(os.path.join(root, d), ignore_errors=True)
    return new


FORGE_UPD = {"busy": False, "pct": 0, "text": "", "error": "", "done": ""}


def _vtuple(tag):
    return tuple(int(x) for x in re.findall(r"\d+", tag or "")[:4]) or (0,)


def forge_installed(cfg=None):
    """(version, ruta) del PS5 Dump Forge que se usa. La version sale de la carpeta (tools/forge/v0.5.1)."""
    cfg = cfg or cfg_snapshot()
    exe = F.find_forge(cfg.get("forge_path"), DATA_DIR, skip=tuple(SETTINGS.get("forge_bad") or ()))
    if not exe:
        return "", ""
    if (cfg.get("forge_path") or "").strip():
        return "propio", exe
    d = os.path.basename(os.path.dirname(exe))
    return (d if re.match(r"v?\d", d) else ""), exe


def forge_news(force=False):
    """Mira en GitHub si hay PS5 Dump Forge nuevo (como mucho cada 6 h) y guarda las novedades de cada version
    posterior a la que tienes. No baja nada: eso lo decides tu con «Actualizar»."""
    have, exe = forge_installed()
    with LOCK:
        nw = dict(SETTINGS.get("forge_news") or {})
    if not force and time.time() - float(nw.get("checked") or 0) < 6 * 3600:
        return nw
    try:
        base = F.GH_API + "/repos/%s/releases?per_page=15" % F.FORGE_REPO
        req = urllib.request.Request(base, headers=F._ua())
        with urllib.request.urlopen(req, timeout=20) as r:
            rels = [x for x in json.load(r) if not x.get("draft")]
    except Exception as e:
        nw["error"] = str(e)
        nw["checked"] = time.time()
        with LOCK:
            SETTINGS["forge_news"] = nw
        save_settings()
        return nw
    stable = [x for x in rels if not x.get("prerelease")] or rels
    latest = stable[0] if stable else None
    notes = []
    for x in stable:
        tag = (x.get("tag_name") or "").strip()
        if have and have != "propio" and _vtuple(tag) <= _vtuple(have):
            break
        notes.append({"tag": tag, "date": (x.get("published_at") or "")[:10], "url": x.get("html_url") or "",
                      "body": (x.get("body") or "").strip()[:12000]})
        if len(notes) >= 8:
            break
    nw = {"checked": time.time(), "error": "", "latest": (latest or {}).get("tag_name", ""),
          "latest_url": (latest or {}).get("html_url", ""), "notes": notes}
    with LOCK:
        SETTINGS["forge_news"] = nw
    save_settings()
    lt = nw["latest"]
    if have and have != "propio" and lt and _vtuple(lt) > _vtuple(have) and lt not in (SETTINGS.get("forge_bad") or []):
        notify("info", "PS5 Dump Forge %s ya está disponible (tienes la %s)" % (lt, have),
               "Ajustes → PS5 Dump Forge: «Ver novedades» y «Actualizar» cuando quieras.", key="forgenew:" + lt)
    return nw


def forge_info():
    have, exe = forge_installed()
    with LOCK:
        nw = dict(SETTINGS.get("forge_news") or {})
        bad = list(SETTINGS.get("forge_bad") or [])
        upd = dict(FORGE_UPD)
        auto = bool(SETTINGS.get("forge_auto_update"))
    lt = nw.get("latest") or ""
    has = bool(have and have != "propio" and lt and _vtuple(lt) > _vtuple(have) and lt not in bad)
    return {"ok": True, "installed": have, "path": exe, "latest": lt, "latest_url": nw.get("latest_url", ""),
            "notes": nw.get("notes") or [], "checked": nw.get("checked") or 0, "error": nw.get("error") or "",
            "update": has, "bad": lt in bad, "auto": auto, "custom": have == "propio", "upd": upd}


def forge_update_run():
    """Baja la ultima version de PS5 Dump Forge, comprueba que sigue entendiendo lo que usa PS5 Directo y pasa a
    usarla. Si no vale, se queda con la que habia."""
    import shutil
    have, old = forge_installed()
    try:
        with LOCK:
            FORGE_UPD.update(busy=True, pct=0, text="Mirando la última versión…", error="", done="")
        tag, assets = F.github_release(F.FORGE_REPO)

        a = F._forge_asset(assets) or {}
        total = int(a.get("size") or 0)

        def prog(done):
            with LOCK:
                FORGE_UPD.update(pct=min(99, int(done * 100 / total)) if total else 0,
                                 text="Descargando %s: %s de %s" % (tag, human(done), human(total) if total else "?"))
        with FORGE_LOCK:
            new, tag = F.download_forge(DATA_DIR, progress=prog, release=(tag, assets))
        with LOCK:
            FORGE_UPD.update(pct=100, text="Comprobando que funciona…")
        ok = F.forge_cli_ok(new)
        safe = os.path.basename(os.path.dirname(new))
        if ok is False:
            with LOCK:
                SETTINGS["forge_bad"] = sorted(set(SETTINGS.get("forge_bad") or []) | {safe})
            save_settings()
            shutil.rmtree(os.path.dirname(new), ignore_errors=True)
            raise E.PipeError("PS5 Dump Forge %s ha cambiado sus opciones y esta versión de PS5 Directo aún no las "
                              "conoce: sigues con la %s. Actualiza PS5 Directo cuando salga una versión nueva." % (tag, have or "que tenías"))
        # se guardan las dos ultimas versiones
        root = os.path.join(DATA_DIR, "tools", "forge")
        keep = {safe, os.path.basename(os.path.dirname(old)) if old else ""}
        for d in sorted(os.listdir(root)):
            if d not in keep:
                shutil.rmtree(os.path.join(root, d), ignore_errors=True)
        # que la carpeta nueva sea la mas reciente (find_forge elige por fecha)
        try:
            os.utime(new, None)
        except OSError:
            pass
        with LOCK:
            FORGE_UPD.update(done=tag, text="")
            n = SETTINGS.get("forge_news") or {}
            n["notes"] = [x for x in (n.get("notes") or []) if _vtuple(x.get("tag")) > _vtuple(tag)]
            SETTINGS["forge_news"] = n
        save_settings()
        notify("ok", "PS5 Dump Forge actualizado a la %s" % tag, "Antes tenías la %s." % (have or "—"),
               key="forgeok:" + tag)
    except Exception as e:
        with LOCK:
            FORGE_UPD.update(error=str(e), text="")
    finally:
        with LOCK:
            FORGE_UPD["busy"] = False


def ensure_forge(job, cfg):
    exe = F.find_forge(cfg.get("forge_path"), DATA_DIR, skip=tuple(SETTINGS.get("forge_bad") or ()))
    if exe:
        return forge_maybe_update(job, cfg, exe)
    with FORGE_LOCK:
        exe = F.find_forge(cfg.get("forge_path"), DATA_DIR)
        if exe:
            return exe
        if not SETTINGS.get("forge_consent"):
            raise E.PipeError("Para convertir hace falta PS5 Dump Forge, un programa de otro autor (quer3q, en GitHub). "
                              "No lo bajo sin tu permiso: acéptalo en el PC al añadir la transferencia (o en Sistema), "
                              "o elige «Carpeta normal».")
        setj(job, phase="Descargando PS5 Dump Forge de GitHub (solo la primera vez)")
        try:
            exe, tag = F.download_forge(DATA_DIR, log=lambda m: jlog(job, m))
        except Exception as e:
            raise E.PipeError("No pude descargar PS5 Dump Forge (%s). Bájalo de "
                              "github.com/quer3q/ps5-dump-forge y pon la ruta de ps5-dump-forge.exe en "
                              "Ajustes, o elige 'Carpeta normal'." % e)
        jlog(job, "PS5 Dump Forge %s listo" % tag)
        return exe


# ---------------------------------------------------------------------------
# Torrents (magnet o .torrent): se bajan al PC con aria2 y luego siguen como un archivo del PC
# ---------------------------------------------------------------------------

ARIA2_URL = "https://github.com/aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0-win-64bit-build1.zip"
ARIA2_SHA256 = "67d015301eef0b612191212d564c5bb0a14b5b9c4796b76454276a4d28d9b288"   # fijada: si cambia, no se usa
ARIA2_LOCK = threading.Lock()
_UNITS = {"B": 1, "KIB": 1024, "MIB": 1024 ** 2, "GIB": 1024 ** 3, "TIB": 1024 ** 4}
_ARIA_RX = re.compile(r"\[#(\w+)\s+([\d.]+)(\w*B)/([\d.]+)(\w*B)(?:\((\d+)%\))?([^\]]*)\]")
_PLAY_RX = re.compile(r"(?i)\.(rar|r\d{2,3}|zip|z\d{2}|7z|\d{3}|tar|tgz|gz|bz2|xz|exfat|ffpkg|ffpfs|ffpfsc|ufs|pkg|"
                      r"sfv|md5|sha1)$")


def is_torrent(line):
    t = (line or "").strip().strip('"')
    return bool(re.match(r"(?i)^magnet:\?", t)) or t.lower().split("?")[0].endswith(".torrent")


def _bytes(num, unit):
    return int(float(num) * _UNITS.get(unit.upper(), 1))


def torrent_name(line):
    t = line.strip().strip('"')
    m = re.search(r"(?i)[?&]dn=([^&]+)", t)
    if m:
        return urllib.parse.unquote_plus(m.group(1))
    base = t.split("?")[0].replace("\\", "/").rsplit("/", 1)[-1]
    return re.sub(r"(?i)\.torrent$", "", urllib.parse.unquote(base)) or "torrent"


def ensure_aria2(job, cfg):
    import shutil
    custom = (cfg.get("aria2_path") or "").strip().strip('"')
    if custom and os.path.isfile(custom):
        return custom
    mine = os.path.join(DATA_DIR, "tools", "aria2", "aria2c.exe" if os.name == "nt" else "aria2c")
    if os.path.isfile(mine):
        return mine
    local = os.path.join(HERE, "aria2c.exe" if os.name == "nt" else "aria2c")
    if os.path.isfile(local):
        return local
    w = shutil.which("aria2c")
    if w:
        return w
    if os.name != "nt":
        if sys.platform == "darwin":
            raise E.PipeError("Para bajar torrents hace falta aria2. Instálalo con Homebrew (brew.sh): brew install aria2")
        raise E.PipeError("Para bajar torrents hace falta aria2 (instálalo, por ejemplo: sudo apt install aria2)")
    with ARIA2_LOCK:
        if os.path.isfile(mine):
            return mine
        setj(job, phase="Descargando aria2 para los torrents (solo la primera vez)")
        jlog(job, "Descargando aria2 (el programa que baja los torrents)…")
        os.makedirs(os.path.dirname(mine), exist_ok=True)
        tmp = mine + ".zip"
        try:
            F.http_get(ARIA2_URL, limit=50 * 1024 * 1024, timeout=120, dest=tmp)
            F.check_sha256(tmp, ARIA2_SHA256, "El paquete de aria2")
            import zipfile
            with zipfile.ZipFile(tmp) as z:
                n = next((x for x in z.namelist() if x.lower().endswith("/aria2c.exe")), None)
                if not n:
                    raise E.PipeError("el .zip de aria2 no trae aria2c.exe")
                with z.open(n) as src, open(mine + ".tmp", "wb") as dst:
                    shutil.copyfileobj(src, dst)
            os.replace(mine + ".tmp", mine)
        except Exception as e:
            raise E.PipeError("No pude descargar aria2 para los torrents (%s). Bájalo de github.com/aria2/aria2 y "
                              "copia aria2c.exe en la carpeta de PS5 Directo." % e)
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        jlog(job, "aria2 listo")
        return mine


def run_aria2(job, exe, line, root, cancel):
    """Baja un torrent a root. Devuelve cuando ha terminado (sin compartir despues)."""
    import subprocess
    import shutil
    t = line.strip().strip('"')
    args = [exe, "--dir=" + root, "--seed-time=0", "--bt-save-metadata=true", "--continue=true",
            "--file-allocation=none", "--summary-interval=1", "--show-console-readout=false",
            "--console-log-level=warn", "--enable-color=false", "--auto-save-interval=5",
            "--bt-detach-seed-only=true", "--auto-file-renaming=false", "--allow-overwrite=false",
            "--check-certificate=false" if os.name != "nt" else "--check-certificate=true"]
    if not re.match(r"(?i)^(magnet:|https?://)", t):
        if not os.path.isfile(t):
            raise E.PipeError("No encuentro el archivo .torrent: %s" % t)
        args += ["--torrent-file=" + t]
    else:
        args += [t]
    name = torrent_name(t)
    with LOCK:
        if not job.get("title"):
            job["title"] = name
        job["sources"] = [{"input": t[:200], "name": name, "size": -1, "kind": "url"}]
    setj(job, status="enviando", pc_step="bajar", phase="Torrent: buscando pares y datos del torrent…",
         speed_label="Descarga del torrent", sent_label="Bajado al PC", sent=0, total=-1, speed=0.0, dl_speed=0.0)
    jlog(job, "Bajando el torrent al PC con aria2 en %s" % root)
    os.makedirs(root, exist_ok=True)
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            creationflags=E._NOWIN, cwd=root)
    tail, checked = [], {"space": False}

    def reader():
        for raw in proc.stdout:
            ln = raw.decode("utf-8", "replace").rstrip()
            if not ln:
                continue
            m = _ARIA_RX.search(ln)
            if not m:
                if ln.startswith(("FILE:", "***", "===", "---")) or "Download Progress Summary" in ln:
                    continue
                # aria2 avisa de cosas sin importancia (DHT, IPv6) como "ERROR": solo se muestran si al final falla
                tail.append(ln)
                del tail[:-15]
                continue
            done, tot = _bytes(m.group(2), m.group(3)), _bytes(m.group(4), m.group(5))
            rest = m.group(7) or ""
            dl = re.search(r"DL:([\d.]+)(\w*B)", rest)
            cn = re.search(r"CN:(\d+)", rest)
            sd = re.search(r"SD:(\d+)", rest)
            speed = _bytes(dl.group(1), dl.group(2)) if dl else 0
            if tot <= 0 or "[METADATA]" in ln:
                setj(job, phase="Torrent: consiguiendo los datos del torrent (%s conexiones)" % (cn.group(1) if cn else "0"))
                continue
            if not checked["space"]:
                checked["space"] = True
                free = shutil.disk_usage(root).free
                with LOCK:
                    job["sources"] = [{"input": t[:200], "name": name, "size": tot, "kind": "url"}]
                if tot + GiB > free:
                    job["_stop"] = ("No cabe en el PC: el torrent ocupa %s y en %s hay %s libres. Libera espacio o "
                                    "cambia la carpeta temporal en Ajustes." % (human(tot), root, human(free)))
                    cancel.set()
            peers = ("%s conexiones%s" % (cn.group(1), (", %s compartiendo" % sd.group(1)) if sd else "")) if cn else ""
            setj(job, sent=done, total=tot, speed=float(speed), dl_speed=float(speed),
                 phase="Bajando el torrent al PC: %d%%%s" % (int(done * 100 / tot), (" · " + peers) if peers else ""))
    th = threading.Thread(target=reader, daemon=True)
    th.start()
    while proc.poll() is None:
        if cancel.is_set():
            try:
                proc.terminate()
                proc.wait(10)
            except Exception:
                proc.kill()
            raise E.Cancelled()
        time.sleep(0.5)
    th.join(5)
    if proc.returncode != 0:
        for x in tail[-8:]:
            jlog(job, "aria2: " + x[:200])
        msg = " ".join(x for x in tail[-4:] if x)[-300:] or ("código %s" % proc.returncode)
        raise E.PipeError("No se pudo bajar el torrent: %s" % msg)
    setj(job, sent=max(job.get("total") or 0, job.get("sent") or 0), speed=0.0, dl_speed=0.0)
    jlog(job, "Torrent bajado al PC")


def torrent_outputs(root):
    """Lo que se ha bajado, convertido en lineas para la cola: aplicaciones (carpetas con sce_sys), comprimidos e
    imagenes; si no hay nada de eso, la carpeta tal cual."""
    tops = [os.path.join(root, n) for n in sorted(os.listdir(root))
            if not n.lower().endswith((".aria2", ".torrent")) and not n.startswith(".")]
    apps, files = [], []
    for top in tops:
        if os.path.isfile(top):
            files.append(top)
            continue
        for d, dirs, fs in os.walk(top):
            if "sce_sys" in dirs:
                apps.append(d)
                dirs[:] = []
                continue
            dirs.sort()
            for f in sorted(fs):
                if not f.lower().endswith(".aria2"):
                    files.append(os.path.join(d, f))
    play = [f for f in files if _PLAY_RX.search(f)]
    out = apps + play
    if not out:
        out = tops
    return out


def torrent_stage(job, cfg, cancel):
    lines = list(job["lines"])
    tor = [l for l in lines if is_torrent(l)]
    rest = [l for l in lines if not is_torrent(l)]
    with LOCK:
        job.setdefault("orig_lines", lines)
        job["torrent"] = True
    exe = ensure_aria2(job, cfg)
    root = os.path.join(pc_temp_root(cfg), "torrent", job["id"])
    for t in tor:
        run_aria2(job, exe, t, root, cancel)
    local = torrent_outputs(root)
    if not local:
        raise E.PipeError("El torrent no ha dejado nada en %s" % root)
    jlog(job, "Del torrent sale: %s" % ", ".join(os.path.relpath(x, root) for x in local[:8]) +
         (" y %d más" % (len(local) - 8) if len(local) > 8 else ""))
    with LOCK:
        job["lines"] = local + rest
        job["torrent_dir"] = root
    setj(job, status="comprobando", pc_step="enviar", speed_label="", sent_label="", sent=0, total=-1)
    save_jobs()


def torrent_forget(job):
    """Al quitar un trabajo de torrent de la cola, lo bajado al PC ya no sirve: se borra."""
    if not job.get("torrent"):
        return
    import shutil
    d = job.get("torrent_dir") or os.path.join(pc_temp_root(cfg_snapshot()), "torrent", job["id"])
    threading.Thread(target=shutil.rmtree, args=(d, True), daemon=True).start()


def torrent_cleanup(job):
    d = job.get("torrent_dir")
    if d and os.path.isdir(d) and cfg_snapshot().get("delete_archives", True):
        import shutil
        shutil.rmtree(d, ignore_errors=True)
        jlog(job, "Borrado del PC lo bajado del torrent")


def check_fw_warning(job, tid, title, need_fw, fw_param=None, backport=False):
    """Aviso si el juego pide un firmware mas nuevo que el de tu PS5 (Ajustes)."""
    with LOCK:
        mine = SETTINGS.get("console_fw") or ""
    if not need_fw:
        return
    ok = F.fw_ok(mine, need_fw)
    name = title or tid or "Esta aplicación"
    extra = " (con backport)" if backport else ""
    if ok is None:
        jlog(job, "%s pide firmware %s%s" % (name, need_fw, extra))
        return
    if ok:
        jlog(job, "Firmware: %s pide %s%s y tu PS5 tiene %s: vale" % (name, need_fw, extra, mine))
        return
    msg = ("Ojo: %s pide firmware %s%s y tu PS5 tiene %s: lo más probable es que no arranque. Busca una "
           "versión con backport para tu firmware." % (name, need_fw, extra, mine))
    jlog(job, msg)
    with LOCK:
        job["warning"] = msg
    notify("warn", "No arrancará en tu firmware: %s" % name, msg, {"tab": "Transfers", "job": job["id"]},
           key="fw:%s:%s" % (job["id"], tid))


def _dir_size(path):
    total = 0
    for root, _, files in os.walk(path):
        for n in files:
            try:
                total += os.path.getsize(os.path.join(root, n))
            except OSError:
                pass
    return total


def send_local_as_is(job, cfg, path, cancel, up):
    """Manda un archivo del PC tal cual a la carpeta de destino (por ejemplo, una imagen ya hecha)."""
    dest = (job.get("dest") or cfg["dest"]).rstrip("/")
    name = os.path.basename(path)
    target = dest + "/" + name
    fs = E.FileSource(path).probe()
    jlog(job, "Lo envío tal cual: %s" % name)
    claim_target(job, target)
    setj(job, status="enviando", pc_step="enviar", total=fs.size, sent=0, phase="Enviando %s" % name)
    last = {"v": 0}

    def progress(v, *_):
        if v > last["v"]:
            up(v - last["v"])
            last["v"] = v
        setj(job, sent=v, speed=up.rate())
    E.upload(cfg, target, fs.size, lambda off: fs.stream(off, cfg, cancel, lambda n: None), progress, cancel,
             lambda m: jlog(job, m), local=path)
    setj(job, sent=fs.size)
    with LOCK:
        job["_placed_game"] = name.lower().endswith(E.IMAGE_EXTS)
    return {"mode": "done", "placed": [target], "game": job["_placed_game"]}


def forge_split_archive(job, cfg, cancel, archive, cands):
    """El comprimido trae varios juegos (lo normal: la version normal y un backport) y PS5 Dump Forge
    solo convierte uno. Descomprime en el PC solo el que toca y devuelve su carpeta (None si no se puede)."""
    import subprocess
    import shutil
    exe7 = E.find_7z(cfg.get("sevenzip_path") or "")
    if not exe7:
        jlog(job, "Trae varias aplicaciones y para separarlas hace falta 7-Zip, que no está instalado")
        return None
    try:
        entries, pw = E.open_7z(exe7, archive, cands)
    except E.PipeError as e:
        jlog(job, str(e))
        return None
    if entries is None:
        return None
    roots = sorted({e["path"][:-len("/sce_sys/param.json")] for e in entries
                    if e["path"].lower().endswith("/sce_sys/param.json")})
    if not roots:
        return None
    normal = [r for r in roots if not _backport_label(r)]
    root = normal[0] if normal else roots[0]
    others = [r for r in roots if r != root]
    total = sum(e["size"] for e in entries if e["path"] == root or e["path"].startswith(root + "/"))
    jlog(job, "Trae %d aplicaciones (%s): PS5 Dump Forge solo convierte una, así que descomprimo en el PC solo "
              "%s y convierto eso" % (len(roots), ", ".join(roots), root))
    if others:
        jlog(job, "Lo que no se usa: %s" % ", ".join(others))
    work = os.path.join(pc_temp_root(cfg), "forge", job["id"], "origen")
    folder = os.path.join(work, *root.split("/"))
    if os.path.isfile(os.path.join(work, ".hecho")) and os.path.isfile(os.path.join(folder, "sce_sys", "param.json")):
        jlog(job, "Ya estaba descomprimido en el PC: %s" % root)
        return folder
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work, exist_ok=True)
    free_pc = shutil.disk_usage(work).free
    if total * 2 + GiB > free_pc:
        raise E.PipeError("No cabe en el PC: para separarlo y convertirlo hacen falta unos %s y en %s hay %s "
                          "libres. Libera espacio o elige «Sin convertir»." % (human(total * 2 + GiB), work,
                                                                              human(free_pc)))
    setj(job, status="convirtiendo", pc_step="convertir", phase="Descomprimiendo %s en el PC para convertirlo" % root,
         conv_pct=0, conv_text="")
    errf = tempfile.TemporaryFile()      # a un archivo: con miles de avisos una tubería se llena y 7-Zip se para
    proc = F.child_started(subprocess.Popen(E._7z_cmd(exe7, "x", archive, "-o" + work, root, password=pw),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errf,
                            creationflags=E._NOWIN))
    while proc.poll() is None:
        if cancel.is_set():
            proc.kill()
            raise E.Cancelled()
        done = _dir_size(work) if os.path.isdir(work) else 0
        if total:
            pct = min(99, int(done * 100 / total))
            setj(job, conv_pct=pct, conv_text="Descomprimiendo · %s de %s" % (human(done), human(total)),
                 phase="Descomprimiendo %s en el PC para convertirlo: %d%%" % (root, pct))
        time.sleep(0.5)
    errf.seek(0)
    if proc.returncode != 0:
        err = errf.read().decode("utf-8", "replace").strip()
        jlog(job, "7-Zip dice: %s" % err[-400:])
        raise E.PipeError(E.explain_7z(err)[1])
    if not os.path.isfile(os.path.join(folder, "sce_sys", "param.json")):
        jlog(job, "No encuentro %s después de descomprimir" % root)
        return None
    open(os.path.join(work, ".hecho"), "w").close()
    return folder


def forge_job(job, srcs, cfg, cancel, src_path, created, pc_folder, up):
    """Convierte con PS5 Dump Forge en el PC y envia el resultado. None = mejor como carpeta normal."""
    import shutil
    fmt = job_fmt(job)
    exe = ensure_forge(job, cfg)
    setj(job, status="convirtiendo", pc_step="convertir", phase="Analizando con PS5 Dump Forge",
         conv_pct=0, conv_text="", speed_label="", sent_label="")
    info, pw_ok = None, None
    cands = [None] + password_candidates(job, cfg)
    last = None
    for pw in cands:
        try:
            info = F.forge_inspect(exe, src_path, pw, cancel)
            pw_ok = pw
            break
        except E.PipeError as e:
            last = e
            low = str(e).lower()
            if not any(w in low for w in ("password", "encrypt", "wrong", "contrase", "crc")):
                break
    if info is None and last and "more than one ps5 game" in str(last).lower() and os.path.isfile(src_path):
        sub = forge_split_archive(job, cfg, cancel, src_path, cands)
        if sub:
            return forge_job(job, srcs, cfg, cancel, sub, created, pc_folder, up)
    if info is None:
        jlog(job, "PS5 Dump Forge no puede leerlo: %s" % last)
        if not any(w in str(last).lower() for w in ("password", "encrypt")):
            with LOCK:
                job["warning"] = ("No se ha podido convertir (PS5 Dump Forge: %s). Se ha enviado sin convertir."
                                  % str(last)[:160])
        if last and any(w in str(last).lower() for w in ("password", "encrypt")):
            raise E.PipeError("Ninguna contraseña abre el comprimido. Escríbela en el trabajo o en Ajustes y "
                              "pulsa Reintentar (no se vuelve a descargar).")
        return None
    tid = info.get("title_id") or E.title_id(srcs[0].name)
    title = info.get("title_name")
    need_fw = info.get("backport_firmware") or info.get("firmware")
    remember_title(tid, title, need_fw, info.get("firmware"), info.get("cover"),
                   {"backport": bool(info.get("backport"))})
    if title:
        setj(job, title="%s (%s)" % (title, tid) if tid else title)
    for line in (info.get("findings") or [])[:8]:
        jlog(job, "Forge avisa: %s" % line)
    if info.get("additional_content") and fmt != "plain":
        jlog(job, "Es un DLC o una actualización: no se puede convertir a imagen")
        return None
    lz4 = info.get("lz4") or {}
    extra = []
    zst_src = bool(info.get("zstd_packed"))
    if fmt == "plain" and zst_src:
        extra.append("--zstd-unpack")
        jlog(job, "Viene empaquetado en zstd: lo desempaqueto a archivos normales")
    elif fmt == "plain" and lz4.get("packed"):
        extra.append("--lz4-unpack")
        jlog(job, "Viene empaquetado en LZ4: lo desempaqueto a archivos normales")
    if zst_src and fmt in ("lz4", "lz4ffpkg"):
        raise E.PipeError("Viene empaquetado en zstd y PS5 Dump Forge no lo pasa directo a LZ4. Elige «zstd», "
                          "«Carpeta» o una imagen, o pásalo antes a «Carpeta».")
    if fmt in ("zstd", "zstdffpkg") and not F.forge_has(exe, "--zstd-pack"):
        jlog(job, "Para zstd hace falta PS5 Dump Forge 0.5 o posterior: lo actualizo")
        setj(job, phase="Actualizando PS5 Dump Forge (hace falta para zstd)")
        forge_update_run()
        exe = F.find_forge(cfg.get("forge_path"), DATA_DIR, skip=tuple(SETTINGS.get("forge_bad") or ()))
        if not exe or not F.forge_has(exe, "--zstd-pack"):
            raise E.PipeError("Para zstd hace falta PS5 Dump Forge 0.5 o posterior y no he podido actualizarlo (%s). "
                              "Mira Ajustes → PS5 Dump Forge." % (FORGE_UPD.get("error") or "sin conexión"))
    if fmt == "fpkg":
        mine = (SETTINGS.get("console_fw") or "").strip()
        if mine and F.fw_ok(FPKG_NG_MAX_FW, mine) is False:
            raise E.PipeError("Los .fpkg funcionan hasta el firmware %s y tu PS5 tiene %s. Elige «Imagen .ffpkg» "
                              "(o «Sin convertir») y pulsa Reintentar." % (FPKG_NG_MAX_FW, mine))
        if fpkg_kraken():
            jlog(job, "En tu firmware (%s) el .fpkg no se instala, pero se abre sin instalar con Kraken Mount "
                      "(Descubrir › Mejorar tus títulos). Lo dejo en %s para que lo encuentre" % (mine, job.get("dest") or cfg["dest"]))
        elif fpkg_range():
            jlog(job, "En tu firmware (%s) el .fpkg se instala con el kstuff nuevo (kstuff-ng): lo dejo "
                      "en /data/pkg para el Instalador de paquetes" % mine)
        else:
            jlog(job, "Ojo: los .fpkg se instalan en firmware %s o inferior con kstuff, fpkg-enable y ppr-patch, y hasta "
                      "%s con kstuff-ng (o, hasta %s, abriéndolos sin instalar con Kraken Mount)" % (FPKG_MAX_FW, FPKG_NG_MAX_FW, KRAKEN_MAX_FW))
    if fmt in ("lz4", "lz4ffpkg", "zstd", "zstdffpkg") and not lz4.get("imports_ampr"):
        kind = "zstd" if fmt.startswith("zstd") else "LZ4"
        jlog(job, "Este título no usa AMPR, así que %s no sirve con él" % kind)
        remember_title(tid, extra={"no_ampr": True})
        if fmt in ("lz4", "zstd"):
            img = len(srcs) == 1 and IMAGE_RE.search(srcs[0].name or "")
            msg = ("PS5 Dump Forge dice que este título no usa AMPR, así que no se puede pasar a %s: " % kind
                   + ("se envía sin convertir, tal cual (%s)." % srcs[0].name if img else
                      "se envía sin convertir, como carpeta normal."))
            with LOCK:
                job["warning"] = msg
            setj(job, fmt_real="none")
            jlog(job, msg)
            return None
        fmt = "ffpkg"
        with LOCK:
            job["warning"] = ("PS5 Dump Forge dice que este título no usa AMPR: se envía como imagen .ffpkg "
                              "normal, sin %s." % kind)
        jlog(job, "Lo convierto a imagen .ffpkg normal")
    setj(job, fmt_real=fmt)
    comp = job.get("comp") or ("fast" if fmt in ("fpkg", "lz4", "lz4ffpkg", "zstd", "zstdffpkg") else "balanced")
    if fmt in F.FORGE_COMP and comp in F.FORGE_COMP[fmt]:
        extra += F.FORGE_COMP[fmt][comp]
        jlog(job, "Compresión: %s" % {"fast": "rápida", "balanced": "equilibrada", "smallest": "mínimo tamaño",
                                       "stored": "sin compresión"}[comp])
    # opciones de Dump Forge que se eligen en «Opciones de Dump Forge» (solo si esta versión las conoce)
    for key, flag, note in (
            ("forge_full_verify", "--full-verify", "Compruebo el resultado entero, byte a byte (tarda más)"),
            ("forge_restore_meta", "--restore-metadata", "Pongo los datos de Sony para esta versión del título donde "
                                                         "no coincidan (si no hay internet, sigue igual)"),
            ("forge_remove_backport", "--remove-backport", "Quito las bibliotecas de backport de fakelib (se quedan sus "
                                                           "emuladores)")):
        if SETTINGS.get(key):
            if F.forge_has(exe, flag):
                extra.append(flag)
                jlog(job, note)
            else:
                jlog(job, "Tu PS5 Dump Forge es antiguo y no sabe «%s»: actualízalo en Sistema" % flag)
    if SETTINGS.get("low_prio") and fmt in ("fpkg", "ffpfsc") and F.forge_has(exe, "--threads"):
        n = max(1, (os.cpu_count() or 2) // 2)
        extra += ["--threads", str(n)]
        jlog(job, "Usar menos el PC: comprimo con %d de %d núcleos" % (n, os.cpu_count() or 2))
    if fmt in ("lz4", "lz4ffpkg"):
        jlog(job, "LZ4 es experimental: con algunos títulos no arranca o se cuelga al guardar partida")
    if fmt in ("zstd", "zstdffpkg"):
        jlog(job, "zstd es nuevo: comprueba que arranca antes de borrar el original. Si ShadowMountPlus tiene activada "
                  "la actualización de fakelib, desactívala para este título")
    check_fw_warning(job, tid, title, need_fw, info.get("firmware"), bool(info.get("backport")))
    bf = E.BFpilot(cfg)
    dest = "/data/pkg" if fmt == "fpkg" and not fpkg_kraken() else (job.get("dest") or cfg["dest"]).rstrip("/")
    ext = F.FORGE_FORMATS[fmt][1]
    base = tid or E.safe_name(E.display_name(srcs[0].name))[:50]
    name = (base + ext) if ext else (base + "-app")
    target = dest + "/" + name
    disk = disk_of(dest)
    margin = margin_bytes(disk)
    keep = job.get("where") == "keep"
    if not keep:
        check_duplicates_first(job, bf, tid, exclude=target)
    total = int(info.get("total_bytes") or 0)
    work = os.path.join(pc_temp_root(cfg), "forge", job["id"])
    os.makedirs(work, exist_ok=True)
    out = os.path.join(work, name)
    marker = os.path.join(work, ".hecho-" + fmt)
    if not (os.path.exists(out) and os.path.isfile(marker)):
        free_pc = shutil.disk_usage(work).free
        need_pc = int(total * 1.05) + GiB
        if total and need_pc > free_pc:
            raise E.PipeError("No cabe en el PC: la %s ocupará hasta %s y en %s hay %s libres. Libera espacio, "
                              "cambia la carpeta temporal en Ajustes o elige 'Carpeta normal'."
                              % (FMT_LABEL[fmt], human(need_pc), work, human(free_pc)))
        free = free_space(bf, disk) if (not keep and bf.alive()) else None
        est = int(total * (0.5 if fmt in ("ffpfsc", "lz4", "lz4ffpkg", "zstd", "zstdffpkg") else 0.9 if fmt == "fpkg" else 1.02))
        if free is not None and total and est + margin > free:
            raise no_space(job, est, free, "Lo más probable es que no quepa en la PS5: la %s ocupará unos %s, hay "
                           "%s libres y dejo %s de margen." % (FMT_LABEL[fmt], human(est), human(free),
                                                               human(margin)), disk)
        for p in (out, out + ".part"):
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
            elif os.path.exists(p):
                os.remove(p)
        jlog(job, "Convirtiendo a %s con PS5 Dump Forge (%s sin convertir)" % (FMT_LABEL[fmt], human(total)))
        t0 = {"t": 0.0}

        def prog(stage, done, tot):
            now = time.time()
            if now - t0["t"] < 0.4:
                return
            t0["t"] = now
            pct = int(done * 100 / tot) if tot else 0
            label = F.FORGE_STAGES.get(stage, stage)
            setj(job, conv_pct=pct, conv_text="%s · %s de %s" % (label, human(done), human(tot) if tot else "?"),
                 phase="Convirtiendo a %s: %s %d%%" % (FMT_LABEL[fmt], label, pct))
        F.forge_convert(exe, src_path, out, fmt, pw_ok, cancel, prog, lambda m: jlog(job, "Forge: " + m), extra)
        with open(marker, "w") as fh:
            fh.write("ok")
    if os.path.isdir(out):
        ampr_freshen_dir(out, lambda m: jlog(job, m))
    size = _dir_size(out) if os.path.isdir(out) else os.path.getsize(out)
    jlog(job, "Listo en el PC: %s (%s)" % (name, human(size)))
    if total and size:
        jlog(job, "Ocupa %s frente a %s sin convertir" % (human(size), human(total)))
    if keep:
        dst = _unique_path(os.path.join(keep_dir(job), name))
        shutil.move(out, dst)
        shutil.rmtree(work, ignore_errors=True)
        setj(job, conv_pct=100)
        return {"mode": "keep", "path": dst}
    free = free_space(bf, disk) if bf.alive() else None
    if free is not None and size + margin > free:
        raise no_space(job, size, free, "No cabe en la PS5: la %s ocupa %s, hay %s libres y dejo %s de margen. "
                       "Libera espacio y pulsa Reintentar (no se vuelve a convertir)."
                       % (FMT_LABEL[fmt], human(size), human(free), human(margin)), disk)
    setj(job, status="enviando", pc_step="enviar", total=size, sent=0, conv_pct=100, conv_text="",
         phase="Enviando %s" % name)
    last = {"v": 0}

    def progress(v, *_):
        if v > last["v"]:
            up(v - last["v"])
            last["v"] = v
        setj(job, sent=v, speed=up.rate())
    if target.rstrip("/") not in set(job.get("own_paths") or []) and bf.alive() and bf.exists(target):
        # en el destino ya hay algo con ese nombre que no es de este trabajo: no se mezcla con lo convertido
        if os.path.isdir(out) and not bf.exists(target + "/sce_sys/param.json"):
            jlog(job, "En %s había un envío anterior a medias: lo sustituyo" % target)
            bf.delete(target, cancel)
        else:
            target = resolve_existing(job, target, bf.exists, lambda t: bf.delete(t, cancel), tid)
    claim_target(job, target)
    watch = start_space_watch(job, bf, cancel, "el envio", disk)
    try:
        if os.path.isdir(out):
            src = E.FolderSource(out).probe()
            sent, skipped, resumed = E.upload_tree(dict(cfg, _memo_dir=SENT_DIR), src, target, cancel, lambda m: jlog(job, m),
                                                   lambda v, rel: progress(v))
            jlog(job, "Carpeta enviada: %d archivos nuevos, %d ya estaban, %d continuados" % (sent, skipped, resumed))
            if bf.alive():
                fix_game_perms(job, bf, target, cancel)
        else:
            fs = E.FileSource(out).probe()
            # se escribe como .ps5part y se renombra al final: ShadowMountPlus no ve una imagen a medias
            E.upload(cfg, target, fs.size, lambda off: fs.stream(off, cfg, cancel, lambda n: None),
                     progress, cancel, lambda m: jlog(job, m), local=out)
    finally:
        watch.set()
    setj(job, sent=size)
    shutil.rmtree(work, ignore_errors=True)
    if created and cfg.get("delete_archives", True):
        for pth in created:
            try:
                os.remove(pth)
            except OSError:
                pass
        try:
            os.rmdir(pc_folder)
        except OSError:
            pass
        jlog(job, "Borradas del PC las partes descargadas")
    with LOCK:
        job["_placed_game"] = True
    return {"mode": "done", "placed": [target], "game": True}


def _unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = (path, "") if os.path.isdir(path) else os.path.splitext(path)
    k = 2
    while os.path.exists("%s (%d)%s" % (base, k, ext)):
        k += 1
    return "%s (%d)%s" % (base, k, ext)


def keep_dir(job):
    d = (job.get("pcdir") or "").strip().strip('"')
    return d if d and os.path.isabs(d) else pc_library_dir()


def keep_on_pc_job(job, srcs, cancel):
    """Modo «Solo en el PC»: baja todo, une las partes, descomprime y lo deja en una carpeta del PC.
    No toca la consola. Devuelve la ruta final."""
    import shutil
    import subprocess
    cfg = cfg_snapshot()
    cfg["_limit_bps"] = live_limit_bps
    mine = bool(job.get("torrent"))     # lo bajado por torrent si se puede mover
    local = srcs[0].kind == "folder" or (all(s.kind == "file" for s in srcs) and not mine)
    fmt0 = job.get("fmt") if job.get("fmt") in F.FORGE_FORMATS else ""
    if local and (job.get("keep_steps") or "extract") == "convert" and fmt0 and fmt0 != "plain":
        # convertir lo que ya tienes en el PC (un .pkg, una carpeta, una imagen) a otro formato, sin mandar nada:
        # el resultado queda en tu carpeta de destino y el original no se toca
        first = srcs[0].path if len(srcs) == 1 else E.first_volume([x.path for x in srcs])
        work = os.path.join(pc_temp_root(cfg), "local-" + job["id"])
        os.makedirs(work, exist_ok=True)
        try:
            res = forge_job(job, srcs, cfg, cancel, first, [], work, Meter())
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if isinstance(res, dict) and res.get("mode") == "keep":
            return res["path"]
        raise E.PipeError("PS5 Dump Forge no ha podido convertirlo a %s." % FMT_LABEL.get(fmt0, fmt0))
    if srcs[0].kind == "folder" or (all(s.kind == "file" for s in srcs) and not mine
                                    and not E.is_archive(E.first_volume([x.name for x in srcs]))):
        raise E.PipeError("Eso ya está en tu PC. Para convertirlo a otro formato sin mandarlo, en «Solo a mi PC» "
                          "elige «Convertir» y el formato (LZ4, zstd, .ffpkg…).")
    dest_root = keep_dir(job)
    os.makedirs(dest_root, exist_ok=True)
    names = [s.name for s in srcs]
    folder = pc_job_folder(job, cfg, srcs)
    dl = Meter()
    stop_speed = threading.Event()

    def speed_loop():
        while not stop_speed.wait(1):
            if job.get("pc_step") == "bajar":
                setj(job, speed=dl.rate(), dl_speed=0.0)
    threading.Thread(target=speed_loop, daemon=True).start()
    try:
        setj(job, status="enviando", total=sum(max(0, s.size) for s in srcs), sent=0, pc_step="bajar",
             speed_label="Descarga al PC", sent_label="Bajado al PC")
        local, created = fetch_to_pc(job, srcs, cfg, cancel, dl, folder)
        stop_speed.set()
        setj(job, speed=0.0)
        first = local[E.first_volume(names)]
        steps = job.get("keep_steps") or "extract"
        fmt = job.get("fmt") if job.get("fmt") in F.FORGE_FORMATS else ""
        if steps == "convert" and fmt and fmt != "plain":
            res = forge_job(job, srcs, cfg, cancel, first, created, folder, Meter())
            if isinstance(res, dict) and res.get("mode") == "keep":
                for c in created:
                    try:
                        os.remove(c)
                    except OSError:
                        pass
                pc_drop_folder(cfg, folder)
                return res["path"]
            jlog(job, "No se ha convertido: lo dejo descomprimido, sin convertir")
        raw_split = (not E.is_archive(first) and len(names) > 1
                     and all(E.SPLIT_RAW_RE.match(n) for n in names))
        if raw_split and steps != "dl":
            # una imagen partida en .001, .002...: se une en un solo archivo
            base = E.SPLIT_RAW_RE.match(names[0]).group("base")
            dst = _unique_path(os.path.join(dest_root, base))
            setj(job, status="convirtiendo", pc_step="descomprimir", conv_pct=0, phase="Uniendo las partes")
            tot, done = sum(os.path.getsize(local[n]) for n in names), 0
            with open(dst + ".part", "wb") as fo:
                for n in sorted(names, key=E.volume_order):
                    with open(local[n], "rb") as fi:
                        while True:
                            if cancel.is_set():
                                raise E.Cancelled()
                            b = fi.read(8 * 1024 * 1024)
                            if not b:
                                break
                            fo.write(b)
                            done += len(b)
                            setj(job, conv_pct=int(done * 100 / max(1, tot)))
            os.replace(dst + ".part", dst)
            for c in created:
                try:
                    os.remove(c)
                except OSError:
                    pass
            pc_drop_folder(cfg, folder)
            return dst
        if job.get("raw") or steps == "dl" or not E.is_archive(first):
            # solo bajar, o una imagen, un .pkg o un archivo suelto: se deja tal cual
            outs = []
            if len(names) > 1:          # varias partes: juntas en su carpeta
                dest_root = _unique_path(os.path.join(dest_root, E.safe_name(E.display_name(names[0])) or "descarga"))
                os.makedirs(dest_root, exist_ok=True)
            for n in names:
                dst = _unique_path(os.path.join(dest_root, n))
                if local[n] in created or mine:
                    shutil.move(local[n], dst)
                else:
                    shutil.copy2(local[n], dst)
                outs.append(dst)
            pc_drop_folder(cfg, folder)
            return outs[0] if len(outs) == 1 else dest_root
        # descomprimir con 7-Zip (o tarfile para los .tar)
        name = E.safe_name(E.display_name(srcs[0].name)) or "descomprimido"
        work = os.path.join(dest_root, "." + name + ".descomprimiendo")
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work, exist_ok=True)
        setj(job, status="convirtiendo", pc_step="descomprimir", conv_pct=0, conv_text="",
             phase="Descomprimiendo en el PC", sent_label="Bajado al PC")
        if E.is_tar(first):
            import tarfile
            with tarfile.open(first) as t:
                try:
                    t.extractall(work, filter="data")
                except TypeError:
                    t.extractall(work)
        else:
            exe = E.find_7z(cfg.get("sevenzip_path"))
            if not exe:
                raise E.PipeError("Para descomprimir en el PC hace falta 7-Zip (gratis, 7-zip.org). Instálalo o "
                                  "pon la ruta de 7z.exe en Ajustes.")
            cands = password_candidates(job, cfg)
            pw, entries = None, None
            try:
                entries, _ = E.list_7z(exe, first)
                if E.needs_password(entries):
                    pw = "?"
            except E.PipeError as e:
                if not E._pw_error(str(e)):
                    raise
                pw = "?"
            if pw == "?":
                entries, pw = E.open_7z(exe, first, cands)
                if pw is None:
                    raise E.PipeError("El comprimido tiene contraseña y ninguna lo abre. Escríbela en el trabajo o "
                                      "en Ajustes y pulsa Reintentar (no se vuelve a descargar).")
            total = sum(e["size"] for e in entries or [] if not e["dir"])
            free = shutil.disk_usage(dest_root).free
            if total and total + GiB > free:
                raise E.PipeError("No cabe en el PC: descomprimido ocupa %s y en %s hay %s libres. Libera espacio "
                                  "o elige otra carpeta." % (human(total), dest_root, human(free)))
            only = [x for x in (job.get("only") or []) if x]
            extra = []
            if only:
                lst = os.path.join(tempfile.gettempdir(), "ps5directo-solo-%s.txt" % job["id"])
                with open(lst, "w", encoding="utf-8") as fh:
                    fh.write("\n".join(only))
                extra = ["-i@" + lst, "-scsUTF-8"]
                sel = set(only)
                total = sum(e["size"] for e in entries or [] if not e["dir"] and
                            any(e["path"] == x or e["path"].startswith(x.rstrip("/") + "/") for x in sel))
                jlog(job, "Saco solo lo elegido: %d elemento(s)" % len(only))
            jlog(job, "Descomprimiendo %s en %s" % (human(total), dest_root))
            errf = tempfile.TemporaryFile()
            proc = F.child_started(subprocess.Popen(E._7z_cmd(exe, "x", first, "-o" + work, *extra, password=pw),
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errf,
                                    creationflags=E._NOWIN))
            while proc.poll() is None:
                if cancel.is_set():
                    proc.kill()
                    raise E.Cancelled()
                done = _dir_size(work)
                if total:
                    pct = min(99, int(done * 100 / total))
                    setj(job, conv_pct=pct, conv_text="%s de %s" % (human(done), human(total)),
                         phase="Descomprimiendo en el PC: %d%%" % pct)
                time.sleep(0.5)
            if proc.returncode != 0:
                errf.seek(0)
                err = errf.read().decode("utf-8", "replace").strip()
                key, msg = E.explain_7z(err)
                jlog(job, "7-Zip dice: %s" % err[-400:])
                if not pc_extract_fallback(job, key, first, work, pw, cfg, cancel):
                    raise E.PipeError(msg)
        # si dentro hay una sola carpeta, esa es la que se queda (sin carpetas dobles)
        inside = [x for x in os.listdir(work) if not x.startswith(".")]
        if len(inside) == 1 and os.path.isdir(os.path.join(work, inside[0])):
            out = _unique_path(os.path.join(dest_root, inside[0]))
            shutil.move(os.path.join(work, inside[0]), out)
            shutil.rmtree(work, ignore_errors=True)
        else:
            out = _unique_path(os.path.join(dest_root, name))
            os.replace(work, out)
        setj(job, conv_pct=100)
        # las partes bajadas ya no hacen falta
        for c in created:
            try:
                os.remove(c)
            except OSError:
                pass
        pc_drop_folder(cfg, folder)
        jlog(job, "Borradas del PC las partes descargadas")
        return out
    except BaseException:
        w = locals().get("work")
        if w and os.path.isdir(w):
            shutil.rmtree(w, ignore_errors=True)     # lo descomprimido a medias no sirve
        raise
    finally:
        stop_speed.set()


# ---------------------------------------------------------------------------
# Revisar enlaces (como el capturador de JDownloader): saca los enlaces de cualquier texto,
# los comprueba y los agrupa en paquetes (todas las partes de lo mismo juntas).
# ---------------------------------------------------------------------------

GRAB = {"busy": False, "done": 0, "total": 0, "packages": [], "error": "", "id": 0}
GRAB_URL_RX = re.compile(r"(?i)\b(?:https?|ftp)://[^\s<>\"'\]\[(){}|]+|magnet:\?[^\s<>\"']+")


PW_NEAR_RX = re.compile(r"(?i)(?:contrase(?:ñ|n)a|password|passwort|senha|pass|clave|pwd|pw)\s*[:=]\s*[\"'«]?([^\s\"'«»<>]{1,80})")


def password_in_text(text):
    """La contraseña si el texto la dice («Contraseña: abc», «Password = xyz»...), o ''."""
    m = PW_NEAR_RX.search(text or "")
    return m.group(1).strip(".,;)") if m else ""


def add_lines(text):
    """Lineas para la cola: un enlace o una ruta del PC por linea tal cual; de una linea con texto y enlaces
    dentro (un mensaje copiado), solo los enlaces."""
    out = []
    for ln in str(text or "").splitlines():
        t = ln.strip()
        if not t:
            continue
        if re.match(r"(?i)^((https?|ftp)://|magnet:\?)\S+$", t):
            out.append(t)          # ya es un enlace solo (aunque lleve parentesis u otros signos)
            continue
        urls = grab_links(t)
        if not urls or (len(urls) == 1 and urls[0] == t):
            out.append(t)
            continue
        for u in urls:
            if u not in out:
                out.append(u)
    return out


def grab_links(text):
    out = []
    for m in GRAB_URL_RX.finditer(text or ""):
        u = m.group(0).rstrip(".,;:!?»”’")
        if u not in out:
            out.append(u)
    return out


def missing_parts(names):
    """Numeros de parte que faltan en un conjunto (part1, part2... / .001, .002... / .rar, .r00...)."""
    nums, base = [], 1
    for n in names:
        m = re.search(r"\.part(\d+)\.rar$", n, re.I) or re.search(r"\.(\d{3})$", n)
        if m:
            nums.append(int(m.group(1)))
            continue
        m = re.search(r"\.r(\d{2,3})$", n, re.I)
        if m:
            nums.append(int(m.group(1)) + 2)        # .rar = 1, .r00 = 2...
            base = 1
        elif re.search(r"\.rar$", n, re.I):
            nums.append(1)
    if len(nums) < 1:
        return []
    return sorted(set(range(base, max(nums) + 1)) - set(nums))


def grab_scan(text):
    from concurrent.futures import ThreadPoolExecutor
    links = grab_links(text)
    with LOCK:
        GRAB.update(busy=True, done=0, total=len(links), packages=[], error="", id=GRAB["id"] + 1)
        gid = GRAB["id"]
    if not links:
        with LOCK:
            GRAB.update(busy=False, error="No encuentro enlaces en ese texto (tienen que empezar por http://, "
                                          "https://, ftp:// o magnet:).")
        return

    def one(u):
        if u.lower().startswith("magnet:") or u.lower().split("?")[0].endswith(".torrent"):
            r = {"url": u, "name": torrent_name(u), "size": -1, "ok": True, "err": "", "torrent": True}
        else:
            try:
                src = E.make_source(u).probe()
                r = {"url": u, "name": src.name or u.rsplit("/", 1)[-1], "size": src.size, "ok": True, "err": ""}
            except Exception as e:
                name = urllib.parse.unquote(u.split("?")[0].rstrip("/").rsplit("/", 1)[-1]) or u
                r = {"url": u, "name": name, "size": -1, "ok": False, "err": conn_error_text(e)}
        with LOCK:
            if GRAB["id"] == gid:
                GRAB["done"] += 1
        return r

    with ThreadPoolExecutor(max_workers=6) as ex:
        res = list(ex.map(one, links))
    groups, order = {}, []
    for r in res:
        k = r["url"] if r.get("torrent") else E.set_key(r["name"])
        if F.is_checksum_name(r["name"]):
            k = E.set_key(os.path.splitext(r["name"])[0])
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(r)
    pk = []
    for k in order:
        parts = sorted(groups[k], key=lambda r: E.volume_order(r["name"]))
        real = [r for r in parts if not F.is_checksum_name(r["name"])]
        if not real:          # un .sfv suelto
            continue
        sizes = [r["size"] for r in real]
        pk.append({"key": k, "name": E.display_name(real[0]["name"]), "parts": parts,
                   "size": sum(x for x in sizes if x > 0), "unknown": any(x < 0 for x in sizes),
                   "offline": sum(1 for r in parts if not r["ok"]),
                   "missing": missing_parts([r["name"] for r in real]),
                   "torrent": bool(real[0].get("torrent"))})
    with LOCK:
        if GRAB["id"] == gid:
            GRAB.update(busy=False, packages=pk)


PC_TEMP_NAME = "PS5 Directo (temporal)"


def pc_temp_root(cfg):
    """Carpeta de trabajo en el PC. Si eliges una en Ajustes puede ser una tuya con más cosas dentro (D:\\Juegos…), así que
    se trabaja siempre en una subcarpeta propia: lo que hay ahí se puede borrar sin tocar nada tuyo."""
    d = (cfg.get("pc_temp_dir") or "").strip().strip('"')
    if d and os.path.basename(os.path.normpath(d)).lower() == PC_TEMP_NAME.lower():
        return d
    return os.path.join(d or downloads_dir(), PC_TEMP_NAME)


def pc_job_folder(job, cfg, srcs):
    """Donde se bajan las partes de un trabajo. Hasta la 3.0.2 era directamente la carpeta de Ajustes: si se quedó algo a
    medias allí, se sigue desde ahí."""
    name = E.safe_name(E.set_key(srcs[0].name))
    d = (cfg.get("pc_temp_dir") or "").strip().strip('"')
    if d and (job.get("sent") or 0) > 0:
        old = os.path.join(d, name)
        if any(os.path.isfile(os.path.join(old, s.name + ".part")) for s in srcs if s.kind != "file"):
            return old
    return os.path.join(pc_temp_root(cfg), name)


def pc_drop_folder(cfg, folder):
    """Quita la carpeta de un trabajo: entera si es de las nuestras; si no, solo si se ha quedado vacía."""
    import shutil
    root = os.path.normcase(os.path.abspath(pc_temp_root(cfg)))
    if os.path.normcase(os.path.abspath(folder)).startswith(root + os.sep):
        shutil.rmtree(folder, ignore_errors=True)
    else:
        try:
            os.rmdir(folder)
        except OSError:
            pass


def _pcx_state(job):
    try:
        with open(os.path.join(PCX_DIR, job["id"] + ".json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _pcx_save(job, st):
    try:
        os.makedirs(PCX_DIR, exist_ok=True)
        tmp = os.path.join(PCX_DIR, job["id"] + ".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f)
        os.replace(tmp, os.path.join(PCX_DIR, job["id"] + ".json"))
    except Exception:
        pass


def _pcx_forget(job):
    try:
        os.remove(os.path.join(PCX_DIR, job["id"] + ".json"))
    except Exception:
        pass


def pc_extract_fallback(job, key, archive, work, pw, cfg, cancel):
    """Si 7-Zip falla por algo suyo (metodo que no conoce, no lo reconoce), prueba otra forma: el .zip con Python y,
    si no, PS5 Dump Forge (sabe leer .zip, .7z y .rar de un titulo). True si lo ha conseguido."""
    import shutil
    if key not in ("method", "notarchive", "other"):
        return False            # contraseña, archivo dañado, falta una parte, sin espacio...: otro programa no lo arregla
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work, exist_ok=True)
    if archive.lower().endswith(".zip"):
        import zipfile
        try:
            jlog(job, "Pruebo a descomprimirlo sin 7-Zip (el .zip con Python)")
            with zipfile.ZipFile(archive) as z:
                for m in z.infolist():
                    if cancel.is_set():
                        raise E.Cancelled()
                    parts = [x for x in m.filename.replace("\\", "/").split("/") if x not in ("", ".")]
                    if ".." in parts:
                        raise E.PipeError("Ruta peligrosa dentro del comprimido")
                    z.extract(m, work, pwd=pw.encode() if pw else None)
            jlog(job, "Descomprimido sin 7-Zip")
            return True
        except E.Cancelled:
            raise
        except Exception as e:
            jlog(job, "Tampoco así: %s" % e)
            shutil.rmtree(work, ignore_errors=True)
            os.makedirs(work, exist_ok=True)
    exe = F.find_forge(cfg.get("forge_path"), DATA_DIR, skip=tuple(SETTINGS.get("forge_bad") or ()))
    if exe:
        try:
            jlog(job, "Pruebo a sacarlo con PS5 Dump Forge en vez de 7-Zip")
            out = os.path.join(work, "contenido")
            F.forge_convert(exe, archive, out, "plain", pw or "", cancel, lambda *a: None, lambda m: jlog(job, "Forge: " + m))
            jlog(job, "Sacado con PS5 Dump Forge")
            return True
        except E.Cancelled:
            raise
        except Exception as e:
            jlog(job, "PS5 Dump Forge tampoco pudo: %s" % e)
            shutil.rmtree(work, ignore_errors=True)
            os.makedirs(work, exist_ok=True)
    return False


def fetch_to_pc(job, srcs, cfg, cancel, meter, folder):
    """Baja al PC las partes que son enlaces (las de tu PC se usan tal cual).
    Devuelve {nombre: ruta local} y la lista de archivos que hemos creado nosotros."""
    import shutil
    local, created = {}, []
    urls = [s for s in srcs if s.kind != "file"]
    for s in srcs:
        if s.kind == "file":
            local[s.name] = s.path
    if not urls:
        return local, created
    if any(s.size < 0 for s in urls):
        raise E.PipeError("Para bajar al PC hace falta saber el tamano de cada parte")
    os.makedirs(folder, exist_ok=True)

    def have(s):
        final = os.path.join(folder, s.name)
        if os.path.isfile(final) and os.path.getsize(final) == s.size:
            return s.size
        part = final + ".part"
        return min(os.path.getsize(part), s.size) if os.path.isfile(part) else 0

    total = sum(s.size for s in urls)
    missing = sum(s.size - have(s) for s in urls)
    free = shutil.disk_usage(folder).free
    if missing + 2 * GiB > free:
        raise E.PipeError("No cabe en el PC: hay que bajar %s a %s y solo hay %s libres. Libera espacio, "
                          "cambia la carpeta temporal en Ajustes o descomprime en la PS5."
                          % (human(missing), folder, human(free)))
    jlog(job, "Bajando %d partes al PC (%s) en %s" % (len(urls), human(total), folder))
    # varias partes a la vez (como los gestores de descargas): con las mismas conexiones en total, repartidas
    at_once = max(1, min(4, int(cfg.get("parallel_files") or 1), len(urls)))
    hosts = {urllib.parse.urlparse(getattr(x, "url", "") or "").netloc.lower() for x in urls}
    if any(any(h in host for h in E.LIMITED_HOSTS) and not any(d in host for d in E.DEBRID_HOSTS) for host in hosts):
        at_once = 1      # cuentas gratis de alojamientos: suelen dejar solo una descarga a la vez
    pcfg = dict(cfg)
    pcfg["_log"] = lambda m: jlog(job, m)
    if at_once > 1:
        pcfg["streams"] = max(2, int(cfg.get("streams", 8)) // at_once)
        jlog(job, "Bajo %d partes a la vez (%d conexiones cada una)" % (at_once, pcfg["streams"]))
    prog = {}
    plock = threading.Lock()

    def bump(name, n):
        with plock:
            prog[name] = n
            tot = sum(prog.values())
        setj(job, sent=tot)

    def one(k, s):
        final = os.path.join(folder, s.name)
        if os.path.isfile(final) and os.path.getsize(final) == s.size:
            bump(s.name, s.size)
            return
        part = final + ".part"
        off = os.path.getsize(part) if os.path.isfile(part) else 0
        if off > s.size:
            off = 0
        stamp = s.stamp() if hasattr(s, "stamp") else None
        if off and stamp:
            try:
                with open(part + ".huella", encoding="utf-8") as fh:
                    old = json.load(fh)
            except Exception:
                old = None
            if E.stamp_changed(old, stamp):
                jlog(job, "%s: el archivo del servidor ha cambiado desde la última vez (otra versión o se ha "
                          "vuelto a subir). Lo bajado no vale: empiezo desde cero." % s.name)
                off = 0
        if stamp:
            try:
                with open(part + ".huella", "w", encoding="utf-8") as fh:
                    json.dump(stamp, fh)
            except OSError:
                pass
        seg = getattr(s, "kind", "") == "url" and getattr(s, "ranges", False) and s.size > 0
        if not off and seg and os.path.isfile(part + ".trozos"):
            off = 1      # hay trozos de antes (el tamaño del .part no dice cuánto hay)
        if off and not (seg and os.path.isfile(part + ".trozos")):
            jlog(job, "%s: continuando desde %s" % (s.name, human(off)))
        elif off:
            jlog(job, "%s: continuando con los trozos que ya había" % s.name)
        if at_once == 1:
            setj(job, phase="Bajando al PC: parte %d de %d (%s)" % (k, len(urls), s.name))
        if seg:
            # como un gestor de descargas: cada conexión escribe su trozo en su sitio, sin esperar a las demás
            if not off:
                for x in (part, part + ".trozos"):
                    try:
                        os.remove(x)
                    except OSError:
                        pass
            had = os.path.isfile(part + ".trozos")
            prefix = 0 if had else (os.path.getsize(part) if off and os.path.isfile(part) else 0)
            E.segmented_to_file(s.url, part, s.size, pcfg, cancel, meter, progress=lambda n: bump(s.name, n),
                                log=lambda m: jlog(job, m), prefix=min(prefix, s.size))
            got = s.size
            hasher = part_hasher(job, s)
            if hasher is not None:
                hasher.valid = False          # bajado a trozos desordenados: se comprueba leyendo el archivo
            verify_part(job, s, hasher, on_bad=lambda: os.remove(part), local=part)
            os.replace(part, final)
            for x in (part + ".huella", part + ".trozos"):
                try:
                    os.remove(x)
                except OSError:
                    pass
            jlog(job, "En el PC: %s" % s.name)
            return
        got = off
        bump(s.name, got)
        hasher = part_hasher(job, s)
        if hasher is not None and off:
            hasher.valid = False          # continuacion de otra vez: no se puede sumar desde el principio
        with open(part, "r+b" if off else "wb") as f:
            f.seek(off)
            f.truncate()
            it = s.stream(off, pcfg, cancel, meter)
            for data in (hasher.wrap(it, off) if hasher else it):
                f.write(data)
                got += len(data)
                bump(s.name, got)
        if got != s.size:
            raise E.PipeError("La descarga de %s se quedo corta (%s de %s). Pulsa Reintentar."
                              % (s.name, human(got), human(s.size)))
        verify_part(job, s, hasher, on_bad=lambda: os.remove(part), local=part)
        os.replace(part, final)
        try:
            os.remove(part + ".huella")
        except OSError:
            pass
        jlog(job, "En el PC: %s" % s.name)

    for s in urls:
        final = os.path.join(folder, s.name)
        created.append(final)
        local[s.name] = final
    if at_once == 1:
        for k, s in enumerate(urls, 1):
            one(k, s)
    else:
        import concurrent.futures as cf
        nxt = {"i": 0}
        done_n = {"n": 0}
        stop = threading.Event()

        def run():
            while not stop.is_set() and not cancel.is_set():
                with plock:
                    if nxt["i"] >= len(urls):
                        return
                    k = nxt["i"]
                    nxt["i"] += 1
                one(k + 1, urls[k])
                with plock:
                    done_n["n"] += 1
                setj(job, phase="Bajando al PC: %d de %d partes listas (%d a la vez)" % (done_n["n"], len(urls), at_once))
        setj(job, phase="Bajando al PC: %d partes, %d a la vez" % (len(urls), at_once))
        with cf.ThreadPoolExecutor(max_workers=at_once) as ex:
            futs = [ex.submit(run) for _ in range(at_once)]
            err = None
            for fu in cf.as_completed(futs):
                try:
                    fu.result()
                except BaseException as e:
                    stop.set()
                    err = err or e
            if err:
                raise err
        if cancel.is_set():
            raise E.Cancelled()
    return local, created


def pc_extract_job(job, srcs, cancel):
    cfg = cfg_snapshot()
    cfg["_limit_bps"] = live_limit_bps
    log = lambda m: jlog(job, m)  # noqa: E731
    names = [s.name for s in srcs]
    tar = any(E.is_tar(n) for n in names)
    exe = None if tar else E.find_7z(cfg.get("sevenzip_path"))
    no7z = E.PipeError("Para descomprimir en el PC hace falta 7-Zip (gratis, 7-zip.org). Instalalo, "
                       "o pon la ruta de 7z.exe en Ajustes, o elige 'Descomprimir en la PS5'.")
    if not tar and not exe and not job_fmt(job):
        with LOCK:
            job["_force_plain"] = True    # si Forge tampoco puede, mas abajo sale el aviso de 7-Zip
        jlog(job, "No encuentro 7-Zip: lo intento sacar a una carpeta con PS5 Dump Forge")
    folder = pc_job_folder(job, cfg, srcs)
    dl, up = Meter(), Meter()
    phase = {"dl": True}
    stop_speed = threading.Event()

    def speed_loop():
        while not stop_speed.wait(1):
            if phase["dl"]:
                setj(job, speed=dl.rate(), dl_speed=0.0)
            else:
                setj(job, speed=up.rate(), dl_speed=0.0)
    threading.Thread(target=speed_loop, daemon=True).start()
    bf = E.BFpilot(cfg)
    watch = None
    try:
        # 1) Las partes tienen que estar en el PC (7-Zip necesita poder saltar de una a otra)
        if any(s.kind != "file" for s in srcs):
            setj(job, status="enviando", total=sum(max(0, s.size) for s in srcs), sent=0,
                 speed_label="Descarga al PC", sent_label="Bajado al PC", pc_step="bajar")
        check_duplicates_first(job, bf, E.title_id(srcs[0].name))
        local, created = fetch_to_pc(job, srcs, cfg, cancel, dl, folder)
        first = local[E.first_volume(names)]
        if job_fmt(job) and not tar:
            phase["dl"] = False
            res = forge_job(job, srcs, cfg, cancel, first, created, folder, up)
            if res is not None:
                return res
            if not E.is_archive(first):
                return send_local_as_is(job, cfg, first, cancel, up)
            jlog(job, "Sigo con 7-Zip y lo mando como carpeta normal")
            if not exe:
                raise no7z
        if tar:
            phase["dl"] = False
            return pc_tar_job(job, srcs, cfg, cancel, local[names[0]], created, folder, up)

        # 2) Leer el indice (con contrasena si hace falta)
        setj(job, phase="Leyendo el contenido del comprimido", speed_label="", sent_label="",
             pc_step="enviar")
        cands = password_candidates(job, cfg)
        try:
            entries, props = E.list_7z(exe, first)
            list_pw = None
        except E.PipeError as e:
            if not E._pw_error(str(e)):
                raise
            entries = None
            for pw in cands:
                try:
                    entries, props = E.list_7z(exe, first, pw)
                    list_pw = pw
                    break
                except E.PipeError:
                    continue
            if entries is None:
                raise E.PipeError("Ninguna contrasena abre el comprimido. Escribela en el trabajo o en "
                                  "Ajustes y pulsa Reintentar (no se vuelve a descargar).")
        files = [e for e in entries if not e["dir"]]
        total = sum(e["size"] for e in files)
        jlog(job, "Dentro hay %d archivos que ocupan %s descomprimidos%s"
             % (len(files), human(total), " (solido)" if props.get("Solid") == "+" else ""))
        if list_pw is not None:
            pws = [list_pw]
        elif E.needs_password(entries):
            pws = cands
            if not pws:
                raise E.PipeError("El comprimido tiene contrasena. Escribela en el trabajo o en Ajustes "
                                  "y pulsa Reintentar.")
        else:
            pws = [None]

        # 3) Sitio en la PS5: ahora se sabe exacto lo que ocupara todo
        staging = "%s/extract/%s" % (work_root(job.get("dest") or cfg_snapshot()["dest"]), job["id"])
        sig = "%s|%d|%d" % (entries[0]["path"] if entries else "", len(entries), total)
        st = _pcx_state(job)
        skip = int(st.get("done") or 0) if st.get("sig") == sig else 0
        if skip:
            try:
                if not bf.alive() or not bf.exists(staging):
                    skip = 0
            except Exception:
                skip = 0
        already = sum(e["size"] for e in entries[:skip])
        disk = disk_of(staging)
        free = free_space(bf, disk)
        margin = margin_bytes(disk)
        if free is not None:
            need = total - already
            if need + margin > free:
                raise no_space(job, need, free, "No cabe en la PS5: descomprimido ocupa %s, faltan por mandar %s, "
                                  "hay %s libres y dejo %s de margen. Libera espacio y pulsa Reintentar."
                                  % (human(total), human(need), human(free), human(margin)), disk)
            jlog(job, "Espacio libre en %s: %s (hacen falta %s)" % ("la PS5" if disk == "/data" else disk,
                                                                    human(free), human(need)))
        watch = start_space_watch(job, bf, cancel, "el envio", disk)

        # 4) Descomprimir y mandar, archivo a archivo
        phase["dl"] = False
        setj(job, status="enviando", total=total, sent=already, pc_step="enviar",
             phase="Descomprimiendo en el PC y enviando a la PS5")
        ordinal = {}
        for e in entries:
            if not e["dir"]:
                ordinal[e["path"]] = len(ordinal) + 1
        if skip:
            jlog(job, "Continuo donde iba: %s ya estaban en la PS5" % human(already))
        last = {"v": already, "t": 0.0}

        def progress(v, path):
            if v > last["v"]:
                up(v - last["v"])
                last["v"] = v
            now = time.time()
            if now - last["t"] > 0.5:
                last["t"] = now
                name = path.rsplit("/", 1)[-1]
                setj(job, sent=v, phase="Descomprimiendo en el PC y enviando: archivo %d de %d · %s"
                     % (ordinal.get(path, 0), len(ordinal), name[-60:]))

        # Donde estan las aplicaciones dentro del comprimido (carpeta con sce_sys/param.json)
        capture = {}
        roots = []
        for e in entries:
            low = e["path"].lower()
            if not e["dir"] and (low == "sce_sys/param.json" or low.endswith("/sce_sys/param.json")):
                root = e["path"][:-len("sce_sys/param.json")].rstrip("/")
                if not any(root == r or root.startswith(r + "/") for r in roots if r) and "" not in roots:
                    roots.append(root)
                    capture[e["path"]] = None
        state = {"done": skip, "files": 0}

        def on_file(n):
            state["done"] = n
            if not entries[n - 1]["dir"]:
                state["files"] += 1
            _pcx_save(job, {"sig": sig, "done": n})

        for k, pw in enumerate(pws):
            start = state["done"]
            files_before = state["files"]
            if pw:
                jlog(job, "Probando contrasena %d de %d" % (k + 1, len(pws)))
            try:
                E.stream_extract_7z(exe, first, entries, pw, staging, cfg, cancel, log, progress,
                                    on_file=on_file, skip=start, capture=capture)
                if pw:
                    jlog(job, "Contrasena correcta")
                break
            except E.PipeError as e:
                if cancel.is_set():
                    raise E.Cancelled()
                bad_pw = state["files"] == files_before and len(pws) > 1 and (
                    "contrasena" in str(e) or "CRC" in str(e))
                if bad_pw and k + 1 < len(pws):
                    continue
                if bad_pw:
                    raise E.PipeError("Ninguna contrasena ha funcionado. Escribela en el trabajo o en "
                                      "Ajustes y pulsa Reintentar (no se vuelve a descargar).")
                raise
        setj(job, sent=total)
        jlog(job, "Enviado ya descomprimido: %d archivos, %s, todos comprobados con su CRC"
             % (len(files), human(total)))
        games = []
        for root in roots:
            pj = (root + "/" if root else "") + "sce_sys/param.json"
            raw = capture.get(pj) or b""
            tid = (E.title_id(raw.decode("utf-8", "replace")) or E.title_id(root)
                   or E.title_id(srcs[0].name))
            games.append({"root": root, "tid": tid})
        return {"mode": "pcx", "staging": staging, "hint": E.display_name(srcs[0].name), "games": games,
                "pc_files": created, "pc_folder": folder if created else ""}
    finally:
        stop_speed.set()
        if watch:
            watch.set()
        setj(job, speed=0.0, dl_speed=0.0, speed_label="", sent_label="")


def ftp_place(job, info, dest, cfg):
    """Coloca lo enviado en modo PC solo con FTP (sin BFpilot): renombrar es instantaneo."""
    staging = info["staging"]
    hint = info.get("hint") or job["id"]
    ftp = E.Ftp(cfg)
    f = ftp.connect()

    def is_dir(path):
        try:
            f.cwd(path)
            f.cwd("/")
            return True
        except Exception:
            return False
    try:
        if not is_dir(staging):
            _pcx_forget(job)
            raise E.PipeError("No encuentro en la PS5 lo enviado (%s). Pulsa Reintentar para mandarlo "
                              "de nuevo." % staging)
        games = info.get("games") or []
        mains = [g for g in games if not _backport_label(g.get("root") or "")]
        if mains and len(mains) < len(games):
            for g in games:
                label = _backport_label(g.get("root") or "")
                if not label:
                    continue
                _, msg = _backport_msg(job, label, g.get("tid") or "?", None)
                aside = "%s/backports/%s-%s" % (WORK_ROOT, g.get("tid") or "x", E.safe_name(label))
                try:
                    E.Ftp.mkdirs(f, WORK_ROOT + "/backports")
                    f.rename(staging + "/" + g["root"], aside)
                    jlog(job, msg + " Lo dejo en %s." % aside)
                except Exception as e:
                    jlog(job, "No pude apartar el backport (%s): %s" % (g["root"], e))
            games = mains
        moves = []
        if games:
            for g in games:
                src = staging + ("/" + g["root"] if g["root"] else "")
                name = (g["tid"] if job.get("exact_name") else g["tid"] + "-app") if g.get("tid") else E.safe_name(
                    g["root"].rsplit("/", 1)[-1] if g["root"] else hint)
                moves.append((src, dest + "/" + name))
        else:
            moves.append((staging, dest + "/" + E.safe_name(hint)))
        placed = []
        for src, target in moves:
            if is_dir(target) and job.get("merge_into"):
                raise E.PipeError("BFpilot no responde y hace falta para actualizar %s sin tocar tus ajustes ni tus partidas: "
                                  "cárgalo y pulsa Reintentar (no se vuelve a enviar)." % target)
            if is_dir(target):
                target = resolve_existing(job, target, is_dir, lambda t: ftp_rmtree(cfg, t, threading.Event()),
                                          E.title_id(target))
            E.Ftp.mkdirs(f, dest)
            f.rename(src, target)
            jlog(job, "Colocado: %s" % target)
            placed.append(target)
        job["_placed_game"] = bool(games)
        # carpeta de trabajo vacia (si venia dentro de otra carpeta, quedan restos)
        try:
            f.rmd(staging)
        except Exception:
            if is_dir(staging):
                jlog(job, "Quedan restos en %s (vacios). Puedes borrarlos con Limpieza." % staging)
        return placed
    finally:
        try:
            f.quit()
        except Exception:
            pass


def pc_tar_job(job, srcs, cfg, cancel, path, created, folder, up):
    """.tar / .tar.gz / .tar.bz2 / .tar.xz: se descomprime en el PC con Python (sin 7-Zip)."""
    staging = "%s/extract/%s" % (work_root(job.get("dest") or cfg_snapshot()["dest"]), job["id"])
    total = os.path.getsize(path)
    sig = "tar|%s|%d" % (os.path.basename(path), total)
    st = _pcx_state(job)
    skip = int(st.get("done") or 0) if st.get("sig") == sig else 0
    bf = E.BFpilot(cfg)
    if skip:
        try:
            if not bf.alive() or not bf.exists(staging):
                skip = 0
        except Exception:
            skip = 0
    disk = disk_of(staging)
    margin = margin_bytes(disk)
    free = free_space(bf, disk)
    if free is not None:
        jlog(job, "Espacio libre en %s: %s" % ("la PS5" if disk == "/data" else disk, human(free)))
        if free < margin:
            raise no_space(job, total, free,
                           "No hay sitio en la PS5: quedan %s libres y el margen es %s. Libera espacio "
                           "y pulsa Reintentar." % (human(free), human(margin)), disk)
    jlog(job, "Descomprimiendo el .tar en el PC y enviando a la PS5")
    setj(job, status="enviando", total=total, sent=0, pc_step="enviar", sent_label="Leído del comprimido",
         speed_label="Velocidad (comprimido)", phase="Descomprimiendo en el PC y enviando a la PS5")
    last = {"v": 0, "t": 0.0}

    def progress(v, tot, name):
        if v > last["v"]:
            up(v - last["v"])
            last["v"] = v
        now = time.time()
        if now - last["t"] > 0.5:
            last["t"] = now
            setj(job, sent=v, phase="Descomprimiendo en el PC y enviando: %s" % name.rsplit("/", 1)[-1][-60:])

    def on_file(n):
        _pcx_save(job, {"sig": sig, "done": n})
    watch = start_space_watch(job, bf, cancel, "el envio", disk)
    try:
        nfiles, nbytes, params = E.stream_extract_tar(path, staging, cfg, cancel, lambda m: jlog(job, m),
                                                      progress, on_file, skip)
    finally:
        watch.set()
    setj(job, sent=total)
    jlog(job, "Enviado ya descomprimido: %d archivos, %s" % (nfiles, human(nbytes)))
    games = []
    for pj, raw in params.items():
        root = pj[:-len("sce_sys/param.json")].rstrip("/")
        if any(root == g["root"] or root.startswith(g["root"] + "/") for g in games if g["root"]):
            continue
        games.append({"root": root, "tid": E.title_id(raw.decode("utf-8", "replace")) or E.title_id(root)})
    return {"mode": "pcx", "staging": staging, "hint": E.display_name(srcs[0].name), "games": games,
            "pc_files": created, "pc_folder": folder if created else ""}


def finish_pc_extract(job, info, bf, dest, cancel, cfg):
    staging = info["staging"]
    setj(job, status="colocando", phase="Colocando en su sitio")
    if not bf.alive():
        jlog(job, "BFpilot no esta cargado: lo coloco por FTP")
        placed = ftp_place(job, info, dest, cfg)
    else:
        if not bf.exists(staging):
            _pcx_forget(job)
            raise E.PipeError("No encuentro en la PS5 lo enviado (%s). Pulsa Reintentar para mandarlo "
                              "de nuevo." % staging)
        placed = place(job, bf, staging, dest, cancel, info.get("hint") or job["id"])
        for target in placed:
            fix_game_perms(job, bf, target, cancel)
        if bf.exists(staging):
            try:
                bf.delete(staging, cancel)
            except Exception as e:
                jlog(job, "No pude borrar %s: %s" % (staging, e))
    _pcx_forget(job)
    pc_files = info.get("pc_files") or []
    if pc_files and cfg.get("delete_archives", True):
        for pth in pc_files:
            try:
                os.remove(pth)
            except Exception:
                pass
        try:
            os.rmdir(info.get("pc_folder") or "")
        except Exception:
            pass
        jlog(job, "Borradas del PC las partes descargadas")
    elif pc_files:
        jlog(job, "Las partes descargadas se quedan en %s" % info.get("pc_folder"))
    return placed


# ---------------------------------------------------------------------------
# Fase 3: extraer en la PS5 y colocar el resultado
# ---------------------------------------------------------------------------

def wait_bfpilot(job, bf, cancel):
    first = True
    while True:
        v = bf.alive()
        if v:
            return v
        if first:
            jlog(job, "BFpilot no responde. Cargalo en la PS5 desde Payload Manager; sigo esperando.")
            first = False
        setj(job, phase="Esperando a BFpilot (cargalo desde Payload Manager)")
        if cancel.wait(10):
            raise E.Cancelled()


def find_payloads(bf, root, depth=4):
    """Busca aplicaciones (carpetas con sce_sys), imagenes y pkg dentro de lo extraido."""
    found = []

    def walk(path, d):
        entries = bf.listdir(path)
        names = {e["name"]: e for e in entries}
        if "sce_sys" in names and names["sce_sys"].get("dir"):
            sub = {e["name"] for e in bf.listdir(path + "/sce_sys")}
            if "param.json" in sub or "param.sfo" in sub:
                found.append(("game", path))
                return
        for e in entries:
            full = path + "/" + e["name"]
            low = e["name"].lower()
            if e.get("dir"):
                if d < depth and not low.startswith(".bfpilot-extracting"):
                    walk(full, d + 1)
            elif low.endswith(E.IMAGE_EXTS):
                found.append(("image", full))
            elif low.endswith(".pkg"):
                found.append(("pkg", full))

    walk(root, 0)
    return found


def game_bases(bf):
    """Carpetas que escanea ShadowMountPlus: interno + USB/externos montados."""
    bases = ["/data/homebrew"]
    pl = bf.places() or {}
    for m in (pl.get("mounts") or []) + (pl.get("places") or []):
        path = (m.get("path") or "").rstrip("/")
        if re.match(r"^/mnt/(usb|ext)\d+$", path):
            for b in (path + "/homebrew", path):
                if b not in bases:
                    bases.append(b)
    return bases


def fix_all_perms():
    """Repasa las aplicaciones en carpeta de /data/homebrew (y USB) y les pone permisos 777."""
    bf = E.BFpilot(cfg_snapshot())
    if not bf.alive():
        raise E.PipeError("Hace falta BFpilot cargado para revisar los permisos")
    out = []
    for base in game_bases(bf):
        try:
            ents = bf.listdir(base)
        except Exception:
            continue
        for e in ents:
            if not e.get("dir"):
                continue
            path = base + "/" + e["name"]
            try:
                changed, seen, notable = bf.fix_perms(path)
                out.append({"path": path, "changed": changed, "seen": seen + 1,
                            "eboot": ["%o" % v for v in notable.values()][:1]})
            except Exception as ex:
                out.append({"path": path, "error": str(ex)})
    return out


def find_duplicates(bf, tid, exclude=None):
    """Rutas que ya contienen ese Title ID (carpetas o imagenes)."""
    if not tid:
        return []
    out = []
    for base in game_bases(bf):
        try:
            entries = bf.listdir(base)
        except Exception:
            continue
        for e in entries:
            if tid.upper() in e["name"].upper():
                p = "%s/%s" % (base, e["name"])
                if p != exclude:
                    out.append(p)
    return out


class NeedsDecision(Exception):
    """El trabajo se para a preguntar algo (por ejemplo, que hacer con una copia que ya existe)."""


def ftp_find_duplicates(cfg, tid, exclude=None):
    """Como find_duplicates pero solo con FTP (sin BFpilot): mira /data/homebrew y los USB."""
    out = []

    def go(f):
        for base in ["/data/homebrew"] + ["/mnt/usb%d/homebrew" % i for i in range(4)] + \
                    ["/mnt/ext%d/homebrew" % i for i in range(2)]:
            try:
                ents = E.ftp_listdir(f, base)
            except ftplib.all_errors:
                continue
            for n, _ in ents:
                if tid.upper() in n.upper() and not n.endswith(".ps5part"):
                    p = "%s/%s" % (base, n)
                    if p != exclude:
                        out.append(p)
    E.Ftp(cfg).call(go)
    return out


def check_duplicates_first(job, bf, tid, exclude=None):
    """Antes de enviar: si ese juego ya esta en la consola, pregunta que hacer (una vez).
    Respuestas (job["dup_choice"]): send = enviar igualmente, replace = borrar la copia y enviar."""
    if not tid or job.get("merge_into"):
        return
    cfg = cfg_snapshot()
    try:
        dups = find_duplicates(bf, tid, exclude) if bf.alive() else ftp_find_duplicates(cfg, tid, exclude)
    except Exception:
        return
    own = set(job.get("own_paths") or [])
    # lo que este mismo trabajo ya empezo a enviar (por ejemplo, al reanudar) no es una copia repetida
    dups = [d for d in dups if not d.endswith(".ps5part") and d.rstrip("/") not in own]
    if not dups:
        return
    choice = job.get("dup_choice")
    if choice == "replace":
        for p in dups:
            if trash_move(p, why="reemplazado"):
                jlog(job, "La copia que ya había (%s) va a la papelera: si lo nuevo no funciona, la recuperas desde "
                          "Espacio › Papelera" % p)
                continue
            setj(job, phase="Borrando la copia anterior: %s" % p)
            jlog(job, "Borro la copia que ya habia: %s" % p)
            if bf.alive():
                bf.delete(p)
            else:
                ftp_rmtree(cfg, p, threading.Event())
        disk = disk_of(job.get("dest") or cfg["dest"])
        need = int(max(0, job.get("total") or 0) * 2.1) + margin_bytes(disk)
        if need and trash_load():
            trash_make_room(need, bf, disk)
        with LOCK:
            job["dup_choice"] = "send"
        return
    if choice == "send" or not cfg.get("dup_check", True):
        msg = ("Ojo: ya tienes %s en %s. Dos copias con el mismo Title ID pueden liar a "
               "ShadowMountPlus (deja solo una)." % (tid, ", ".join(dups[:4])))
        jlog(job, msg)
        with LOCK:
            job["warning"] = msg
        return
    with LOCK:
        job["ask"] = {"kind": "dup", "tid": tid, "paths": dups[:8]}
    jlog(job, "%s ya esta en la consola (%s): espero a que elijas" % (tid, ", ".join(dups[:4])))
    raise NeedsDecision()


def claim_target(job, target):
    """Apunta que este trabajo escribe en `target`, para no confundirlo con una copia repetida al reanudar."""
    with LOCK:
        own = job.setdefault("own_paths", [])
        if target not in own:
            own.append(target.rstrip("/"))
    save_jobs()


def archives_unpacked(job, archives):
    """Lo que ocupará descomprimido (bytes) si los comprimidos están en este PC y se puede leer su índice (zip con
    Python; rar y 7z con 7-Zip si está). None si no se sabe."""
    total = 0
    seen = set()
    for s in archives:
        p = getattr(s, "path", None)
        if s.kind != "file" or not p or not os.path.isfile(p):
            return None
        key = E.set_key(s.name)
        if key in seen:                       # las demás partes del mismo comprimido
            continue
        seen.add(key)
        group = [a for a in archives if E.set_key(a.name) == key]
        if any(not (getattr(a, "path", None) and os.path.isfile(a.path)) for a in group):
            return None
        zips = [a for a in group if a.name.lower().endswith(".zip")]
        first = zips[0] if zips else min(group, key=lambda a: E.volume_order(a.name))
        fp = first.path
        try:
            if fp.lower().endswith(".zip") and len(group) == 1:
                import zipfile
                with zipfile.ZipFile(fp) as z:
                    total += sum(i.file_size for i in z.infolist() if not i.is_dir())
                continue
            exe = E.find_7z(cfg_snapshot().get("sevenzip_path") or "")
            if not exe:
                return None
            pw = next((x for x in password_candidates(job, cfg_snapshot()) if x), None)
            entries, _ = E.list_7z(exe, fp, password=pw)
            total += sum(int(e.get("size") or 0) for e in entries if not e.get("dir"))
        except Exception as e:
            jlog(job, "No he podido leer lo que ocupa descomprimido (%s): uso una estimación" % str(e)[:120])
            return None
    return total or None


def no_space(job, need, free, msg, disk="/data"):
    """Error de falta de sitio, guardando cuanto habria que liberar (boton "Hacer sitio", que mira el disco interno)."""
    if disk == "/data":
        with LOCK:
            job["need_bytes"] = int(max(0, need + margin_bytes() - (free or 0)))
    else:
        msg = msg.replace("en la PS5", "en el disco externo (%s)" % disk, 1)
    return E.PipeError(msg)


def warn_duplicates(job, bf, tid, exclude=None, when=""):
    try:
        dups = find_duplicates(bf, tid, exclude)
    except Exception:
        return
    if dups:
        msg = ("Ojo: ya tienes %s en %s. Dos copias con el mismo Title ID pueden liar a "
               "ShadowMountPlus (deja solo una)." % (tid, ", ".join(dups[:4])))
        jlog(job, msg + when)
        with LOCK:
            job["warning"] = msg


def resolve_existing(job, target, exists, delete, tid=None):
    """Al colocar, si en el destino ya hay algo con ese nombre: lo decide el usuario (una vez).
    Reemplazar = se borra lo que habia; Enviar igualmente = se coloca al lado con otro nombre.
    Devuelve el nombre final, o lanza NeedsDecision para que el trabajo se pare a preguntar."""
    choice = job.get("dup_choice")
    if choice == "replace":
        if trash_move(target, why="reemplazado"):
            jlog(job, "La copia que ya había en %s va a la papelera (se recupera desde Espacio › Papelera)" % target)
            return target
        jlog(job, "Borro la copia que ya había en %s" % target)
        setj(job, phase="Borrando la copia anterior: %s" % target)
        delete(target)
        return target
    if choice == "send":
        k = 2
        while exists("%s-%d" % (target, k)):
            k += 1
        alt = "%s-%d" % (target, k)
        msg = ("Ya tenías %s: esta copia queda como %s. Dos copias con el mismo Title ID pueden liar a "
               "ShadowMountPlus (deja solo una)." % (target, alt))
        jlog(job, msg)
        with LOCK:
            job["warning"] = msg
        return alt
    with LOCK:
        job["ask"] = {"kind": "dup", "tid": tid or posixpath.basename(target), "paths": [target], "at": "place"}
    jlog(job, "Ya existe %s: espero a que elijas" % target)
    raise NeedsDecision()


def _backport_label(rel):
    """'backport (4.xx)' si alguna carpeta de la ruta se llama asi; None si no."""
    for seg in rel.strip("/").split("/"):
        if "backport" in seg.lower():
            return seg
    return None


def _backport_msg(job, label, tid, need_fw):
    mine = (SETTINGS.get("console_fw") or "").strip()
    ok = F.fw_ok(mine, need_fw) if mine and need_fw else None
    if ok:
        return ok, ("El comprimido trae también un %s de %s para firmwares más bajos. Tu PS5 (%s) puede abrir "
                    "la versión normal, así que coloco esa y no el backport." % (label, tid, mine))
    return ok, ("El comprimido trae la versión normal de %s y un %s. Coloco la normal; el backport lo dejo aparte "
                "por si tu firmware lo necesita." % (tid, label))


def split_backports(job, bf, found, staging):
    """Si lo extraido trae la aplicacion normal y ademas un 'backport' con el mismo Title ID, solo se coloca la
    normal (antes salian las dos con el mismo nombre y la segunda daba 'Ya existe'). El backport se aparta."""
    games = [p for k, p in found if k == "game"]
    mains = [p for p in games if not _backport_label(p[len(staging):])]
    bps = [p for p in games if _backport_label(p[len(staging):])]
    if not mains or not bps:
        return found
    try:
        facts = F.param_facts(bf.read_text(mains[0] + "/sce_sys/param.json"))
    except Exception:
        facts = {}
    tid = facts.get("tid") or E.title_id(mains[0]) or "?"
    for bp in bps:
        label = _backport_label(bp[len(staging):])
        ok, msg = _backport_msg(job, label, tid, facts.get("fw_param"))
        jlog(job, msg)
        if ok:
            try:
                bf.delete(bp)
            except Exception:
                pass
        else:
            aside = "%s/backports/%s-%s" % (WORK_ROOT, tid, E.safe_name(label))
            try:
                bf.mkdir(WORK_ROOT + "/backports")
                if bf.exists(aside):
                    bf.delete(aside)
                bf.rename(bp, aside)
                jlog(job, "Backport apartado en %s: si tu firmware lo necesita, copia su contenido encima de la "
                          "carpeta de la aplicación." % aside)
            except Exception as e:
                jlog(job, "No pude apartar el backport (%s): %s" % (bp, e))
    return [(k, p) for k, p in found if not (k == "game" and p in bps)]


def place(job, bf, staging, dest, cancel, hint_name):
    found = find_payloads(bf, staging)
    placed = []
    found = split_backports(job, bf, found, staging)
    if not found:
        jlog(job, "No encontre sce_sys ni imagenes: dejo todo junto en una carpeta")
        found = [("folder", staging)]
    for kind, path in found:
        if cancel.is_set():
            raise E.Cancelled()
        name = posixpath.basename(path)
        if kind == "game":
            # Siempre TITLEID-app, venga suelto o dentro de una carpeta del RAR (los de «Recomendados», TITLEID tal
            # cual: esos programas buscan su propia carpeta por ese nombre)
            tid = (E.title_id(bf.read_text(path + "/sce_sys/param.json"))
                   or E.title_id(name) or E.title_id(hint_name))
            if tid:
                name = tid if job.get("exact_name") else tid + "-app"
            elif path == staging:
                name = E.safe_name(hint_name)
        elif path == staging:
            name = E.safe_name(hint_name)
        target_dir = "/data/pkg" if kind == "pkg" else dest
        target = target_dir + "/" + name
        if kind in ("game", "image"):
            warn_duplicates(job, bf, E.title_id(name), exclude=target)
        if bf.exists(target) and kind == "game" and not bf.exists(target + "/sce_sys/param.json"):
            # resto de un envio anterior que se quedo a medias: no es una aplicacion, se sustituye
            jlog(job, "En %s había un envío anterior a medias: lo sustituyo" % target)
            bf.delete(target, cancel)
        if job.get("merge_into") and kind == "game" and bf.exists(target):
            # actualizar un emulador o programa de «Recomendados»: lo nuevo encima, sin tocar ajustes, partidas,
            # BIOS ni contenido que tengas dentro de su carpeta
            jlog(job, "Actualizo %s: copio lo nuevo encima y conservo tus archivos" % target)
            bf_merge(bf, path, target, cancel, job)
            placed.append(target)
            job["_placed_game"] = True
            continue
        if bf.exists(target):
            target = resolve_existing(job, target, bf.exists, lambda t: bf.delete(t, cancel), E.title_id(name))
        bf.mkdir(target_dir)
        bf.rename(path, target)
        jlog(job, "Colocado: %s" % target)
        placed.append(target)
        if kind in ("game", "image"):
            job["_placed_game"] = True
    return placed


def bf_merge(bf, src, dst, cancel=None, job=None):
    """Mueve el contenido de src dentro de dst, sustituyendo solo los archivos que vienen en src.
    Rápido aunque sean decenas de miles de archivos (RetroArch): se lista cada carpeta de destino una vez, las carpetas
    con muchos archivos se cambian enteras, el resto se mueve con un renombrado por archivo, y los que había se apartan a una papelera que se borra al final
    de una vez (borrar archivo a archivo en BFpilot es lentísimo: cada borrado es una tarea)."""
    trash = dst.rstrip("/") + "/.ps5directo-viejo-%d" % int(time.time())
    st = {"n": 0, "t": 0.0, "trash": False}

    def tick():
        st["n"] += 1
        if job is not None and time.time() - st["t"] > 1:
            st["t"] = time.time()
            setj(job, phase="Colocando en su sitio: %d archivos" % st["n"])

    def same_or_less(a_dir, b_dir):
        """¿Todo lo que hay en b_dir (y dentro) lo trae también a_dir? Entonces no hay nada tuyo que conservar."""
        new = {e["name"]: bool(e.get("dir")) for e in bf.listdir(a_dir)}
        for e in bf.listdir(b_dir):
            if new.get(e["name"]) is not bool(e.get("dir")):
                return False
            if e.get("dir") and not same_or_less(a_dir + "/" + e["name"], b_dir + "/" + e["name"]):
                return False
        return True

    def swap(a_dir, b_dir, new, have):
        """Una carpeta con cientos o miles de archivos se cambia entera (dos órdenes, en vez de una por archivo): la de
        antes va a la papelera, después de pasar a la nueva lo que solo estaba en ella. Si algo se corta, al
        reintentar sigue donde iba y no se pierde nada. Devuelve False si no compensa o no es seguro."""
        extra = [n for n in have if n not in new]
        if len(new) < 100 or len(extra) * 4 > len(new) or any(new.get(n, d) is not d for n, d in have.items()):
            return False
        if any(d and n in new and not same_or_less(a_dir + "/" + n, b_dir + "/" + n) for n, d in have.items()):
            return False
        if not st["trash"]:
            bf.mkdir(trash)
            st["trash"] = True
        old = trash + "/%d-%s" % (st["n"], posixpath.basename(b_dir))
        moved, away = [], False
        try:
            for n in extra:                       # primero lo tuyo, a la carpeta nueva: así nunca acaba en la papelera
                bf.rename(b_dir + "/" + n, a_dir + "/" + n)
                moved.append(n)
            bf.rename(b_dir, old)
            away = True
            bf.rename(a_dir, b_dir)
        except Exception:
            # se deja como estaba; si ni eso se puede (consola apagada), lo tuyo está en la nueva y se junta al reintentar
            try:
                if away:
                    bf.rename(old, b_dir)
                for n in moved:
                    bf.rename(a_dir + "/" + n, b_dir + "/" + n)
            except Exception:
                pass
            raise
        st["n"] += len(new) - 1
        tick()
        return True

    def to_trash(b):
        if not st["trash"]:
            bf.mkdir(trash)
            st["trash"] = True
        bf.rename(b, trash + "/%d-%s" % (st["n"], posixpath.basename(b)))

    def walk(a_dir, b_dir):
        try:
            have = {e["name"]: bool(e.get("dir")) for e in bf.listdir(b_dir)}
        except Exception:
            have = {}
        items = bf.listdir(a_dir)
        if a_dir != src and have and swap(a_dir, b_dir, {e["name"]: bool(e.get("dir")) for e in items}, have):
            return
        for e in items:
            if cancel is not None and cancel.is_set():
                raise E.Cancelled()
            name = e["name"]
            a, b = a_dir + "/" + name, b_dir + "/" + name
            if e.get("dir"):
                if have.get(name) is True:
                    walk(a, b)
                    continue
                if name in have:
                    to_trash(b)          # había un archivo con el nombre de la carpeta nueva
                bf.rename(a, b)
            else:
                if name in have:
                    try:
                        bf.rename(a, b)  # renombrar sustituye el archivo de una vez
                    except Exception:
                        to_trash(b)
                        bf.rename(a, b)
                else:
                    bf.rename(a, b)
            tick()

    walk(src, dst)
    # la papelera de esta vez y las de actualizaciones que se cortaron (dentro solo hay archivos ya sustituidos)
    try:
        olds = [dst.rstrip("/") + "/" + e["name"] for e in bf.listdir(dst) if e["name"].startswith(".ps5directo-viejo-")]
    except Exception:
        olds = [trash] if st["trash"] else []
    for x in [src] + olds:
        try:
            bf.delete(x, cancel)
        except Exception:
            pass


def fix_game_perms(job, bf, target, cancel=None):
    """Tras descomprimir con BFpilot: permisos 777 (si no, la PS5 no la arranca)."""
    try:
        if re.search(r"(?i)\.(pkg|exfat|ffpkg|ffpfs|ffpfsc|elf|bin)$", target) or not bf.exists(target):
            return                            # un .pkg o una imagen es un archivo: no hay carpeta que arreglar
        setj(job, phase="Arreglando permisos de %s" % posixpath.basename(target))
        changed, seen, notable = bf.fix_perms(
            target, cancel, log=lambda m: jlog(job, m),
            progress=lambda n, c: setj(job, phase="Arreglando permisos de %s: %d revisados" % (posixpath.basename(target), n)))
        old = ", ".join("%s tenia %o" % (k, v) for k, v in list(notable.items())[:2])
        if changed:
            jlog(job, "Permisos arreglados (777) en %d de %d elementos%s" % (changed, seen + 1,
                                                                          (": " + old) if old else ""))
        else:
            jlog(job, "Permisos ya correctos")
    except E.Cancelled:
        raise
    except Exception as e:
        jlog(job, "AVISO: no pude poner los permisos de %s (%s). Si no arranca, en FileZilla: "
                  "clic derecho en la carpeta > Permisos > 777 > recurrir a subdirectorios." % (target, e))


def password_candidates(job, cfg):
    cands = []
    for p in ([job.get("password")] + list(cfg.get("passwords") or [])):
        if p and p not in cands:
            cands.append(p)
    if cfg.get("guess_passwords", True):
        for p in E.password_guesses([s["name"] for s in job["sources"]]):
            if p not in cands:
                cands.append(p)
    return cands


def extract_job(job, info, cancel):
    bf = E.BFpilot(cfg_snapshot())
    watch = start_space_watch(job, bf, cancel, "la descompresion", disk_of(job.get("dest") or cfg_snapshot()["dest"]))
    try:
        return _extract_job(job, info, cancel)
    finally:
        watch.set()


def _extract_job(job, info, cancel):
    cfg = cfg_snapshot()
    bf = E.BFpilot(cfg)
    dest = job["dest"] or cfg["dest"]
    if info["mode"] == "done":
        for p in info.get("placed") or []:
            jlog(job, "Colocado: %s" % p)
        job["_placed_game"] = bool(info.get("game"))
        return info.get("placed") or []
    if info["mode"] == "pcx":
        return finish_pc_extract(job, info, bf, dest, cancel, cfg)
    staging = "%s/extract/%s" % (work_root(job.get("dest") or cfg_snapshot()["dest"]), job["id"])

    if info["mode"] == "file" and not bf.alive():
        # sin BFpilot: renombrar por FTP es instantaneo (mismo disco)
        name = info["name"]
        low = name.lower()
        target_dir = pkg_dir(dest) if low.endswith(".pkg") else dest
        target = target_dir + "/" + name
        box = {"target": target}

        def go(f):
            try:
                E.ftp_listdir(f, target_dir)
            except ftplib.error_perm:
                E.Ftp.mkdirs(f, target_dir)
            if E.Ftp.size(f, target) is not None:
                base, ext = os.path.splitext(target)

                def ftp_del(t):
                    f.delete(t)
                t2 = resolve_existing(job, base, lambda t: E.Ftp.size(f, t + ext) is not None,
                                      lambda t: ftp_del(t + ext), E.title_id(name))
                box["target"] = t2 + ext
            f.rename(info["path"], box["target"])
            try:
                f.rmd(info["path"].rsplit("/", 1)[0])
            except ftplib.all_errors:
                pass
        E.Ftp(cfg).call(go)
        target = box["target"]
        jlog(job, "Colocado: %s" % target)
        if low.endswith(E.IMAGE_EXTS):
            job["_placed_game"] = True
        return [target]

    wait_bfpilot(job, bf, cancel)
    if info["mode"] == "file":
        name = info["name"]
        low = name.lower()
        target_dir = pkg_dir(dest) if low.endswith(".pkg") else dest
        target = target_dir + "/" + name
        if bf.exists(target):
            base, ext = os.path.splitext(target)
            target = resolve_existing(job, base, lambda t: bf.exists(t + ext), lambda t: bf.delete(t + ext, cancel),
                                      E.title_id(name)) + ext
        bf.mkdir(target_dir)
        bf.rename(info["path"], target)
        jlog(job, "Colocado: %s" % target)
        try:
            bf.delete(info["path"].rsplit("/", 1)[0], cancel)
        except Exception:
            pass
        if low.endswith(".pkg"):
            if target_dir != "/data/pkg":
                jlog(job, "Es un .pkg y está en la raíz del USB: si es de PS4, PS4Mount lo abre sin instalar "
                          "(Descubrir › Mejorar tus títulos); también puedes instalarlo desde Archivos de la consola.")
            else:
                jlog(job, "Es un .pkg y ya está en /data/pkg. Para instalarlo: en Archivos de la consola, botón derecho › "
                          "«Instalar .pkg» (con zftpd, o con la web de ShadowMountPlus 1.7 si la tienes).")
            notify("ok", "Paquete listo para instalar: %s" % name[:80],
                   "Está en %s. Pulsa aquí para verlo en Archivos de la consola e instalarlo." % target_dir,
                   {"tab": "Files", "path": target_dir}, key="pkg:" + name[:80])
        return [target]

    src = info["dir"] + "/" + info["first"]
    cands = password_candidates(job, cfg) + [""]
    xroot = posixpath.dirname(staging)
    if xroot != WORK_ROOT + "/extract":
        bf.mkdir(posixpath.dirname(xroot))
        jlog(job, "Se descomprime directamente en el disco de destino (%s)" % xroot.rsplit("/ps5directo", 1)[0])
    bf.mkdir(xroot)
    if bf.exists(staging):
        # BFpilot solo crea esta carpeta cuando la extraccion termina bien
        jlog(job, "Ya estaba descomprimido de antes; paso a colocarlo")
        cands = []
    else:
        for e in bf.listdir(xroot):
            if e["name"].startswith(job["id"] + ".bfpilot-extracting"):
                jlog(job, "Borrando restos de un intento anterior: %s" % e["name"])
                bf.delete(xroot + "/" + e["name"], cancel)

    live = {"sig": None, "t": time.time(), "warned": False}
    guard = {"t": 0.0}

    def check_runaway(st):
        """Mide cuanto lleva escrito BFpilot y cuanto queda libre, para avisar a tiempo."""
        total = int(st.get("totalBytes") or 0)
        if total <= 0 or time.time() - guard["t"] < 10:
            return
        guard["t"] = time.time()
        try:
            # Solo la carpeta temporal de ESTA descompresion (BFpilot la dice en "stage").
            # Antes se sumaban restos de intentos anteriores y saltaba en falso.
            stage = st.get("stage") or ""
            # Desde la 0.5 BFpilot la pone en otro sitio (.../staging/extract-…), también solo para esta.
            if not ("/ps5directo/extract/" in stage and ".bfpilot-extracting" in stage or
                    re.search(r"/(BFpilot/|\.bfpilot-)staging/extract-", stage)):
                return
            size = bf.du(stage) or 0
            free = free_space(bf, disk_of(staging))
            guard["size"], guard["free"] = size, free
            # Prevision: el progreso de BFpilot cuenta lo LEIDO del RAR, no lo escrito. Un volcado en
            # carpeta va sin comprimir y puede ocupar varias veces el RAR (visto: 35 GB -> 145 GB).
            # Regla prudente: hasta ~5 veces lo que ocupa el RAR.
            guard["fits"] = None
            if free is not None:
                worst = total * 5
                guard["final"] = max(worst, size)
                # lo que aun puede crecer (al menos 10 GB de colchon aunque ya pase del estimado)
                guard["fits"] = (free - margin_bytes(disk_of(staging))) > max(worst - size, 10 * GiB)
        except Exception:
            pass

    def on_status(st):
        pct = int(st.get("percent") or 0)
        txt = []
        if st.get("totalBytes"):
            # OJO: BFpilot cuenta lo LEIDO del RAR, no el tamano final (que puede ser mucho mayor)
            txt.append("leído del comprimido %s de %s" % (human(st.get("bytesWritten") or 0), human(st["totalBytes"])))
        if st.get("averageMBps"):
            txt.append("%.0f MB/s" % float(st["averageMBps"]))
        # Senal de vida: el porcentaje a veces solo sube al acabar cada archivo grande,
        # pero lo leido/escrito y la CPU de BFpilot cambian aunque el % no se mueva.
        sig = (st.get("bytesWritten"), st.get("inputBytes"), st.get("outputBytes"),
               st.get("cpuTotalMs"), st.get("filesDone"), st.get("current"))
        now = time.time()
        if sig != live["sig"]:
            live.update(sig=sig, t=now)
            if live["warned"]:
                jlog(job, "La descompresion vuelve a avanzar")
                live["warned"] = False
        if guard.get("size") is not None:
            t = "descomprimido %s" % human(guard["size"])
            if guard.get("free") is not None:
                t += " · libre %s" % human(guard["free"])
            if guard.get("fits") is False:
                t += " · justo de espacio (en el peor caso podria llegar a ~%s)" % human(guard.get("final", 0))
            elif guard.get("fits"):
                t += " · hay sitio de sobra"
            txt.append(t)
        idle = now - live["t"]
        if st.get("cpuUtilPercent") is not None and idle < 30:
            txt.append("CPU %d%%" % float(st["cpuUtilPercent"]))
        if idle >= 300:
            txt.append("sin cambios desde hace %d min" % (idle // 60))
            if not live["warned"]:
                jlog(job, "Aviso: la descompresion no da senales de vida desde hace 5 min. "
                          "Mira en BFpilot (puerto 5905) si sigue 'running' antes de cancelar.")
                live["warned"] = True
        elif st.get("current"):
            txt.append(str(st["current"])[-60:])
        setj(job, extract_pct=pct, extract_text=" · ".join(txt))
        check_runaway(st)
        if guard.get("fits") is False and not guard.get("fit_logged"):
            guard["fit_logged"] = True
            jlog(job, "Aviso: lo descomprimido puede ocupar hasta ~5 veces el RAR (~%s) y quedan %s "
                      "libres. Puede bastar, pero si el espacio baja del margen lo paro. Si puedes, "
                      "libera espacio." % (human(guard.get("final", 0)), human(guard.get("free") or 0)))

    last_err = None
    final_st = None
    for i, pw in enumerate(cands):
        label = ("contraseña %d de %d" % (i + 1, len(cands) - 1)) if pw else "sin contraseña"
        setj(job, status="extrayendo", phase="Descomprimiendo en la PS5 (%s)" % label,
             extract_pct=0, extract_text="")
        jlog(job, "Descomprimiendo %s (%s)" % (info["first"], label))
        try:
            final_st = bf.extract(src, staging, pw, cancel, on_status,
                                  threads=cfg_snapshot().get("extract_threads", 0))
            if pw:
                jlog(job, "Contrasena correcta")
            last_err = None
            break
        except E.PipeError as e:
            last_err = e
            jlog(job, "Fallo: %s" % e)
            if bf.exists(staging):
                bf.delete(staging, cancel)
            if not E.is_password_error(str(e)):
                break
    if last_err is not None:
        msg = str(last_err).lower()
        if "aes" in msg:
            raise E.PipeError("Este ZIP usa cifrado AES y tu BFpilot no sabe abrirlo: actualizalo a la 0.4.9 o posterior, "
                              "que ya lo abre. Los archivos ya estan en la PS5, en %s. Puedes bajarlos al PC, "
                              "extraerlos con 7-Zip y subir la carpeta." % info["dir"])
        if "unsupported archive type" in msg and re.search(r"\.z\d{2}$|\.zip$", info["first"], re.I):
            raise E.PipeError("BFpilot no abre ZIP partidos (.z01, .z02...). Uno los RAR/7z partidos, "
                              "pero este formato no. Los archivos estan en %s." % info["dir"])
        if E.is_password_error(str(last_err)):
            raise E.PipeError("Ninguna contrasena ha funcionado. Escribela en el trabajo o en Ajustes "
                              "y pulsa Reintentar (no hace falta volver a descargar).")
        raise last_err

    got = bf.du(staging)
    if got is not None:
        jlog(job, "Lo descomprimido ocupa %s" % human(got))

    setj(job, status="colocando", phase="Colocando en su sitio", extract_pct=100)
    hint = info["first"][:len(E.set_key(info["first"]))]  # mismo nombre, sin cambiar mayusculas
    placed = place(job, bf, staging, dest, cancel, hint)
    for target in placed:
        fix_game_perms(job, bf, target, cancel)
    for leftover in (staging,):
        if bf.exists(leftover):
            try:
                bf.delete(leftover, cancel)
            except Exception as e:
                jlog(job, "No pude borrar %s: %s" % (leftover, e))
    if cfg.get("delete_archives", True):
        jlog(job, "Borrando los comprimidos de la PS5")
        try:
            bf.delete(info["dir"], cancel)
        except Exception as e:
            jlog(job, "No pude borrar %s: %s" % (info["dir"], e))
    else:
        jlog(job, "Los comprimidos se quedan en %s" % info["dir"])
    return placed


# ---------------------------------------------------------------------------
# Hilos de trabajo: uno envia, otro descomprime (pueden ir a la vez)
# ---------------------------------------------------------------------------

ALEMBIC_TO = {"exfat": {"to": "exfat"}, "ffpkg": {"to": "ffpkg"}, "ffpfsc": {"to": "ffpfsc"},
              "lz4": {"to": "folder", "lz4": True}, "zstd": {"to": "folder", "zstd": True},
              "lz4ffpkg": {"to": "ffpkg", "lz4": True}, "zstdffpkg": {"to": "ffpkg", "zstd": True}}
ALEMBIC_PORT = 5940


def _alembic(method, path, body=None, timeout=15):
    host = E.clean_host(cfg_snapshot().get("ps5_ip") or "")[0]
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request("http://%s:%d%s" % (host, ALEMBIC_PORT, path), data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8", "replace")).get("error") or ""
        except Exception:
            msg = ""
        raise E.PipeError("Alembic: %s" % (msg or "HTTP %d" % e.code))


def alembic_convert(job, placed, cancel):
    """Convierte en la propia PS5, con Alembic, lo que se acaba de colocar (si no está cargado, se carga). El
    original solo se borra si Alembic comprueba que el resultado es igual; si algo falla, se queda como estaba."""
    fmt = job.get("alembic")
    spec0 = ALEMBIC_TO.get(fmt)
    src = next((p for p in placed if p.startswith("/")), "")
    if not spec0 or not src:
        return None
    label = FMT_LABEL.get(fmt, fmt)
    setj(job, status="convirtiendo", phase="Convirtiendo en la PS5 con Alembic a %s…" % label)
    try:
        try:
            _alembic("GET", "/api/info", timeout=4)
        except Exception:
            jlog(job, "Cargo Alembic en la consola")
            extra_payload("alembic", "send")
            for _ in range(30):
                if cancel.wait(2):
                    raise E.Cancelled()
                try:
                    _alembic("GET", "/api/info", timeout=4)
                    break
                except Exception:
                    pass
            else:
                raise E.PipeError("Alembic no ha arrancado en la consola")
        name = posixpath.basename(src.rstrip("/"))
        spec = dict(spec0, kind="convert", input=src, output_dir=posixpath.dirname(src.rstrip("/")),
                    delete_source=True)
        if spec0["to"] == "folder":
            spec["output_name"] = name + "-" + ("zstd" if spec0.get("zstd") else "lz4")
        need = "ampr_runtime_ng" if spec0.get("zstd") else "ampr_runtime" if spec0.get("lz4") else ""
        try:
            jb = _alembic("POST", "/api/jobs", spec)
        except E.PipeError as e:
            if not need or "Components" not in str(e):
                raise
            jlog(job, "Alembic necesita su emulador AMPR: se lo instalo")
            _alembic("POST", "/api/deps/%s/install" % need, {}, timeout=120)
            jb = _alembic("POST", "/api/jobs", spec)
        jid = jb.get("id")
        jlog(job, "Alembic convierte %s a %s (trabajo %s)" % (name, label, jid))
        silent = time.time()
        while True:
            if cancel.wait(2):
                try:
                    _alembic("POST", "/api/jobs/%s/cancel" % jid, {})
                except Exception:
                    pass
                raise E.Cancelled()
            try:
                st = _alembic("GET", "/api/jobs/%s" % jid)
                silent = time.time()
            except Exception:
                if time.time() - silent > 300:       # consola apagada o Alembic cerrado: no se deja la cola parada
                    raise E.PipeError("Alembic lleva 5 minutos sin contestar (¿se ha apagado la consola?)")
                continue
            state = st.get("state")
            tot, done = int(st.get("total") or 0), int(st.get("done") or 0)
            pct = int(done * 100 / tot) if tot else 0
            setj(job, phase="Convirtiendo en la PS5 con Alembic: %s%s" % (st.get("stage") or "", " %d%%" % pct if tot else ""),
                 extract_pct=pct)
            if state == "done":
                res = st.get("result") or ""
                jlog(job, "Alembic terminó: %s" % (res or label))
                try:
                    _alembic("POST", "/api/smp/scan", {})
                except Exception:
                    pass
                return [res] if isinstance(res, str) and res.startswith("/") else None
            if state in ("failed", "cancelled", "interrupted"):
                raise E.PipeError("Alembic no ha podido convertirlo: %s" % (st.get("error") or state))
    except E.Cancelled:
        raise
    except Exception as e:
        jlog(job, "AVISO: %s. El título se queda como se mandó, sin convertir." % e)
        notify("warn", "Sin convertir en la PS5", "%s: %s" % (job.get("title") or "", e), {"tab": "Transfers", "job": job["id"]})
        return None


SMP_SEEN = {"t": 0.0, "ok": True}


def smp_present(cfg):
    """¿Hay rastro de ShadowMountPlus en la consola? (su carpeta en /data). Si no se puede mirar, se da por bueno."""
    if time.time() - SMP_SEEN["t"] < 600:
        return SMP_SEEN["ok"]
    ok = True
    try:
        names = {n.lower() for n, v in E.Ftp(cfg).call(lambda f: E.ftp_listdir(f, "/data"))}
        # Kraken Mount (su carpeta /data/krakenmount) también registra y monta: con él no hace falta ShadowMountPlus
        ok = bool(names & {"shadowmount", "shadowmountplus", "krakenmount"})
    except Exception:
        ok = True
    SMP_SEEN.update(t=time.time(), ok=ok)
    return ok


def stopped(job):
    """Un trabajo se ha parado: por falta de espacio, por pausa o porque lo cancelaste."""
    with LOCK:
        reason = job.pop("_stop", None)
        paused = job.pop("_pause", False)
    if reason:
        setj(job, status="error", error=reason, phase="Error")
        jlog(job, "ERROR: %s" % reason)
    elif paused:
        setj(job, status="pausado", phase="En pausa (pulsa Reanudar para seguir)")
        jlog(job, "En pausa")
    else:
        setj(job, status="cancelado", phase="Cancelado")


def sched_wait():
    """Segundos que faltan para la hora programada (0 = se puede empezar)."""
    with LOCK:
        t = float(SCHED.get("start") or 0)
    if not t:
        return 0
    left = t - time.time()
    if left <= 0:
        with LOCK:
            SCHED["start"] = 0
        notify("info", "Empieza la cola programada")
        return 0
    return left


ZDL_DIR = "/data/ps5directo/descargas"


# ---------------------------------------------------------------------------
# «La PS5 lo baja sola». Dos motores en la propia consola: PS5 Download Manager (http y https; varias conexiones, se
# reanuda y descomprime también rar, 7z, con contraseña y en partes) y zftpd (magnet y ftp, y como siempre cuando es
# el que está cargado). Si no hay ninguno, se carga PS5 Download Manager.
# ---------------------------------------------------------------------------

def zdl_job(job, cancel):
    cfg = cfg_snapshot()
    urls = list(dict.fromkeys(x for x in job["lines"] if re.match(r"^((https?|ftp)://|magnet:\?)", x, re.I)))
    web = bool(urls) and all(re.match(r"^https?://", x, re.I) and not is_torrent(x) for x in urls)
    why, started = "", bool((job.get("dm") or {}).get("dl"))
    if web and not job.get("zdl_ids"):              # con zdl_ids ya lo empezó zftpd: lo termina él
        dm = F.Ps5Dm(cfg["ps5_ip"])
        use = dm.alive()
        if not use:
            names = [urllib.parse.unquote(u.split("?")[0].split("#")[0]).lower() for u in urls]
            hard = bool(job.get("password")) or any(E.is_archive(n) and not n.endswith(".zip") for n in names)
            if started or hard or not F.Zftpd(cfg["ps5_ip"]).alive():
                setj(job, phase="Cargando PS5 Download Manager en la consola")
                jlog(job, "Cargo PS5 Download Manager en la consola")
                try:
                    extra_payload("ps5dm", "send")
                    t0 = time.time()
                    while not cancel.is_set() and not use and time.time() - t0 < 15:
                        use = dm.alive()
                        if not use:
                            time.sleep(1)
                except Exception as e:
                    why = str(e)
                if not use:
                    why = why or "se cargó, pero su web no contesta en el puerto %d" % dm.PORT
                    jlog(job, "No pude usar PS5 Download Manager: %s" % why)
        if cancel.is_set():
            raise E.Cancelled()
        if use:
            return dm_job(job, cancel, cfg, dm, urls)
        if started:                                  # ya había empezado con él: se sigue cuando vuelva, no desde cero
            raise E.PipeError("PS5 Download Manager no está en marcha en la consola (%s). Cárgalo y pulsa Reintentar: "
                              "sigue por donde iba." % why)
    if not web and not F.Zftpd(cfg["ps5_ip"]).alive():
        setj(job, phase="Cargando zftpd en la consola")
        jlog(job, "Cargo zftpd en la consola (descarga los magnet y los enlaces ftp)")
        try:
            extra_payload("zftpd", "send")
        except Exception as e:
            jlog(job, "No pude cargar zftpd: %s" % e)
    zftpd_job(job, cancel, why)


def dm_forget(job):
    """Quitar de la cola un trabajo en pausa o con error: también se quita lo que dejó a medias en la consola."""
    dm = dict(job.get("dm") or {})
    ids = [x["id"] for x in (dm.get("dl") or {}).values() if x.get("id") and not x.get("done")]
    if not ids:
        return
    ip = cfg_snapshot().get("ps5_ip")

    def go():
        d = F.Ps5Dm(ip)
        for i in ids:
            try:
                d.remove(i)
            except Exception:
                pass
        _dm_rmdir(dm.get("dir"), 8)
    threading.Thread(target=go, daemon=True).start()


def _dm_rmdir(folder, tries=1):
    """Borra la carpeta de trabajo solo si está vacía (lo que haya dentro es del usuario). Con tries > 1 se insiste: al
    quitar una descarga, PS5 Download Manager tarda unos segundos en borrar lo que llevaba."""
    for i in range(tries if folder else 0):
        if i:
            time.sleep(2)
        try:
            E.Ftp(cfg_snapshot()).call(lambda f: f.rmd(folder))
            return
        except Exception:
            pass


def dm_job(job, cancel, cfg, dm, urls):
    root = work_root(job.get("dest")) + "/descargas"
    disk = disk_of(job.get("dest"))
    with LOCK:
        st0 = job.setdefault("dm", {})
        st0.setdefault("dir", "%s/%s" % (root, job["id"]))
        dls, sets_done = st0.setdefault("dl", {}), st0.setdefault("sets", {})
    folder = st0["dir"]
    try:
        E.Ftp(cfg).call(lambda f: _ftp_makedirs(f, folder))
    except Exception as e:
        raise E.PipeError("No pude crear %s en la consola por FTP: %s" % (folder, e))
    first = E.display_name(urllib.parse.unquote(urls[0].split("?")[0].rstrip("/").split("/")[-1]) or "enlace")
    setj(job, status="enviando", phase="La consola empieza a descargar", total=-1, sent=0, title=job.get("title") or first)
    if not all(x.get("done") for x in dls.values()) or len(dls) < len(urls):
        _dm_download(job, cancel, dm, urls, folder, dls, disk)
    out = _dm_unpack(job, cancel, cfg, dm, folder, root, [x["name"] for x in dls.values()], sets_done)
    _dm_rmdir(folder)
    with LOCK:
        job["dm"] = {}
    try:
        check_compat(job, [p for p in out if not p.startswith(root + "/")])
    except Exception as e:
        jlog(job, "No pude comprobar el firmware: %s" % e)
    kept = all(p.startswith(root + "/") for p in out)
    is_pkg = any(p.lower().endswith((".pkg", ".fpkg")) for p in out) and not kept
    setj(job, status="hecho", result=out, speed=0.0,
         phase=("Bajado por la consola: está en %s" % root if kept else
                "Listo: ábrelo con Kraken Mount (sin instalar)" if is_pkg and fpkg_kraken() else
                "Listo en %s: instálalo con el instalador de paquetes" % posixpath.dirname(out[0]) if is_pkg else
                "Bajado por la consola: %s" % ", ".join(out)[:300]))
    jlog(job, "Terminado (descargado por la consola)")
    record_history(job)


def _dm_download(job, cancel, dm, urls, folder, dls, disk):
    try:
        have = {int(d.get("id") or 0): d for d in dm.state().get("downloads") or []}
    except Exception as e:
        raise E.PipeError("Conexión con la PS5 perdida: PS5 Download Manager no contesta (%s)" % e)
    for u in urls:
        x = dls.get(u)
        if x and x.get("done"):
            continue
        d = have.get(x["id"]) if x else None
        if d and posixpath.basename(d.get("dir") or "") == job["id"]:            # sigue en su lista (aunque se haya reiniciado la consola)
            if d.get("state") in ("paused", "failed"):
                dm.act(x["id"], "resume" if d["state"] == "paused" else "retry")
                jlog(job, "La consola sigue con %s" % (d.get("name") or u))
            continue
        i = dm.add(u, folder)
        with LOCK:
            dls[u] = {"id": i, "name": "", "done": False}
        save_jobs()                                 # si el programa se cierra ahora, no se baja dos veces
        jlog(job, "La consola descarga %s con PS5 Download Manager" % u.split("?")[0])
    ids = {dls[u]["id"]: dls[u] for u in urls}
    silent, sized, began = time.time(), False, time.time()

    def drop():
        for i, x in ids.items():
            if not x.get("done"):
                try:
                    dm.remove(i)
                except Exception:
                    pass

    while True:
        if cancel.is_set():
            if job.get("_pause"):
                for i, x in ids.items():
                    if not x.get("done"):
                        try:
                            dm.act(i, "pause")
                        except Exception:
                            pass
            else:
                drop()
                for x in ids.values():
                    if x.get("done") and x.get("name"):
                        try:
                            E.Ftp(cfg_snapshot()).call(lambda f, n=x["name"]: f.delete(folder + "/" + n))
                        except Exception:
                            pass
                threading.Thread(target=_dm_rmdir, args=(folder, 8), daemon=True).start()
                with LOCK:
                    job["dm"] = {}
            raise E.Cancelled()
        try:
            st = {int(d.get("id") or 0): d for d in dm.state().get("downloads") or []}
            silent = time.time()
        except Exception as e:
            if time.time() - silent > 600:
                raise E.PipeError("Conexión con la PS5 perdida: PS5 Download Manager lleva 10 minutos sin contestar")
            setj(job, speed=0.0, phase="No contesta PS5 Download Manager (%s): sigo esperando…" % conn_error_text(e))
            cancel.wait(5)
            continue
        for i, x in ids.items():
            d = st.get(i)
            if x.get("done"):
                continue
            if d is None or posixpath.basename(d.get("dir") or "") != job["id"]:
                with LOCK:
                    for u in [u for u, y in dls.items() if y is x]:
                        dls.pop(u)
                raise E.PipeError("La descarga ya no está en PS5 Download Manager (¿la quitaste en su web?). Reintentar la "
                                  "empieza de nuevo.")
            x["name"] = d.get("name") or x["name"]
            x["size"], x["got"] = int(d.get("size") or 0), int(d.get("done") or 0)
            if d.get("state") == "done":
                x["done"] = True
                save_jobs()
            elif d.get("state") == "failed":
                raise E.PipeError("La consola no pudo bajar %s: %s" % (x["name"] or d.get("host") or "el enlace",
                                                                       dm.explain(d.get("error"))))
        left = [(i, x) for i, x in ids.items() if not x.get("done")]
        run = [st[i] for i, x in left]
        if time.time() - began < 15 and any(d.get("state") == "paused" for d in run):
            for d in run:                            # se reanudó antes de que terminara de pararse: se vuelve a pedir
                if d.get("state") == "paused":
                    try:
                        dm.act(d["id"], "resume")
                    except Exception:
                        pass                         # justo ha empezado o un corte suelto: se mira otra vez en un segundo
            cancel.wait(1)
            continue
        if left and all(d.get("state") == "paused" for d in run):
            with LOCK:                               # lo han parado en la web de la consola: aquí también queda en pausa
                job["_pause"] = True
            jlog(job, "Pausado desde la web de PS5 Download Manager")
            raise E.Cancelled()
        known = all(x.get("size", 0) > 0 for x in ids.values())
        if known and not sized:                      # ya se sabe cuánto ocupa: ¿cabe? (lo comprimido, dos veces)
            sized = True
            need = sum(max(0, x["size"] - x["got"]) + (x["size"] if not job.get("raw") and E.is_archive(x["name"]) else 0)
                       for x in ids.values())
            free = dm.free(disk)
            if free is not None and need + margin_bytes(disk) > free:
                drop()
                with LOCK:
                    for u in [u for u, y in dls.items() if not y.get("done")]:
                        dls.pop(u)
                raise no_space(job, need, free, "No hay sitio en la PS5: hacen falta unos %s y quedan %s libres (con el "
                                                "margen de Ajustes)." % (human(need), human(free)), disk)
        nd = len(ids) - len(left)
        setj(job, total=sum(x["size"] for x in ids.values()) if known else -1, sent=sum(x.get("got", 0) for x in ids.values()),
             speed=sum(float(d.get("speed") or 0) for d in run),
             phase=("En espera en la cola de PS5 Download Manager" if run and all(d.get("state") == "queued" for d in run)
                    else "La consola descarga sola: %d de %d listos" % (nd, len(ids))))
        if not left:
            return
        cancel.wait(1.5)


def _dm_unpack(job, cancel, cfg, dm, folder, root, names, sets_done):
    """Lo que ha bajado -> dónde queda: los comprimidos se descomprimen en la consola y se colocan en el destino."""
    out, sets = [], {}
    for n in names:
        sets.setdefault(E.set_key(n) if E.is_archive(n) and not job.get("raw") else "=" + n, []).append(n)
    for k, (key, vols) in enumerate(sets.items()):
        if cancel.is_set():
            raise E.Cancelled()
        got = sets_done.get(key) or {}
        if got.get("out"):
            _dm_drop(cfg, folder, got)
            out += got["out"]
            continue
        if key.startswith("="):
            res = [_dm_put(job, cfg, folder + "/" + vols[0], root, raw=bool(job.get("raw")))]
        else:
            x = "%s/x%d" % (folder, k)
            if not got.get("x"):
                first = E.first_volume(vols) or vols[0]
                err = _dm_extract(job, cancel, cfg, dm, folder + "/" + first, x)
                if err:
                    try:
                        ftp_rmtree(cfg, x, threading.Event())
                    except Exception:
                        pass
                    # no se puede abrir allí: se queda el comprimido, no se pierde nada
                    jlog(job, "AVISO: no pude descomprimir %s en la consola: %s. Se queda como se bajó." % (first, err))
                    notify("warn", "Bajado, pero sin descomprimir", "%s: %s" % (job.get("title") or first, err),
                           {"tab": "Transfers", "job": job["id"]})
                    res = [_dm_put(job, cfg, folder + "/" + n, root, raw=True) for n in vols]
                    with LOCK:
                        sets_done[key] = {"out": res}
                    out += res
                    continue
                with LOCK:
                    sets_done[key] = {"x": x}
                save_jobs()
            base = re.sub(r"[\\/:*?\"<>|]", "_", _dm_base(vols[0])).strip(" .") or job["id"]
            res = _dm_place(job, cfg, x, base, root)
        with LOCK:
            sets_done[key] = {"out": res}
            if not key.startswith("="):
                if cfg.get("delete_archives", True):
                    sets_done[key]["rm"] = vols
                else:
                    jlog(job, "Los comprimidos se quedan en %s" % folder)
        save_jobs()
        _dm_drop(cfg, folder, sets_done[key])
        out += res
    return out


def _dm_drop(cfg, folder, got):
    """Borra los comprimidos de la consola, solo cuando lo de dentro ya está en su sitio y apuntado (si se corta antes, al
    reintentar se vuelven a abrir: no se pierde nada)."""
    if not got.get("rm"):
        return
    for n in got["rm"]:
        try:
            E.Ftp(cfg).call(lambda f, n=n: f.delete(folder + "/" + n))
        except ftplib.error_perm:
            pass                       # ya no estaba
        except Exception:
            return                     # sin conexión: se borra al retomar
    with LOCK:
        got.pop("rm", None)


def _dm_base(name):
    k = E.set_key(name)
    return name[:len(k)] if name.lower().startswith(k) else k


def _dm_extract(job, cancel, cfg, dm, path, to):
    """Descomprime en la consola. Devuelve "" si fue bien o el motivo si no se puede (dañado, falta una parte…)."""
    try:
        ftp_rmtree(cfg, to, threading.Event())       # restos de un intento anterior cortado
    except Exception:
        pass
    E.Ftp(cfg).call(lambda f: _ftp_makedirs(f, to))
    name = posixpath.basename(path)
    pws = [""] + [p for p in ([job.get("password")] + list(cfg.get("passwords") or [])) if p]
    if job.get("password"):
        pws = pws[1:]
    if cfg.get("guess_passwords", True):
        pws += E.password_guesses([name])
    pws = list(dict.fromkeys(pws))
    for pw in pws:
        setj(job, status="descomprimiendo", phase="Descomprimiendo en la consola: %s" % name, sent=0, total=-1, speed=0.0)
        t0 = time.time()
        while True:
            if cancel.is_set():
                raise E.Cancelled()
            try:
                dm.extract(path, to, pw)
                break
            except E.PipeError as e:
                if "another file operation" not in str(e):
                    return str(e)
                setj(job, phase="Esperando a que PS5 Download Manager termine otra operación de archivos")
            except Exception as e:
                if time.time() - t0 > 600:
                    raise E.PipeError("Conexión con la PS5 perdida: PS5 Download Manager no contesta (%s)" % e)
            cancel.wait(2)
        silent = time.time()
        while True:
            if cancel.is_set():
                try:
                    dm.cancel_job()
                except Exception:
                    pass
                raise E.Cancelled()
            try:
                j = dm.state().get("job")
                silent = time.time()
            except Exception:
                if time.time() - silent > 600:
                    raise E.PipeError("Conexión con la PS5 perdida: PS5 Download Manager lleva 10 minutos sin contestar")
                cancel.wait(4)
                continue
            if not j or j.get("op") != "extract" or posixpath.basename(j.get("path") or "") != name:
                raise E.PipeError("PS5 Download Manager se ha reiniciado mientras descomprimía %s. Pulsa Reintentar: no se "
                                  "vuelve a bajar." % name)
            setj(job, total=int(j.get("total") or 0) or -1, sent=int(j.get("done") or 0),
                 phase="Descomprimiendo en la consola: %s" % name)
            if j.get("state") != "running":
                break
            cancel.wait(1)
        if j["state"] == "done":
            jlog(job, "Descomprimido en la consola: %s" % name)
            return ""
        if j["state"] == "cancelled":
            return "se canceló desde su web"
        if j.get("code") not in ("need_password", "wrong_password"):
            return dm.explain(j.get("error"))
    raise E.PipeError("El comprimido tiene contraseña y ninguna lo abre. Escríbela en el trabajo o en Ajustes y pulsa "
                      "Reintentar: no se vuelve a bajar.")


DM_EXTRA_RX = re.compile(r"(?i)\.(txt|nfo|url|html?|jpe?g|png|md|sfv|md5|sha1|sha256)$")


def _dm_place(job, cfg, x, base, root):
    """Coloca lo descomprimido: una sola carpeta va con su nombre al destino (PPSA…-app, no comprimido/PPSA…-app); las
    imágenes y los .pkg, sueltos donde los busca la consola; y lo demás, en una carpeta con el nombre del comprimido."""
    lst = E.Ftp(cfg).call(lambda f: [(n, v.get("type")) for n, v in E.ftp_listdir(f, x) if n not in (".", "..")])
    dirs = [n for n, t in lst if t == "dir"]
    files = [n for n, t in lst if t != "dir"]
    main = [n for n in files if n.lower().endswith(E.IMAGE_EXTS + (".pkg", ".fpkg"))]
    rest = [n for n in files if n not in main]
    if all(DM_EXTRA_RX.search(n) for n in rest) and ((len(dirs) == 1 and not main) or (main and not dirs)):
        out = [_dm_put(job, cfg, x + "/" + n, root) for n in dirs + main]
        if rest:                                     # los .txt y demás que venían al lado: no se borran
            _dm_put(job, cfg, x, root, name=base + " (textos)", raw=True)
        else:
            _dm_rmdir(x)
        return out
    return [_dm_put(job, cfg, x, root, name=base)]


def _dm_put(job, cfg, src, root, name="", raw=False):
    """Mueve algo ya bajado a su sitio (mismo disco: es un renombrado, al momento). Nunca pisa lo que haya: si en el
    destino ya hay algo con ese nombre, lo deja en la carpeta de descargas y avisa."""
    name = name or posixpath.basename(src)
    low = name.lower()
    dest = (job.get("dest") or "/data/homebrew").rstrip("/")

    def work(f):
        isdir = _ftp_kind(f, src) == "dir"
        if raw or not (isdir or low.endswith(E.IMAGE_EXTS + (".pkg", ".fpkg"))):
            to = root
        else:
            to = pkg_dir(dest) if not isdir and low.endswith((".pkg", ".fpkg")) else dest
        _ftp_makedirs(f, to)
        clash = to != root and _ftp_kind(f, to + "/" + name) is not None
        if clash:
            to = root
        n, stem, i = name, posixpath.splitext(name), 2
        while _ftp_kind(f, to + "/" + n) is not None:
            n = "%s (%d)%s" % ((name, i, "") if isdir else (stem[0], i, stem[1]))
            i += 1
        f.rename(src, to + "/" + n)
        return to + "/" + n, clash
    p, clash = E.Ftp(cfg).call(work)
    if clash:
        jlog(job, "AVISO: en el destino ya hay «%s»: no lo piso. Lo nuevo está en %s" % (name, p))
        notify("warn", "Ya había uno igual en la PS5", "No he pisado «%s». Lo nuevo está en %s: muévelo desde Archivos si "
               "quieres cambiarlo." % (name, p), {"tab": "Files"})
    else:
        jlog(job, "Colocado: %s" % p)
    return p


def zftpd_job(job, cancel, why=""):
    """«La PS5 lo baja sola»: cada enlace lo descarga zftpd en la propia consola (http, https, ftp y magnet; sigue
    donde iba si se corta). Los .zip se descomprimen alli mismo; el resto se queda tal cual en la carpeta."""
    cfg = cfg_snapshot()
    z = F.Zftpd(cfg["ps5_ip"])
    if not z.alive():
        if why:
            raise E.PipeError("La consola no tiene con qué descargar: no pude cargar PS5 Download Manager (%s) y tampoco está "
                              "zftpd. Cárgalo en Descubrir › Herramientas y pulsa Reintentar, o elige «A la PS5»: esa vía no "
                              "lo necesita." % why.rstrip(" ."))
        raise E.PipeError("Para los magnet y los enlaces ftp hace falta zftpd en la consola y no contesta (puerto %d). "
                          "Inícialo en Descubrir › Herramientas › zftpd y pulsa Reintentar. "
                          "Si lo que quieres es mandar el archivo desde aquí a la PS5, vuelve a Nueva transferencia y elige "
                          "«A la PS5»: esa vía no necesita zftpd." % F.Zftpd.PORT)
    urls = [x for x in job["lines"] if re.match(r"^((https?|ftp)://|magnet:\?)", x, re.I)]
    if not urls:
        raise E.PipeError("La consola solo puede bajar sola enlaces http, https, ftp o magnet (no archivos de tu PC).")
    dst = (job.get("zdl_dir") or ZDL_DIR).rstrip("/")
    try:
        E.Ftp(cfg).call(lambda f: _ftp_makedirs(f, dst))
    except Exception as e:
        raise E.PipeError("No pude crear %s en la consola por FTP: %s" % (dst, e))
    setj(job, status="enviando", phase="La consola empieza a descargar", total=-1, sent=0,
         title=job.get("title") or E.display_name(urllib.parse.unquote(urls[0].split("?")[0].rstrip("/").split("/")[-1]) or "magnet"))
    with LOCK:
        ids = dict(job.get("zdl_ids") or {})
    for u in urls:
        if u in ids:
            continue
        r = z.dl_start(u, dst)
        if not r.get("id"):
            raise E.PipeError("zftpd no aceptó el enlace: %s" % (r.get("error") or u))
        ids[u] = int(r["id"])
        jlog(job, "La consola descarga %s (en %s)" % (r.get("name") or u, dst))
    with LOCK:
        job["zdl_ids"] = ids
    save_jobs()
    want = set(ids.values())
    names = {}
    silent = time.time()
    while True:
        if cancel.is_set():
            for i in want:
                try:
                    z.dl_cancel(i)
                except Exception:
                    pass
            with LOCK:
                job["zdl_ids"] = {}
            raise E.Cancelled()
        try:
            st = [d for d in z.dl_status() if int(d.get("id") or 0) in want]
            silent = time.time()
        except Exception as e:
            if time.time() - silent > 600:           # se suelta la cola; al volver la consola sigue solo donde iba
                raise E.PipeError("Conexión con la PS5 perdida: zftpd lleva 10 minutos sin contestar")
            setj(job, phase="No contesta zftpd (%s): sigo esperando…" % e)
            time.sleep(5)
            continue
        if len(st) < len(want):
            gone = want - {int(d["id"]) for d in st}
            raise E.PipeError("zftpd ya no tiene %d de las descargas (¿se reinició la consola o el payload?). "
                              "Pulsa Reintentar: lo que llevaba se aprovecha." % len(gone))
        bad = [d for d in st if d.get("error")]
        if bad:
            with LOCK:
                job["zdl_ids"] = {}
            raise E.PipeError("La consola no pudo bajar %s: %s" % (bad[0].get("name") or bad[0].get("url"), bad[0]["error"]))
        tot = sum(int(d.get("total_size") or 0) for d in st)
        got = sum(int(d.get("downloaded") or 0) for d in st)
        spd = sum(float(d.get("speed") or 0) for d in st)
        ndone = sum(1 for d in st if d.get("done"))
        for d in st:
            names[int(d["id"])] = d.get("name") or ""
        queued = any(d.get("queued") for d in st)
        setj(job, total=tot if tot else -1, sent=got, speed=spd,
             phase=("En espera en la cola de zftpd" if queued and not got else
                    "La consola descarga sola: %d de %d listos" % (ndone, len(st))))
        if ndone == len(st):
            break
        time.sleep(2)
    files = ["%s/%s" % (dst, names[i]) for i in want if names.get(i)]
    out = []
    for fp in files:
        if fp.lower().endswith(".zip") and not job.get("raw"):
            folder = "%s/%s" % ((job.get("dest") or "/data/homebrew").rstrip("/"), posixpath.basename(fp)[:-4])
            setj(job, status="descomprimiendo", phase="Descomprimiendo en la consola: %s" % posixpath.basename(fp), sent=0)
            try:
                z.extract(fp, folder)
                while True:
                    if cancel.is_set():
                        try:
                            z.post("/api/extract_cancel")
                        except Exception:
                            pass
                        raise E.Cancelled()
                    pr = z.extract_progress()
                    setj(job, total=int(pr.get("total_bytes") or 0) or -1, sent=int(pr.get("bytes_extracted") or 0))
                    if pr.get("error"):
                        raise E.PipeError(pr.get("error_msg") or "error al descomprimir")
                    if pr.get("done") or not pr.get("active"):
                        break
                    time.sleep(1.5)
                folder = _zdl_flatten(cfg, folder)
                out.append(folder)
                jlog(job, "Descomprimido en la consola: %s" % folder)
                try:
                    E.Ftp(cfg).call(lambda f: f.delete(fp))
                except Exception:
                    pass
                continue
            except E.Cancelled:
                raise
            except Exception as e:
                jlog(job, "No pude descomprimirlo en la consola (%s): se queda el .zip" % e)
        out.append(fp)
    setj(job, status="hecho", result=out, speed=0.0, phase="Bajado por la consola: %s" % ", ".join(out)[:300])
    with LOCK:
        job["zdl_ids"] = {}
    jlog(job, "Terminado (descargado por la consola)")
    record_history(job)


def _zdl_flatten(cfg, folder):
    """Si el .zip traia una sola carpeta dentro (lo normal), se sube un nivel: /data/homebrew/PPSA..., no
    /data/homebrew/nombre-del-zip/PPSA..."""
    def work(f):
        lst = E.ftp_listdir(f, folder)
        if len(lst) != 1 or lst[0][1].get("type") != "dir":
            return folder
        sub = lst[0][0]
        up = posixpath.dirname(folder) + "/" + sub
        if _ftp_isdir(f, up):
            return folder
        f.rename(folder + "/" + sub, up)
        f.rmd(folder)
        return up
    try:
        return E.Ftp(cfg).call(work)
    except Exception:
        return folder


def _ftp_makedirs(f, path):
    cur = ""
    for part in [x for x in path.split("/") if x]:
        cur += "/" + part
        try:
            f.mkd(cur)
        except ftplib.all_errors:
            pass


# ---------------------------------------------------------------------------
# Panel de actualizaciones: version que tienes de cada titulo frente a la ultima que conocen prosperopatches.com
# (PS5) y orbispatches.com (PS4), webs publicas de terceros. Solo se mira el numero de version: no se descarga nada
# ni se habla con servidores de Sony. Para actualizar, PatchDL (Recomendados).
# ---------------------------------------------------------------------------

UPD_FILE = os.path.join(DATA_DIR, "actualizaciones.json")
UPD = {"busy": False, "done": 0, "n": 0, "current": "", "error": ""}
UPD_CANCEL = threading.Event()
PS5_VER_RX = re.compile(r"\b(\d{2}\.\d{3}\.\d{3})\b")
PS4_VER_RX = re.compile(r"\b(?:v|ver\.?\s*|version\s*)?(\d{2}\.\d{2})\b", re.I)


def _ver_key(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except Exception:
        return ()


def _fw_tuple(fw):
    try:
        return tuple(int(x) for x in re.findall(r"\d+", str(fw))[:2])
    except Exception:
        return ()


def upd_lookup(tid):
    """Versiones de un Title ID en prosperopatches.com (PS5) u orbispatches.com (PS4), como las pide su propia web
    (la pagina del titulo trae un codigo y con el se piden sus versiones). Solo numeros de version y firmware."""
    tid = tid.upper()
    ps4 = tid.startswith(("CUSA", "PLAS"))
    base = os.environ.get("PS5D_PATCHSITE") or ("https://orbispatches.com" if ps4 else "https://prosperopatches.com")
    url = "%s/%s" % (base, tid)
    ua = {"User-Agent": "PS5Directo (%s)" % VERSION}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=dict(ua, Accept="text/html")), timeout=20) as r:
            html = r.read(3 * 1024 * 1024).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"latest": "", "url": url, "found": False}
        raise
    vers = []
    m = re.search(r'data-key="([0-9a-fA-F]+)"', html) or re.search(r"'key':\s*'([0-9a-fA-F]+)'", html)
    if m:
        body = json.dumps({"titleid": tid, "key": m.group(1)}).encode()
        req = urllib.request.Request(base + "/api/internal/loadpatches", data=body, method="POST",
                                     headers=dict(ua, **{"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                                                         "X-Requested-With": "XMLHttpRequest", "Referer": url}))
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                txt = r.read(2 * 1024 * 1024).decode("utf-8", "replace")
            j = json.loads(txt)
            for e in _walk_dicts(j):
                v = e.get("content_ver") or e.get("version")
                if v and re.match(r"^\d{2}\.\d{2,3}", str(v)):
                    vers.append({"v": str(v), "fw": str(e.get("required_firmware") or "")})
        except Exception:
            vers = []
    if not vers:
        rx = PS4_VER_RX if ps4 else PS5_VER_RX
        vers = [{"v": v, "fw": ""} for v in rx.findall(html) if _ver_key(v) and _ver_key(v)[0] < 100]
    if not vers:
        return {"latest": "", "url": url, "found": False}
    best = max(vers, key=lambda x: _ver_key(x["v"]))
    out = {"latest": best["v"], "need_fw": "" if ps4 else best["fw"], "url": url, "found": True}
    with LOCK:
        mine = (SETTINGS.get("console_fw") or "").strip()
    if mine and not ps4:
        ok = [x for x in vers if x["fw"] and _fw_tuple(x["fw"]) <= _fw_tuple(mine)]
        if ok:
            out["fits"] = max(ok, key=lambda x: _ver_key(x["v"]))["v"]
    return out


def _walk_dicts(o):
    if isinstance(o, dict):
        yield o
        for v in o.values():
            yield from _walk_dicts(v)
    elif isinstance(o, list):
        for v in o:
            yield from _walk_dicts(v)


def upd_load():
    try:
        with open(UPD_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def upd_items():
    """Lo instalado de la Biblioteca (una entrada por Title ID, la version mas alta que tengas)."""
    with LOCK:
        res = LIB.get("items") or {}
    out = {}
    for it in (res.get("items") or []):
        tid = (it.get("tid") or "").upper()
        if not re.match(r"^[A-Z]{4}\d{5}$", tid) or tid.startswith("NPXS") or it.get("extra"):
            continue
        v = it.get("version") or ""
        cur = out.get(tid)
        if not cur or _ver_key(v) > _ver_key(cur["have"]):
            out[tid] = {"tid": tid, "title": it.get("title") or it.get("name") or tid, "have": v,
                        "path": it.get("path") or ""}
    return out


def upd_check(force=False):
    if UPD["busy"]:
        return
    UPD_CANCEL.clear()
    items = upd_items()
    if not items:
        UPD.update(error="Primero abre la Biblioteca para que lea lo que tienes en la consola.")
        return
    UPD.update(busy=True, done=0, n=len(items), current="", error="")

    def run():
        cache = upd_load()
        try:
            for k, (tid, it) in enumerate(sorted(items.items(), key=lambda x: x[1]["title"].lower())):
                if UPD_CANCEL.is_set():
                    break
                UPD.update(done=k, current=it["title"])
                c = cache.get(tid)
                if c and not force and time.time() - c.get("t", 0) < 24 * 3600:
                    continue
                try:
                    r = upd_lookup(tid)
                    r["t"] = time.time()
                    cache[tid] = r
                except Exception as e:
                    cache[tid] = dict(c or {}, err=str(e)[:200], t=time.time())
                time.sleep(1.2)            # sin prisas: es una web de voluntarios
                if k % 5 == 0:
                    _save_json(UPD_FILE, cache)
            _save_json(UPD_FILE, cache)
            news = [it for tid, it in items.items() if cache.get(tid, {}).get("latest")
                    and it["have"] and _ver_key(cache[tid]["latest"]) > _ver_key(it["have"])]
            if news:
                notify("info", "Actualizaciones disponibles: %d" % len(news),
                       ", ".join(x["title"] for x in news[:6]) + (" y más" if len(news) > 6 else ""),
                       {"tab": "Library"}, key="upd%d" % int(time.time() // 3600))
        except Exception as e:
            UPD["error"] = str(e)
        finally:
            UPD.update(busy=False, done=UPD["n"], current="")
    threading.Thread(target=run, daemon=True).start()


def upd_state():
    cache = upd_load()
    items = upd_items()
    rows = []
    for tid, it in items.items():
        c = cache.get(tid) or {}
        latest = c.get("latest") or ""
        st = ("new" if latest and it["have"] and _ver_key(latest) > _ver_key(it["have"]) else
              "ok" if latest and it["have"] else "unknown" if c else "unchecked")
        rows.append(dict(it, latest=latest, url=c.get("url") or "", state=st, err=c.get("err") or "",
                         checked=c.get("t"), need_fw=c.get("need_fw") or "", fits=c.get("fits") or ""))
    order = {"new": 0, "ok": 2, "unknown": 1, "unchecked": 3}
    rows.sort(key=lambda r: (order[r["state"]], r["title"].lower()))
    return dict(UPD, items=rows)


# ---------------------------------------------------------------------------
# ☁️ Mis almacenamientos (rclone): navegar tus nubes, bajar al PC o mandar a la consola. Los archivos sueltos se
# sirven en este PC solo para PS5 Directo (127.0.0.1, con codigo en la ruta) y entran en la cola como cualquier
# enlace: se bajan con varias conexiones, continuan si se cortan y se descomprimen o convierten igual.
# ---------------------------------------------------------------------------

CLOUD = {"busy": False, "phase": "", "pct": 0, "error": "", "done": ""}
CLOUD_SRV = {}           # remoto -> {"proc", "port", "token"}
CLOUD_LOCK = threading.Lock()
CLOUD_VER = {"v": None}


def cloud_exe():
    return F.rclone_path(DATA_DIR)


def _remote_ok(name):
    if not re.match(r"^[\w][\w .-]{0,60}$", name or ""):
        raise E.PipeError("Nombre de almacenamiento no válido (letras, números, guiones)")
    return name


def cloud_state():
    exe = cloud_exe()
    out = {"installed": bool(exe), "types": F.CLOUD_TYPES, "remotes": [], "srv": sorted(CLOUD_SRV)}
    out.update({k: CLOUD[k] for k in CLOUD})
    if not exe:
        return out
    if CLOUD_VER["v"] is None:
        try:
            CLOUD_VER["v"] = (F.rclone_run(exe, ["version"], 20).splitlines() or [""])[0].replace("rclone ", "")
        except Exception:
            CLOUD_VER["v"] = ""
    out["version"] = CLOUD_VER["v"]
    try:
        for ln in F.rclone_run(exe, ["listremotes", "--long"], 30).splitlines():
            name, _, typ = ln.partition(":")
            if name.strip():
                out["remotes"].append({"name": name.strip(), "type": typ.strip()})
    except Exception as e:
        out["error"] = str(e)
    return out


def _cloud_bg(phase, fn):
    if CLOUD["busy"]:
        raise E.PipeError("Espera: ya estoy con otra cosa de las nubes")
    CLOUD.update(busy=True, phase=phase, pct=0, error="", done="")

    def run():
        try:
            CLOUD["done"] = fn() or ""
        except Exception as e:
            CLOUD["error"] = str(e)
        finally:
            CLOUD.update(busy=False, phase="")
    threading.Thread(target=run, daemon=True).start()


def cloud_install():
    def fn():
        def prog(got, total):
            CLOUD["pct"] = int(got * 100 / total) if total else 0
        path, tag = F.rclone_install(DATA_DIR, prog)
        CLOUD_VER["v"] = None
        return "rclone %s instalado" % tag
    _cloud_bg("Bajando rclone de su GitHub oficial…", fn)


def cloud_add(name, typ, fields):
    exe = cloud_exe()
    if not exe:
        raise E.PipeError("Primero instala rclone")
    name = _remote_ok(name)
    t = next((x for x in F.CLOUD_TYPES if x["type"] == typ), None)
    if not t:
        raise E.PipeError("Tipo no admitido aquí: usa «Configurar a mano»")
    args = ["config", "create", name, typ]
    for k in t.get("fields") or []:
        v = str((fields or {}).get(k) or "")
        if not v:
            raise E.PipeError("Falta: %s" % k)
        args += [k, v]
    if t.get("fields"):
        args.append("--obscure")
    if t.get("oauth"):
        _cloud_bg("Se ha abierto el navegador: entra en tu cuenta y da permiso a rclone. Vuelve aquí al terminar.",
                  lambda: (F.rclone_run(exe, args, 600), "Añadido: %s" % name)[1])
        return
    F.rclone_run(exe, args, 60)
    CLOUD["done"] = "Añadido: %s" % name


def cloud_ls(remote, path):
    exe = cloud_exe()
    if not exe:
        raise E.PipeError("Primero instala rclone")
    _remote_ok(remote)
    path = (path or "").strip("/")
    raw = F.rclone_run(exe, ["lsjson", "%s:%s" % (remote, path), "--max-depth", "1", "--no-mimetype"], 180)
    items = []
    for x in json.loads(raw or "[]"):
        items.append({"name": x.get("Name"), "dir": bool(x.get("IsDir")), "size": x.get("Size"),
                      "t": x.get("ModTime"), "path": (path + "/" if path else "") + (x.get("Name") or "")})
    items.sort(key=lambda x: (not x["dir"], (x["name"] or "").lower()))
    return {"remote": remote, "path": path, "items": items}


def cloud_serve(remote):
    """Arranca (o reutiliza) «rclone serve http» de un remoto, solo en este PC."""
    exe = cloud_exe()
    if not exe:
        raise E.PipeError("rclone no está instalado")
    with CLOUD_LOCK:
        s = CLOUD_SRV.get(remote)
        if s and s["proc"].poll() is None:
            return s
        import subprocess
        sk = socket.socket()
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
        sk.close()
        token = secrets.token_hex(8)
        proc = subprocess.Popen([exe, "serve", "http", remote + ":", "--addr", "127.0.0.1:%d" % port, "--read-only",
                                 "--baseurl", "/" + token, "--vfs-cache-mode", "off"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=F.NO_WINDOW)
        t0 = time.time()
        while time.time() - t0 < 20 and not _port_open("127.0.0.1", port, 0.5):
            if proc.poll() is not None:
                raise E.PipeError("rclone no pudo abrir %s" % remote)
            time.sleep(0.3)
        s = {"proc": proc, "port": port, "token": token}
        CLOUD_SRV[remote] = s
        return s


def cloud_stop_all():
    for s in list(CLOUD_SRV.values()):
        try:
            s["proc"].terminate()
        except Exception:
            pass


import atexit  # noqa: E402
atexit.register(lambda: cloud_stop_all())


def cloud_urls(remote, paths):
    s = cloud_serve(remote)
    return ["http://127.0.0.1:%d/%s/%s" % (s["port"], s["token"], urllib.parse.quote(p.strip("/"))) for p in paths]


def cloud_fix_job(job):
    """Al empezar o reintentar un trabajo de la nube, el servidor local puede ser otro: rehace los enlaces."""
    c = job.get("cloud")
    if c:
        with LOCK:
            job["lines"] = cloud_urls(c["remote"], c["paths"])


def cloud_send(remote, items, to):
    """items: [{"path", "dir", "name"}]. to: 'pc' (bajar a tu PC) o 'ps5' (a la consola, como cualquier enlace)."""
    _remote_ok(remote)
    files = [x["path"] for x in items if not x.get("dir")]
    dirs = [x["path"] for x in items if x.get("dir")]
    out = {"jobs": 0, "copy": bool(dirs)}
    with LOCK:
        dest = SETTINGS.get("dest") or "/data/homebrew"
    if files:
        c = {"remote": remote, "paths": files}
        job = new_job(cloud_urls(remote, files), "", dest, where="keep" if to == "pc" else None,
                      keep_steps="dl" if to == "pc" else "")
        job["cloud"] = c
        job["title"] = "☁️ %s: %s" % (remote, posixpath.basename(files[0]) + (" y %d más" % (len(files) - 1) if len(files) > 1 else ""))
        with WAKE:
            JOBS.append(job)
            WAKE.notify_all()
        save_jobs()
        out["jobs"] = 1
    if dirs:
        exe = cloud_exe()
        root = os.path.join(downloads_dir(), "PS5 Directo", "Nube")

        def fn():
            done = []
            for k, d in enumerate(dirs):
                local = os.path.join(root, E.safe_name(posixpath.basename(d)) or "carpeta")
                CLOUD["phase"] = "Bajando la carpeta %s (%d de %d)" % (d, k + 1, len(dirs))
                _rclone_copy(exe, "%s:%s" % (remote, d), local)
                done.append(local)
                if to == "ps5":
                    job = new_job([local], "", dest, title="☁️ %s" % posixpath.basename(d))
                    with WAKE:
                        JOBS.append(job)
                        WAKE.notify_all()
                    save_jobs()
            return ("Carpetas en tu PC: %s" % ", ".join(done)) + (" — y en la cola para la consola" if to == "ps5" else "")
        _cloud_bg("Bajando carpetas de la nube…", fn)
    return out


def _rclone_copy(exe, src, dst):
    import subprocess
    os.makedirs(dst, exist_ok=True)
    p = subprocess.Popen([exe, "copy", src, dst, "--stats", "1s", "--use-json-log", "--stats-log-level", "NOTICE",
                          "--transfers", "4"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                         creationflags=F.NO_WINDOW)
    last = ""
    for raw in p.stderr:
        ln = raw.decode("utf-8", "replace").strip()
        try:
            j = json.loads(ln)
        except Exception:
            last = ln or last
            continue
        st = j.get("stats") or {}
        if st.get("totalBytes"):
            CLOUD["pct"] = int(st.get("bytes", 0) * 100 / st["totalBytes"])
        if j.get("level") == "error":
            last = j.get("msg") or last
    if p.wait() != 0:
        raise E.PipeError("rclone no pudo bajar %s: %s" % (src, last[:300]))


SYS_HIST = []         # [(t, cpu_temp, title_id)] para la grafica de la pestana Sistema
TEMP_FILE = os.path.join(DATA_DIR, "temperaturas.json")
NOWPLAY = {"tid": "", "name": "", "fps": None, "t": 0, "src": ""}
SYS_T = [0.0]


def _title_name(tid, extra=None):
    if not tid:
        return ""
    if extra and extra.get(tid):
        return extra[tid]
    t = (lib_load().get("titles") or {}).get(tid) or {}
    return t.get("title") or tid


def _temps_load():
    try:
        with open(TEMP_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {"titles": {}, "hist": []}


def sys_sample(ex=None):
    """Cada minuto, con ps5-exporter cargado: apunta la temperatura y que titulo estaba abierto, para la grafica y
    para saber que titulo calienta mas la consola. Tambien rellena «Ahora en la consola»."""
    ip = cfg_snapshot().get("ps5_ip") or ""
    if ex is None:
        if not ip or not _port_open(ip, F.EXPORTER_PORT, 1.0):
            NOWPLAY.update(tid="", name="", fps=None, src="")
            return None
        try:
            ex = F.exporter_summary(F.exporter_metrics(ip))
        except Exception:
            return None
    tid = ex.get("running") or ""
    NOWPLAY.update(tid=tid, name=_title_name(tid, ex.get("smp_names")), fps=ex.get("fps"), t=time.time(), src="exporter")
    temp = ex.get("cpu_temp")
    if temp is None:
        return ex
    now = int(time.time())
    with LOCK:
        if not SYS_HIST or now - SYS_HIST[-1][0] >= 50:
            SYS_HIST.append((now, temp, tid))
            del SYS_HIST[:-1440]
            d = _temps_load()
            d["hist"] = [h for h in d.get("hist", []) if now - h[0] < 7 * 86400][-10080:] + [[now, temp, tid]]
            if tid:
                a = d.setdefault("titles", {}).setdefault(tid, {"n": 0, "sum": 0.0, "max": 0.0, "name": ""})
                a["n"] += 1
                a["sum"] += temp
                a["max"] = max(a["max"], temp)
                a["name"] = NOWPLAY["name"] or a.get("name") or tid
                if ex.get("watts"):
                    a["wsum"] = a.get("wsum", 0.0) + ex["watts"]
            try:
                _save_json(TEMP_FILE, d)
            except Exception:
                pass
    return ex


def sys_state():
    cfg = cfg_snapshot()
    ip = cfg.get("ps5_ip") or ""
    host = E.clean_host(ip)[0] if ip else ""
    out = {"overlay": _port_open(ip, 8585, 1.2) if ip else False,
           "overlay_url": "http://%s:8585" % host if ip else "",
           "prefbar": _port_open(ip, 8998, 1.2) if ip else False,
           "prefbar_url": "http://%s:8998" % host if ip else "",
           "zftpd_url": "http://%s:8888" % host if ip else "",
           "exporter": bool(ip) and _port_open(ip, F.EXPORTER_PORT, 1.2)}
    if out["exporter"]:
        try:
            ex = F.exporter_summary(F.exporter_metrics(ip))
            out.update({k: v for k, v in ex.items() if k != "smp_names"})
            if ex.get("uptime_seconds"):
                CONSOLE_BOOT.update(epoch=time.time() - float(ex["uptime_seconds"]), t=time.time())
            sys_sample(ex)
            out["running_name"] = NOWPLAY["name"]
        except Exception as e:
            out["exporter_error"] = str(e)
    z = F.Zftpd(ip)
    out["zftpd"] = z.alive() if ip else False
    if out["zftpd"] and out.get("cpu_temp") is None:
        st = z.stats()
        out.update({k: v for k, v in st.items() if out.get(k) is None})
        if st.get("cpu_temp") is not None:
            with LOCK:
                SYS_HIST.append((int(time.time()), st["cpu_temp"], ""))
                del SYS_HIST[:-1440]
    d = _temps_load()
    hist = [tuple(h) for h in d.get("hist", []) if time.time() - h[0] < 6 * 3600]
    with LOCK:
        live = [h for h in SYS_HIST if time.time() - h[0] < 6 * 3600]
    seen = {h[0] for h in hist}
    hist = sorted(hist + [h for h in live if h[0] not in seen])
    out["hist"] = [[h[0], h[1], h[2] if len(h) > 2 else ""] for h in hist][-720:]
    names = {}
    for h in out["hist"]:
        if h[2] and h[2] not in names:
            names[h[2]] = _title_name(h[2])
    out["hist_names"] = names
    hot = []
    for tid, a in (d.get("titles") or {}).items():
        if a.get("n", 0) >= 5:
            hot.append({"tid": tid, "name": a.get("name") or tid, "avg": round(a["sum"] / a["n"], 1),
                        "max": a.get("max"), "minutes": a["n"],
                        "watts": round(a["wsum"] / a["n"]) if a.get("wsum") else None})
    out["hot"] = sorted(hot, key=lambda x: -x["avg"])[:10]
    return out


def transfer_worker():
    while True:
        with WAKE:
            job = None
            while job is None:
                hold = sched_wait()
                if hold > 0:
                    WAKE.wait(min(hold, 30))
                    continue
                for j in JOBS:
                    if j["status"] == "pendiente":
                        job = j
                        break
                if job is None:
                    WAKE.wait()
            cancel = CANCELS.setdefault(job["id"], threading.Event())
            cancel.clear()
            job["status"] = "comprobando"
            F.CHILD.job = job["id"]
        try:
            if job.get("where") == "zdl":
                zdl_job(job, cancel)
                save_jobs()
                continue
            if job.get("cloud"):
                cloud_fix_job(job)
            if any(is_torrent(x) for x in job["lines"]):
                torrent_stage(job, cfg_snapshot(), cancel)
            if job.get("emu_unpack"):
                emu_unpack(job, cfg_snapshot(), cancel)
            srcs = probe_job(job, cancel)
            sets = split_into_sets(srcs)
            if len(sets) > 1:
                jlog(job, "Detectados %d archivos distintos: los separo en varios trabajos" % len(sets))
                with LOCK:
                    idx = JOBS.index(job)
                    for k, extra in enumerate(sets[1:], 1):
                        nj = new_job([s.original for s in extra], job["password"], job["dest"],
                                     where=job.get("where"), raw=job.get("raw"), fmt=job.get("fmt"),
                                     comp=job.get("comp"), pcdir=job.get("pcdir") or "",
                                     keep_steps=job.get("keep_steps") or "")
                        nj["fmt_set"] = job.get("fmt_set", False)
                        for kk in ("emu", "emu_tmp") + (("orig_lines",) if job.get("emu_tmp") else ()):
                            if job.get(kk):
                                nj[kk] = job[kk]
                        if job.get("alembic"):
                            nj["alembic"] = job["alembic"]      # «convertir en la PS5» vale para todos
                        nj["checks"] = {k: v for k, v in (job.get("checks") or {}).items()
                                        if k in {x.name.lower() for x in extra}}
                        nj["sources"] = describe(extra)
                        nj["title"] = E.display_name(extra[0].name)
                        JOBS.insert(idx + k, nj)
                    job["lines"] = [s.original for s in sets[0]]
                srcs = sets[0]
            setj(job, sources=describe(srcs), title=job["title"] or E.display_name(srcs[0].name))
            save_jobs()
            if job.get("where") == "keep":
                out = keep_on_pc_job(job, srcs, cancel)
                setj(job, status="hecho", result=[out], speed=0.0, conv_text="",
                     phase="Listo en tu PC: %s" % out)
                jlog(job, "Terminado: %s" % out)
                record_history(job)
                notify("ok", "Listo en tu PC: %s" % (job.get("title") or os.path.basename(out)), out,
                       {"tab": "Library", "view": "pc"})
                if not COL["busy"]:
                    threading.Thread(target=collection_scan, daemon=True).start()
                save_jobs()
                continue
            info = transfer_job(job, srcs, cancel)
            if job.get("direct_pkg"):
                placed = info["placed"]
                setj(job, status="hecho", result=placed, phase="Enviado y verificado")
                record_history(job)
                notify("ok", "Enviado y verificado", "El PKG está en la carpeta elegida de la PS5.",
                       {"tab": "Files", "path": job["dest"]})
                save_jobs()
                continue
            setj(job, info=info, status="en cola para descomprimir",
                 phase="Enviado. Esperando turno para descomprimir")
            jlog(job, "Envio completo")
            with WAKE:
                EXTRACT_Q.append(job["id"])
                WAKE.notify_all()
        except NeedsDecision:
            setj(job, status="pausado", phase="Ya está en la consola: elige qué hacer", speed=0.0)
            ask = job.get("ask") or {}
            notify("warn", "Ya está en la PS5: %s" % (job.get("title") or ask.get("tid") or ""),
                   "Elige en la cola si lo envías igualmente, lo reemplazas o lo cancelas.",
                   {"tab": "Transfers", "job": job["id"]})
        except E.Cancelled:
            stopped(job)
        except Exception as e:
            msg = str(e)
            if "perdida" in msg:
                disk = disk_of(job.get("dest"))
                free = free_space(E.BFpilot(cfg_snapshot()), disk)
                if free is not None and free < margin_bytes(disk):
                    msg += " -- La PS5 solo tiene %s libres: seguramente se lleno el disco." % human(free)
            setj(job, status="error", error=msg, phase="Error", auto_retry=is_conn_lost(msg))
            jlog(job, "ERROR: %s" % msg)
            record_history(job)
            traceback.print_exc()
        save_jobs()


def extract_worker():
    while True:
        with WAKE:
            while not EXTRACT_Q:
                WAKE.wait()
            job = find(EXTRACT_Q.pop(0))
        if job is None or job["status"] != "en cola para descomprimir":
            continue
        cancel = CANCELS.setdefault(job["id"], threading.Event())
        F.CHILD.job = job["id"]
        try:
            placed = extract_job(job, job["info"], cancel)
            try:
                check_compat(job, placed)
            except Exception as e:
                jlog(job, "No pude comprobar el firmware: %s" % e)
            is_game = (job.pop("_placed_game", False)
                       or any(p.endswith("-app") or p.lower().endswith(E.IMAGE_EXTS) for p in placed)) \
                and (job.get("dest", "").startswith("/data/homebrew") or "/homebrew" in job.get("dest", ""))
            is_pkg = any(p.lower().endswith(".pkg") for p in placed)
            kraken = is_pkg and fpkg_kraken()
            if kraken:
                jlog(job, "Es un .fpkg: en tu firmware se abre sin instalar con Kraken Mount (Descubrir › Mejorar tus "
                          "títulos). Recuerda que Kraken Mount y ShadowMountPlus no funcionan a la vez")
            elif is_pkg:
                jlog(job, "Es un .fpkg: instálalo desde /data/pkg con «Instalar en la consola» (Biblioteca o Archivos "
                          "de la consola, con zftpd) o con el instalador de paquetes que uses")
            if is_game and job.get("alembic") and placed:
                placed = alembic_convert(job, placed, cancel) or placed
            if is_game and not kraken and not smp_present(cfg_snapshot()):
                jlog(job, "AVISO: no veo ShadowMountPlus en la consola. Sin él, lo que está en /data/homebrew no sale "
                          "en la pantalla de inicio: cárgalo (Descubrir › Herramientas, o Payload Manager) y en unos "
                          "segundos aparecerá.")
                notify("warn", "Copiado, pero falta ShadowMountPlus",
                       "%s está en la PS5, pero sin ShadowMountPlus no sale en la pantalla de inicio. Cárgalo y "
                       "aparecerá solo." % (job.get("title") or ""), {"tab": "Transfers", "job": job["id"]})
            setj(job, status="hecho", result=placed, extract_text="",
                 phase=("Listo: ábrelo con Kraken Mount (sin instalar)" if kraken
                        else "Listo en /data/pkg: instálalo con el instalador de paquetes" if is_pkg
                        else "Listo. ShadowMountPlus lo añadirá al inicio en unos segundos" if is_game
                        else "Listo. Copiado en la PS5"))
            jlog(job, "Terminado")
            record_history(job)
        except NeedsDecision:
            setj(job, status="pausado", phase="Ya está en la consola: elige qué hacer", speed=0.0)
            notify("warn", "Ya está en la PS5: %s" % (job.get("title") or ""),
                   "Elige en la cola si lo colocas igualmente, reemplazas la que hay o cancelas.",
                   {"tab": "Transfers", "job": job["id"]})
        except E.Cancelled:
            stopped(job)
        except Exception as e:
            msg = str(e)
            if "perdida" in msg:
                disk = disk_of(job.get("dest"))
                free = free_space(E.BFpilot(cfg_snapshot()), disk)
                if free is not None and free < margin_bytes(disk):
                    msg += " -- La PS5 solo tiene %s libres: seguramente se lleno el disco." % human(free)
            setj(job, status="error", error=msg, phase="Error", auto_retry=is_conn_lost(msg))
            jlog(job, "ERROR: %s" % msg)
            record_history(job)
            traceback.print_exc()
        save_jobs()


# ---------------------------------------------------------------------------
# Firmware: avisar de juegos que tu PS5 no podra arrancar
# ---------------------------------------------------------------------------

def check_compat(job, placed):
    if job.get("raw"):
        return
    folders = [p for p in placed or [] if not p.lower().endswith(E.IMAGE_EXTS + (".pkg",))]
    if not folders:
        return
    cfg = cfg_snapshot()
    f = E.Ftp(cfg).connect()
    try:
        for p in folders:
            try:
                facts = F.inspect_remote_game(f, p)
            except ftplib.all_errors:
                continue
            if not facts.get("tid"):
                continue
            remember_title(facts["tid"], facts.get("title"), facts.get("need_fw"), facts.get("fw_param"),
                           extra={"backport": facts.get("backport")})
            check_fw_warning(job, facts["tid"], facts.get("title"), facts.get("need_fw"), facts.get("fw_param"),
                             facts.get("backport"))
    finally:
        try:
            f.quit()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Biblioteca: los juegos y aplicaciones de la consola, con portada y firmware
# ---------------------------------------------------------------------------

LIB = {"busy": False, "done": 0, "total": 0, "current": "", "items": None, "error": "", "t": 0}
LIB_CANCEL = threading.Event()
LZ4_NAME_RE = re.compile(r"(?i)(^|[-_. \[(])lz4([-_. \])]|$)")
LIB_IMAGE_RE = re.compile(r"\.(ffpkg|exfat|ffpfsc|ffpfs|ufs2?)$", re.I)


GU_TID = "PPSA99440"     # PS5 Game Updater (theghostonline): su web va en el puerto 7920


def gu_status():
    """¿Esta PS5 Game Updater en la consola, bien colocado y en marcha?"""
    cfg = cfg_snapshot()
    out = {"present": False, "running": False, "url": "", "fix_from": "", "problem": ""}

    def look(f):
        try:
            names = {n: v for n, v in E.ftp_listdir(f, "/data/homebrew")}
        except ftplib.error_perm as e:
            if not str(e).startswith("550"):
                raise
            names = {}                             # aun no hay /data/homebrew (consola recien restablecida)
        if GU_TID in names and names[GU_TID]["type"] == "dir":
            sub = {n for n, _ in E.ftp_listdir(f, "/data/homebrew/" + GU_TID)}
            out["present"] = "sce_sys" in sub
            if not out["present"]:
                out["problem"] = "La carpeta /data/homebrew/%s no tiene sce_sys: está incompleta." % GU_TID
        for n, v in names.items():
            if n == GU_TID or GU_TID not in n.upper() or v["type"] != "dir":
                continue
            p = "/data/homebrew/" + n
            sub = {k: w for k, w in E.ftp_listdir(f, p)}
            if "sce_sys" in sub:
                out["fix_from"] = p
            else:
                inner = [k for k, w in sub.items() if w["type"] == "dir"]
                for k in inner:
                    if "sce_sys" in {x for x, _ in E.ftp_listdir(f, p + "/" + k)}:
                        out["fix_from"] = p + "/" + k
                        break
            if out["fix_from"]:
                out["problem"] = ("Está en %s, pero tiene que estar en /data/homebrew/%s para que funcione."
                                  % (out["fix_from"], GU_TID))
                break
        if out["present"]:                       # versión que tienes (para avisar si hay una nueva)
            try:
                pj = json.loads(F.ftp_read(f, "/data/homebrew/%s/sce_sys/param.json" % GU_TID, 0, 200000)
                                .decode("utf-8", "replace"))
                out["ver"] = str(pj.get("contentVersion") or pj.get("masterVersion") or "")[:30]
            except Exception:
                pass
        port = 7920
        try:
            raw = F.ftp_read(f, "/data/GameUpdater/engine.port", 0, 32).decode("ascii", "ignore").strip()
            if raw.isdigit():
                port = int(raw)
        except Exception:
            pass
        return port
    try:
        port = E.Ftp(cfg).call(look)
    except Exception as e:
        if conn_error_text(e) == str(e):   # sin conexion ya lo dice la Biblioteca: aqui no se repite
            out["problem"] = "No pude mirarlo: %s" % e
        return out
    out["url"] = "http://%s:%d/" % (cfg["ps5_ip"], port)
    src = gu_source()                          # de dónde se instala/actualiza (catálogo de RecompStore)
    if src:
        out["src"], out["latest"] = src["id"], src.get("version") or ""
        out["newer"] = bool(out.get("ver") and out["latest"] and _ver_tuple(out["latest"]) > _ver_tuple(out["ver"]))
    try:
        s = socket.create_connection((cfg["ps5_ip"], port), timeout=1.5)
        s.close()
        out["running"] = True
    except OSError:
        pass
    return out


def gu_source():
    """PS5 Game Updater en el catálogo de RecompStore (para instalarlo o ponerlo al día con un clic)."""
    with LOCK:
        items = list(RECOMP.get("items") or [])
    return next((x for x in items if x.get("repo") and re.search(r"(?i)game.?updater", x.get("name") or "")), None)


def gu_news():
    """Cada 6 h: si tienes PS5 Game Updater y hay una versión nueva, aviso en la campana."""
    try:
        st = gu_status()
    except Exception:
        return
    if st.get("present") and st.get("newer"):
        notify("info", "Versión nueva de PS5 Game Updater: %s" % st["latest"],
               "Tienes la %s. En Biblioteca › Aplicaciones de la consola, «Actualizar» la pone encima." % st["ver"],
               {"tab": "Library"}, key="gu:%s" % st["latest"])


def library_bases(bf, f):
    if bf.alive():
        try:
            return [b for b in game_bases(bf) if b.endswith("/homebrew") or b == "/data/homebrew"]
        except Exception:
            pass
    out = ["/data/homebrew"]
    for b in ["/mnt/usb%d/homebrew" % i for i in range(4)] + ["/mnt/ext%d/homebrew" % i for i in range(2)]:
        try:
            E.ftp_listdir(f, b)
            out.append(b)
        except ftplib.all_errors:
            pass
    return out


# ---------------------------------------------------------------------------
# Ordenar nombres: las imagenes (.ffpkg, .exfat, .ffpfs, .ffpfsc) y los .pkg con un nombre claro,
# «Titulo-PPSA01234-EU», sacado del propio param.json (sin bases de datos externas). Nunca carpetas: muchas
# aplicaciones y emuladores tienen que seguir llamandose como su Title ID. Idea de pristmc-code/game-library-renamer.
# ---------------------------------------------------------------------------

REN_LOG = os.path.join(DATA_DIR, "renombrados.json")
REN_SKIP_RX = re.compile(r"(?i)patch|backport|update|upd[_-]|dlc")


def ren_clean(t):
    import unicodedata
    t = unicodedata.normalize("NFKD", str(t or ""))
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[™®©]", "", t)
    t = re.sub(r"[^A-Za-z0-9]+", "_", t).strip("_")
    return re.sub(r"_+", "_", t)


def ren_target(title, tid, region, ext):
    """Nombre propuesto. ShadowMountPlus monta en /mnt/shadowmnt/<nombre>_<hash>: el nombre sin extension no puede
    pasar de 63 caracteres (58 en .ffpfsc, que va en pfsc/)."""
    tail = "-" + tid.upper() + ("-" + region if region else "")
    base = ren_clean(title) or tid.upper()
    if base.upper() == tid.upper():
        base, tail = tid.upper(), ("-" + region if region else "")
    limit = 58 if ext == "ffpfsc" else 63 if ext != "pkg" else 200
    base = base[:max(8, limit - len(tail))].rstrip("_")
    return base + tail + "." + ext


def rename_plan():
    with LOCK:
        lib = list(((LIB.get("items") or {}).get("items")) or [])
    if not lib:
        raise E.PipeError("Primero lee la Biblioteca (botón «Actualizar lista»).")
    titles = lib_load().get("titles") or {}
    cands = []
    for it in lib:
        if it.get("kind") == "image" and it.get("path", "").startswith(("/data/", "/mnt/usb", "/mnt/ext")):
            cands.append({"path": it["path"], "name": it["name"], "tid": it.get("tid") or "", "title": it.get("title") or "",
                          "region": it.get("region") or "", "ext": (it.get("ext") or it["name"].rsplit(".", 1)[-1]).lower(),
                          "mounted": bool(it.get("mounted"))})
    # .pkg en /data/pkg y en las carpetas de la Biblioteca (el titulo, si ya se conoce por su Title ID)
    cfg = cfg_snapshot()
    dirs = sorted({posixpath.dirname(c["path"]) for c in cands} | {"/data/pkg"})
    listing = {}

    def work(f):
        for d in dirs:
            try:
                listing[d] = {n for n, v in E.ftp_listdir(f, d)}
                for n, v in E.ftp_listdir(f, d):
                    if v["type"] == "file" and n.lower().endswith(".pkg"):
                        tid = E.title_id(n) or ""
                        t = titles.get(tid.upper()) or {}
                        cands.append({"path": d.rstrip("/") + "/" + n, "name": n, "tid": tid, "title": t.get("title") or "",
                                      "region": "", "ext": "pkg", "mounted": False})
            except ftplib.all_errors:
                listing[d] = set()
    E.Ftp(cfg).call(work)
    out, targets = [], {}
    for c in cands:
        d = posixpath.dirname(c["path"])
        it = dict(c, new="", status="", why="")
        if not c["tid"] or not c["title"]:
            it.update(status="skip", why="No sé su título (léelo antes en la Biblioteca)" if c["tid"] else "Sin Title ID")
        elif c["ext"] == "pkg" and REN_SKIP_RX.search(c["name"]):
            it.update(status="skip", why="Parche o backport: se deja como está")
        else:
            new = ren_target(c["title"], c["tid"], c["region"], c["ext"])
            it["new"] = new
            if new == c["name"]:
                it["status"] = "ok"
            elif new in listing.get(d, set()) or (d + "/" + new) in targets:
                it.update(status="conflict", why="Ya hay otro con ese nombre")
            else:
                it["status"] = "ready"
                targets[d + "/" + new] = c["path"]
        stem = c["name"].rsplit(".", 1)[0]
        if c["ext"] != "pkg" and len(stem) > (58 if c["ext"] == "ffpfsc" else 63):
            it["too_long"] = True       # tal como esta, ShadowMountPlus no lo puede montar
        out.append(it)
    order = {"ready": 0, "conflict": 1, "skip": 2, "ok": 3}
    out.sort(key=lambda x: (order.get(x["status"], 9), (x["title"] or x["name"]).lower()))
    try:
        with open(REN_LOG, encoding="utf-8") as fh:
            last = json.load(fh)
    except (OSError, ValueError):
        last = []
    return {"items": out, "undo": len(last[-1]["items"]) if last else 0}


def rename_apply(paths=None, undo=False):
    cfg = cfg_snapshot()
    try:
        with open(REN_LOG, encoding="utf-8") as fh:
            log = json.load(fh)
    except (OSError, ValueError):
        log = []
    if undo:
        if not log:
            raise E.PipeError("No hay nada que deshacer.")
        pairs = [(x["to"], x["from"]) for x in reversed(log[-1]["items"])]
    else:
        plan = {x["path"]: x for x in rename_plan()["items"] if x["status"] == "ready"}
        pairs = [(p, posixpath.dirname(p) + "/" + plan[p]["new"]) for p in (paths or []) if p in plan]
        if not pairs:
            raise E.PipeError("No hay nada marcado para renombrar.")
    done, errs = [], []

    for a, b in pairs:
        console_guard(a, change=True)
        console_guard(b)

    def work(f):
        for a, b in pairs:
            d = posixpath.dirname(b)
            try:
                if posixpath.basename(b) in {n for n, _ in E.ftp_listdir(f, d)}:
                    errs.append("%s: ya existe" % posixpath.basename(b))
                    continue
                f.rename(a, b)
                done.append({"from": a, "to": b})
            except ftplib.all_errors as e:
                errs.append("%s: %s" % (posixpath.basename(a), e))
    E.Ftp(cfg).call(work)
    if undo:
        log = log[:-1]
    elif done:
        log.append({"t": time.time(), "items": done})
    try:
        with open(REN_LOG, "w", encoding="utf-8") as fh:
            json.dump(log[-20:], fh, ensure_ascii=False, indent=1)
    except OSError:
        pass
    # la Biblioteca ya sabe los nombres nuevos (sin volver a leerlo todo)
    with LOCK:
        m = {x["from"]: x["to"] for x in done}
        for it in (((LIB.get("items") or {}).get("items")) or []):
            if it.get("path") in m:
                it["path"] = m[it["path"]]
                it["name"] = posixpath.basename(it["path"])
                it.pop("mounted", None)
    if done:
        print("Renombrados %d en la consola%s" % (len(done), " (deshecho)" if undo else ""))
    return {"done": len(done), "errors": errs}


def library_scan(refresh=False):
    cfg = cfg_snapshot()
    bf = E.BFpilot(cfg)
    alive = bool(bf.alive())
    cache = lib_load()
    ents = cache["entries"]
    titles = cache["titles"]
    conn = {"f": E.Ftp(cfg).connect()}
    ROOT_NAMES = {"system_data", "system_ex", "dev", "mnt", "preinst", "user"}

    def listdir(path):
        """Con BFpilot su listado (fiable); si no, FTP. Mismo formato que E.ftp_listdir."""
        if alive:
            try:
                return [(e["name"], {"type": "dir" if e.get("dir") else "file", "size": e.get("size") or 0,
                                     "mtime": e.get("mtime"), "mode": e.get("mode")}) for e in bf.listdir(path)]
            except E.PipeError:
                raise ftplib.error_perm("550 no existe")
        return E.ftp_listdir(ftp(), path)

    def ftp():
        try:
            conn["f"].voidcmd("NOOP")
        except Exception:
            try:
                conn["f"].close()
            except Exception:
                pass
            conn["f"] = E.Ftp(cfg).connect()
        return conn["f"]
    items = []
    try:
        work = []
        for base in library_bases(bf, ftp()):
            try:
                listing = listdir(base)
            except ftplib.all_errors:
                continue
            if len(ROOT_NAMES & {n for n, _ in listing}) >= 3:
                print("Biblioteca: %s devolvio la raiz de la consola, la salto" % base)
                continue                       # servidor que lista otra carpeta: no es la buena
            for n, x in listing:
                work.append((base, n, x))
        with LOCK:
            LIB.update(total=len(work), done=0)
        # imagenes montadas por ShadowMountPlus: /mnt/shadowmnt/<imagen>_<hash> (y pfsc/...). Dentro estan
        # su param.json y su portada, asi que las imagenes tambien tienen nombre y portada.
        mounts = []
        for mb in ("/mnt/shadowmnt", "/mnt/shadowmnt/pfsc"):
            try:
                ml = listdir(mb)
            except ftplib.all_errors:
                try:
                    ml = E.ftp_listdir(ftp(), mb)      # BFpilot no siempre lista los puntos de montaje
                except ftplib.all_errors:
                    continue
            for n, v in ml:
                if v["type"] != "dir" or n == "pfsc":
                    continue
                mp = mb + "/" + n
                c = ents.get("mount:" + mp)
                if c and c.get("mtime") == v.get("mtime") and (c.get("facts") or {}).get("v") == 5:
                    facts = c["facts"]
                else:
                    try:
                        try:
                            sub = listdir(mp)
                        except ftplib.all_errors:
                            sub = E.ftp_listdir(ftp(), mp)
                        if not any(k == "sce_sys" and w["type"] == "dir" for k, w in sub):
                            continue
                        facts = E.Ftp(cfg).call(lambda fx: F.inspect_remote_game(fx, mp, sub))
                        if any(k.lower().startswith(("ampr_assets", "ampr_emu", "ampr_zstd")) for k, w in sub):
                            facts["lz4"] = True
                            if any(k.lower().startswith("ampr_zstd") for k, w in sub):
                                facts["pack"] = "zstd"    # ampr-emu-ng (zstd), no LZ4
                        facts["v"] = 5 if facts.get("tid") else 0
                    except ftplib.all_errors:
                        continue
                    ents["mount:" + mp] = {"mtime": v.get("mtime"), "facts": facts}
                mounts.append({"path": mp, "key": n.rsplit("_", 1)[0].lower(), "facts": facts})

        def mount_for(fname, tid):
            low = fname.lower()
            stem = low.rsplit(".", 1)[0]
            for m in mounts:
                if m["key"] in (low, stem):
                    return m
            if tid:
                for m in mounts:
                    if (m["facts"].get("tid") or "").upper() == tid.upper():
                        return m
            return None
        for i, (base, name, x) in enumerate(work):
            if LIB_CANCEL.is_set():
                raise E.Cancelled()
            path = base + "/" + name
            with LOCK:
                LIB.update(done=i, current=path)
            drive = "USB" if base.startswith("/mnt/") else "Interno"
            if x["type"] == "dir":
                c = ents.get(path)
                if c and not refresh and c.get("mtime") == x.get("mtime") and (c.get("facts") or {}).get("v") == 5:
                    facts = c["facts"]
                else:
                    try:
                        listing = listdir(path)
                        if any(n == "sce_sys" and v["type"] == "dir" for n, v in listing):
                            # una conexion por juego (como las portadas): leer el eboot.bin a medias deja
                            # algunas conexiones descolocadas y fallaban las lecturas de los siguientes
                            facts = E.Ftp(cfg).call(lambda fx: F.inspect_remote_game(fx, path, listing))
                            if not facts.get("tid") and facts.get("icon"):
                                facts = E.Ftp(cfg).call(lambda fx: F.inspect_remote_game(fx, path, listing))
                            # carpeta empaquetada en LZ4 (PS5 Dump Forge): lleva ampr_assets.index
                            if any(n.lower().startswith(("ampr_assets", "ampr_emu", "ampr_zstd")) for n, v in listing):
                                facts["lz4"] = True
                                if any(n.lower().startswith("ampr_zstd") for n, v in listing):
                                    facts["pack"] = "zstd"
                        else:
                            facts = {"incomplete": True}
                        facts["v"] = 5 if (facts.get("tid") or facts.get("incomplete") or not facts.get("icon")) else 0
                    except ftplib.all_errors as e:
                        facts = {"error": str(e)}
                    c = {"mtime": x.get("mtime"), "facts": facts}
                    ents[path] = c
                it = dict(facts)
                it.update(path=path, name=name, kind="folder", drive=drive, size=c.get("size"),
                          cover=bool(facts.get("icon")))
                if not it.get("incomplete") and LZ4_NAME_RE.search(name):
                    it["lz4"] = True
                if not it.get("incomplete") and re.search(r"(?i)(^|[-_. \[(])zstd([-_. \])]|$)", name):
                    it["lz4"] = True
                    it["pack"] = "zstd"
                if not it.get("tid") and not it.get("incomplete"):
                    # sin param.json legible: el Title ID del nombre y el titulo si ya lo conociamos
                    tn = E.title_id(name)
                    if tn:
                        it["tid"] = tn
                        known = titles.get(tn.upper()) or {}
                        it["title"] = it.get("title") or known.get("title")
                        it["need_fw"] = it.get("need_fw") or known.get("need_fw")
                if it.get("tid"):
                    t = titles.setdefault(it["tid"].upper(), {})
                    if it.get("title"):
                        t["title"] = it["title"]
                    if it.get("need_fw"):
                        t["need_fw"] = it["need_fw"]
                items.append(it)
            elif LIB_IMAGE_RE.search(name):
                tid = E.title_id(name)
                m = mount_for(name, tid)
                if m and not tid:
                    tid = m["facts"].get("tid")
                t = titles.get((tid or "").upper(), {})
                mf = m["facts"] if m else {}
                it = {"path": path, "name": name, "kind": "image", "drive": drive,
                      "lz4": bool(LZ4_NAME_RE.search(name)) or bool(mf.get("lz4")),
                      "pack": mf.get("pack") or ("zstd" if re.search(r"(?i)(^|[-_. \[(])zstd([-_. \])]|$)", name) else ""),
                      "ext": LIB_IMAGE_RE.search(name).group(1).lower(), "size": x.get("size"),
                      "tid": tid, "title": mf.get("title") or t.get("title"),
                      "version": mf.get("version"), "need_fw": mf.get("need_fw") or t.get("need_fw"),
                      "region": mf.get("region") or "",
                      "backport": mf.get("backport") or t.get("backport"),
                      "cover": bool(mf.get("icon") or t.get("cover"))}
                if m and mf.get("icon"):
                    it["cover_path"] = m["path"]
                if m:
                    it["mounted"] = m["path"]
                if tid and it["title"]:
                    tt = titles.setdefault(tid.upper(), {})
                    tt["title"] = it["title"]
                    if it.get("need_fw"):
                        tt["need_fw"] = it["need_fw"]
                items.append(it)
        # portadas y nombres que faltan: la PS5 guarda los de cada aplicacion registrada en su menu en
        # /user/appmeta/<Title ID>/ (icon0.png y param.json). Sirve para imagenes y carpetas sin param.json.
        try:
            meta_list = E.Ftp(cfg).call(lambda fx: E.ftp_listdir(fx, "/user/appmeta"))
        except ftplib.all_errors:
            meta_list = []
        meta_ids = {n.upper() for n, v in meta_list if v["type"] == "dir"}
        # aplicaciones instaladas en la consola (PS5 y PS4) que no son copias de /data/homebrew
        have = {(it.get("tid") or "").upper() for it in items}
        try:
            user_app = {n.upper() for n, v in listdir("/user/app")}
        except ftplib.all_errors:
            user_app = set()
        # lo instalado en el SSD M.2 o en un disco de almacenamiento ampliado está en /mnt/extN/user/app
        ext_app = {}
        try:
            xbs = sorted({"/mnt/" + n for n, v in listdir("/mnt") if re.match(r"(?i)^ext\d+$", n)} |
                         {"/mnt/ext0", "/mnt/ext1"})
        except ftplib.all_errors:
            xbs = ["/mnt/ext0", "/mnt/ext1", "/mnt/ext2"]
        for xb in xbs:
            try:
                for n2, v2 in listdir(xb + "/user/app"):
                    if v2["type"] == "dir":
                        ext_app.setdefault(n2.upper(), (xb + "/user/app/" + n2, n2))
            except ftplib.all_errors:
                try:
                    for n2, v2 in E.ftp_listdir(ftp(), xb + "/user/app"):
                        if v2["type"] == "dir":
                            ext_app.setdefault(n2.upper(), (xb + "/user/app/" + n2, n2))
                except ftplib.all_errors:
                    pass
        for n, v in sorted(meta_list):
            tidu = n.upper()
            if v["type"] != "dir" or not re.match(r"^(PPSA|CUSA)\d{5}$", tidu) or tidu in have:
                continue
            mp = "/user/appmeta/" + n
            c = ents.get("installed:" + tidu)
            if not (c and not refresh and c.get("mtime") == v.get("mtime") and (c.get("facts") or {}).get("v") == 4):
                try:
                    def look(fx, mp=mp, tidu=tidu):
                        names = {k for k, _ in E.ftp_listdir(fx, mp)}
                        out = {"icon": "icon0.png" in names, "v": 4}
                        if "param.json" in names:
                            raw = F.ftp_read(fx, mp + "/param.json", 0, 512 * 1024)
                            out.update(F.param_facts(raw.decode("utf-8-sig", "replace")))
                            out["need_fw"] = out.get("fw_param")
                        elif "param.sfo" in names:
                            out.update(F.sfo_facts(F.ftp_read(fx, mp + "/param.sfo", 0, 256 * 1024)))
                        return out
                    facts = E.Ftp(cfg).call(look)
                except ftplib.all_errors:
                    continue
                c = ents["installed:" + tidu] = {"mtime": v.get("mtime"), "facts": facts}
            mf = c["facts"]
            if mf.get("extra"):
                continue
            if mf.get("title"):
                titles.setdefault(tidu, {})["title"] = mf["title"]
            ps4 = tidu.startswith("CUSA")
            # si está en el SSD M.2 o en un disco ampliado, esa es la de verdad: en /user/app queda solo un resto pequeño
            if tidu in ext_app:
                ipath, idrive = ext_app[tidu][0], "Ampliado (M.2/USB)"
            elif tidu in user_app:
                ipath, idrive = "/user/app/" + n, "Interno"
            else:
                ipath, idrive = mp, "Interno"
            items.append({"path": ipath, "name": n, "kind": "installed",
                          "platform": "PS4" if ps4 else "PS5", "drive": idrive, "tid": tidu,
                          "title": mf.get("title"), "version": mf.get("version"), "need_fw": mf.get("need_fw"),
                          "cover": bool(mf.get("icon")), "cover_path": mp if mf.get("icon") else None,
                          "size": (ents.get(ipath) or ents.get("/user/app/" + n) or {}).get("size")})
        need = [it for it in items if it.get("tid") and not it.get("incomplete") and it["kind"] != "installed"
                and (not it.get("cover") or not it.get("title"))]
        if need:
            for it in need:
                tidu = it["tid"].upper()
                if tidu not in meta_ids:
                    continue
                mp = "/user/appmeta/" + tidu
                c = ents.get("appmeta:" + tidu)
                if not (c and (c.get("facts") or {}).get("v") == 4 and not refresh):
                    try:
                        def look(fx, mp=mp):
                            names = {n for n, _ in E.ftp_listdir(fx, mp)}
                            out = {"icon": "icon0.png" in names, "v": 4}
                            if "param.json" in names:
                                raw = F.ftp_read(fx, mp + "/param.json", 0, 512 * 1024)
                                out.update(F.param_facts(raw.decode("utf-8-sig", "replace")))
                            return out
                        facts = E.Ftp(cfg).call(look)
                    except ftplib.all_errors:
                        continue
                    c = ents["appmeta:" + tidu] = {"facts": facts}
                mf = c["facts"]
                if mf.get("icon") and not it.get("cover"):
                    it["cover"] = True
                    it["cover_path"] = mp
                if mf.get("title") and not it.get("title"):
                    it["title"] = mf["title"]
                    titles.setdefault(tidu, {})["title"] = mf["title"]
                if mf.get("version") and not it.get("version"):
                    it["version"] = mf["version"]
                # el firmware que pide su param.json (dentro de una imagen no se puede mirar el eboot.bin)
                fwp = mf.get("need_fw") or mf.get("fw_param")
                if fwp and not it.get("need_fw"):
                    it["need_fw"] = fwp
                    it["fw_from_param"] = True
        # tamano de las carpetas (rapido con BFpilot; por FTP seria muy lento)
        if alive:
            todo = [it for it in items if (it["kind"] == "folder" or (it["kind"] == "installed" and re.match(r"^(/mnt/ext\d)?/user/app/", it["path"])))
                    and it.get("size") is None]
            for k, it in enumerate(todo):
                if LIB_CANCEL.is_set():
                    raise E.Cancelled()
                with LOCK:
                    LIB.update(current="Calculando tamaños %d de %d" % (k + 1, len(todo)))
                sz = bf.du(it["path"], timeout=120)
                if sz is not None:
                    it["size"] = sz
                    ents.setdefault(it["path"], {})["size"] = sz
        # quitar de la cache lo que ya no esta
        seen = {it["path"] for it in items} | {"mount:" + m["path"] for m in mounts} | \
            {"appmeta:" + it["tid"].upper() for it in items if it.get("tid")} | \
            {"installed:" + it["tid"].upper() for it in items if it.get("tid")}
        for p in list(ents):
            if p not in seen:
                ents.pop(p, None)
        lib_save(cache)
    finally:
        try:
            conn["f"].quit()
        except Exception:
            pass
    # repetidos: mismo Title ID en dos sitios
    by = {}
    for it in items:
        if it.get("tid") and not it.get("extra"):
            by.setdefault(it["tid"].upper(), []).append(it)
    for lst in by.values():
        if len(lst) > 1:
            for it in lst:
                it["dup"] = [o["path"] for o in lst if o is not it]
    items.sort(key=lambda it: ((it.get("title") or it["name"]).lower(), it["path"]))
    return {"items": items, "bfpilot": alive, "t": time.time(), "mounts": len(mounts)}


def library_start(refresh=False):
    with LOCK:
        if LIB["busy"]:
            return
        LIB.update(busy=True, done=0, total=0, current="", error="")
    LIB_CANCEL.clear()

    def run():
        try:
            res = _timed("library.scan", library_scan, refresh)
            with LOCK:
                LIB["items"] = res
                LIB["t"] = res["t"]
        except E.Cancelled:
            with LOCK:
                LIB["error"] = "Cancelado"
        except Exception as e:
            if not isinstance(e, E.ConsoleDown):
                traceback.print_exc()
            with LOCK:
                LIB["error"] = conn_error_text(e)
        finally:
            with LOCK:
                LIB["busy"] = False
    threading.Thread(target=run, daemon=True).start()


def cover_png(path=None, tid=None, pic=False):
    cfg = cfg_snapshot()
    console = (cfg.get("ps5_ip"), cfg.get("ftp_port"), cfg.get("ftp_user"))
    return _shared(("cover", console, path, tid, pic), _cover_png, cfg, console, path, tid, pic)


_COVER_JOBS = {}
_COVER_JOBS_LOCK = threading.Lock()
_COVER_POOL = []


def cover_png_wait(path=None, tid=None, pic=False, wait=2.0):
    """Como cover_png, pero sin dejar la conexión del navegador esperando más de «wait» segundos: si la consola
    tarda, la portada se sigue leyendo por detrás y devuelve ART_PENDING para que el navegador la pida otra vez."""
    key = (path, tid, pic)
    with _COVER_JOBS_LOCK:
        fut = _COVER_JOBS.get(key)
        if fut is None:
            if not _COVER_POOL:
                from concurrent.futures import ThreadPoolExecutor
                _COVER_POOL.append(ThreadPoolExecutor(4, thread_name_prefix="portada"))

            def run():
                try:
                    return cover_png(path, tid, pic)
                finally:
                    with _COVER_JOBS_LOCK:
                        _COVER_JOBS.pop(key, None)
            fut = _COVER_JOBS[key] = _COVER_POOL[0].submit(run)
    try:
        return fut.result(timeout=wait)
    except Exception as e:
        from concurrent.futures import TimeoutError as _FTimeout
        return ART_PENDING if isinstance(e, _FTimeout) else None


_COVER_INDEX_LOCK = threading.Lock()
_COVER_INDEX = (None, {})


def _cover_entry(group, key):
    global _COVER_INDEX
    try:
        stat = os.stat(LIB_FILE)
    except OSError:
        return {}
    version = (LIB_FILE, stat.st_mtime_ns, stat.st_size, stat.st_ino)
    with _COVER_INDEX_LOCK:
        if _COVER_INDEX[0] != version:
            _COVER_INDEX = (version, lib_load())
        return _COVER_INDEX[1].get(group, {}).get(key) or {}


def _cover_png(cfg, console, path=None, tid=None, pic=False):
    """Bytes de la portada (icon0.png) de una aplicacion de la consola, guardada en cache. Con pic, su imagen de
    fondo (pic0.png, la que sale detras en el menu de la PS5)."""
    import hashlib
    if tid:
        t = _cover_entry("titles", tid.upper())
        fn = t.get("cover")
        if fn:
            fp = os.path.join(COVER_DIR, os.path.basename(fn))
            if os.path.isfile(fp):
                with open(fp, "rb") as fh:
                    return fh.read()
        return None
    path = fm_clean(path)
    if not (path.startswith("/data/") or path.startswith("/mnt/") or path.startswith("/user/appmeta/")):
        return None
    c = _cover_entry("entries", path)
    key = hashlib.sha1(("%s|%s" % (path, c.get("mtime"))).encode("utf-8")).hexdigest()[:20]   # la de siempre: no tirar la caché
    fp = os.path.join(COVER_DIR, key + ("_pic0" if pic else "") + ".png")
    if os.path.isfile(fp):
        if _TIMING: print("PS5D_TIMING cover.cache.hit")
        with open(fp, "rb") as fh:
            return fh.read()
    if _TIMING: print("PS5D_TIMING cover.cache.miss")
    name = "pic0.png" if pic else "icon0.png"
    icon = path + ("/" + name if path.startswith("/user/appmeta/") else "/sce_sys/" + name)
    _timed("cover.slot.wait", _COVER_SLOTS.acquire)
    try:
        data = _timed("cover.ftp", E.Ftp(cfg).call, lambda f: F.ftp_read(f, icon, 0, 16 * 1024 * 1024))
    finally:
        _COVER_SLOTS.release()
    if not data.startswith(b"\x89PNG"):
        return None
    os.makedirs(COVER_DIR, exist_ok=True)
    with open(fp + ".tmp", "wb") as fo:
        fo.write(data)
    os.replace(fp + ".tmp", fp)
    return data


# ---------------------------------------------------------------------------
# Programar la cola, no dormir el PC y apagar/suspender al terminar
# ---------------------------------------------------------------------------

SCHED = {"start": 0, "after": "none", "seen_busy": False, "countdown": 0}


def sched_state():
    with LOCK:
        return {"start": SCHED["start"], "after": SCHED["after"], "countdown": SCHED["countdown"]}


def sched_save():
    with LOCK:
        SETTINGS["sched"] = {"start": SCHED["start"], "after": SCHED["after"]}
    save_settings()


def sched_set(b):
    with WAKE:
        if "start" in b:
            v = str(b.get("start") or "").strip()
            if not v:
                SCHED["start"] = 0
            else:
                m = re.match(r"^(\d{1,2}):(\d{2})$", v)
                if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
                    raise E.PipeError("Hora no valida (usa HH:MM)")
                lt = time.localtime()
                t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, int(m.group(1)), int(m.group(2)), 0, 0, 0, -1))
                if t <= time.time():
                    t += 86400
                SCHED["start"] = t
        if "after" in b:
            a = b.get("after")
            SCHED["after"] = a if a in ("sleep", "shutdown") else "none"
            SCHED["countdown"] = 0
            SCHED["seen_busy"] = False
        if b.get("cancel_countdown"):
            SCHED.update(after="none", countdown=0, seen_busy=False)
        if b.get("now"):
            SCHED["start"] = 0
        WAKE.notify_all()
    sched_save()
    return sched_state()


# ---------------------------------------------------------------------------
# Copia de seguridad de la consola en el PC (partidas, configuracion y base de datos de aplicaciones)
# ---------------------------------------------------------------------------

BK = {"busy": False, "what": "", "done": 0, "total": 0, "files": 0, "current": "", "error": "", "last": "", "t": 0}
BK_CANCEL = threading.Event()
BK_CONFIG_DIRS = ["/data/shadowmount", "/data/shadowmountplus", "/data/pldmgr", "/data/etaHEN", "/data/GameUpdater",
                  "/data/ps5_autoloader", "/data/kstuff", "/data/overlay", "/data/SMPlusGui", "/data/tailscale"]
BK_APPDB = ["/system_data/priv/mms/app.db", "/system_data/priv/mms/appinfo.db", "/system_data/priv/mms/addcont.db"]
BK_SAVE_DIRS = ("savedata_prospero", "savedata")
BK_MAX_FILE = 200 * 1024 * 1024       # en la configuracion no se copian archivos enormes


def backup_dir(cfg=None):
    d = ((cfg or cfg_snapshot()).get("backup_dir") or "").strip().strip('"')
    if not d and PHONE:
        docs = phone_shared("Documents")
        if docs:
            return os.path.join(docs, "PS5 Directo", "Copias")
    return d or os.path.join(os.path.expanduser("~"), "Documents", "PS5 Directo", "Copias")


def _ftp_walk_sizes(f, root, out, cancel, limit=None, skip=()):
    """[(ruta, tamano)] de todos los archivos bajo root (vacio si no existe). Si se corta la conexión, da error: una
    lista a medias daría una copia de seguridad incompleta que parece buena."""
    try:
        listing = E.ftp_listdir(f, root)
    except ftplib.error_perm:
        return out
    for n, v in listing:
        if cancel.is_set():
            raise E.Cancelled()
        p = root.rstrip("/") + "/" + n
        if v["type"] == "dir":
            if n not in skip:
                _ftp_walk_sizes(f, p, out, cancel, limit, skip)
        elif v["type"] == "file" and (limit is None or (v.get("size") or 0) <= limit):
            out.append((p, v.get("size") or 0))
    return out


def _save_roots(f):
    """Carpetas de partidas de cada usuario de la consola."""
    roots = []
    try:
        users = [n for n, v in E.ftp_listdir(f, "/user/home") if v["type"] == "dir"]
    except ftplib.error_perm:
        return roots
    for u in users:
        try:
            sub = {n for n, v in E.ftp_listdir(f, "/user/home/" + u) if v["type"] == "dir"}
        except ftplib.error_perm:
            continue
        for d in BK_SAVE_DIRS:
            if d in sub:
                roots.append("/user/home/%s/%s" % (u, d))
    return roots


# Partidas de los emuladores que corren en la PS5 (son archivos normales, no partidas de PS5). Donde guarda cada uno,
# segun su codigo (lo mismo que mira PS5Upload): carpetas de datos por orden, la primera que exista.
_USB = range(8)
EMU_SAVES = [
    {"id": "PPSA99249", "name": "Crux2 (PS2)", "subs": ["memcards", "sstates"],
     "outside": ["/data/crux2"] + ["/mnt/usb%d/crux2-data" % i for i in _USB], "in_use": "",
     "installed": ["/data/homebrew/PPSA99249", "/user/app/PPSA99249", "/mnt/ext0/homebrew/PPSA99249",
                   "/mnt/ext1/homebrew/PPSA99249", "/mnt/usb0/homebrew/PPSA99249", "/mnt/usb1/homebrew/PPSA99249"]},
    {"id": "PPSA99203", "name": "PS5SX2 (PS2)", "subs": ["memcards", "savestates"], "loose": (".ps2", ".p2s"),
     "outside": ["/data/PCSX2"], "in_use": "", "installed": []},
    {"id": "PPSA99248", "name": "PSSwanStation (PS1)", "subs": ["data/saves", "data/states"],
     "outside": ["/data/psswanstation"] + ["/mnt/usb%d/PSSwanStation" % i for i in _USB], "in_use": "data",
     "installed": ["/data/homebrew/PPSA99248", "/user/app/PPSA99248", "/mnt/ext0/homebrew/PPSA99248",
                   "/mnt/ext1/homebrew/PPSA99248", "/mnt/usb0/homebrew/PPSA99248", "/mnt/usb1/homebrew/PPSA99248"]},
    {"id": "PPSA99008", "name": "ProsperoEden (Switch)",
     "root": "/data/prosperoeden/user/nand/user/save/0000000000000000", "also": ["PPSA99016"]},
]


def _emu_save(tid, name, folder, subs):
    return {"id": tid, "name": name, "subs": subs, "outside": [folder], "in_use": "", "installed": []}


EMU_SAVES += [
    _emu_save("PPSA97510", "PSXS5 (PS1)", "/data/PSXS5", ["memcards", "states", "saves", "profiles"]),
    _emu_save("PPSA99764", "Porpoise (GameCube / Wii)", "/data/porpoise", ["GC", "Wii/title", "StateSaves", "saves"]),
    _emu_save("PPSA99064", "Mupen64Plus (N64)", "/data/mupen64plus", ["save", "saves", "states"]),
    _emu_save("PPSA99922", "Snes9x (SNES)", "/data/snes9x", ["saves", "sram", "states"]),
    _emu_save("PPSA99921", "Genesis Plus GX (Sega)", "/data/genplus", ["saves", "states"]),
    _emu_save("PPSA99924", "FBNeo (arcade)", "/data/fbneo", ["saves", "states"]),
    _emu_save("PPSA99925", "Beetle PCE (PC Engine)", "/data/pce", ["saves", "states"]),
    _emu_save("PPSA99247", "PSFlycast (Dreamcast)", "/data/homebrew/PPSA99247", ["vmu"]),
    _emu_save("PPSA99169", "RetroArch", "/data/homebrew/PPSA99169", ["savefiles", "savestates"]),
    _emu_save("PPSA68091", "Ruffle (Flash)", "/data/ruffle", ["saves"]),
]
EMU_NAMES = {e["id"]: e["name"] for e in EMU_SAVES}


def _ftp_isdir(f, p, strict=False):
    """strict: si se corta la conexión, error (en vez de decir que no existe)."""
    try:
        E.ftp_listdir(f, p)
        return True
    except (ftplib.error_perm if strict else ftplib.all_errors):
        return False


def emu_save_files(f, cancel):
    """[(id del emulador, ruta, tamano)] de las partidas de los emuladores que haya en la consola."""
    out = []
    for e in EMU_SAVES:
        if e.get("root"):
            out += [(e["id"], p, sz) for p, sz in _ftp_walk_sizes(f, e["root"], [], cancel)]
            continue
        base = None
        for d in e["outside"]:
            if _ftp_isdir(f, d, True) and (not e["in_use"] or _ftp_isdir(f, d + "/" + e["in_use"], True)):
                base = d
                break
        if base is None:
            base = next((d for d in e["installed"] if _ftp_isdir(f, d, True)), None)
        if base is None:
            continue
        found = False
        for sub in e["subs"]:
            got = _ftp_walk_sizes(f, base + "/" + sub, [], cancel)
            found |= bool(got)
            out += [(e["id"], p, sz) for p, sz in got]
        if not found and e.get("loose"):
            # PS5SX2 de la tienda: las tarjetas (.ps2) y los estados (.p2s) sueltos; nunca su BIOS ni sus juegos
            try:
                for n, v in E.ftp_listdir(f, base):
                    if v["type"] == "file" and n.lower().endswith(e["loose"]):
                        out.append((e["id"], base + "/" + n, v.get("size") or 0))
            except ftplib.error_perm:
                pass
    return out


def open_titles(max_age=12 * 3600):
    """Titulos que segun el registro de ShadowMountPlus siguen abiertos (arrancados hace menos de max_age)."""
    try:
        with PLAYED_LOCK:
            d = played_load()
        now = time.time()
        return {t for t, ts in (d.get("open") or {}).items() if ts and now - ts < max_age}
    except Exception:
        return set()


def backup_run(sections=None, label="copia", tids=None, allow_empty=False):
    """Hace la copia en un .zip con fecha. sections: saves, config, appdb, list. Devuelve su ruta, o None si falla."""
    import zipfile
    cfg = cfg_snapshot()
    if sections is None:
        sections = [k for k in ("saves", "emu", "config", "appdb") if cfg.get("backup_" + k, True)] + ["list"]
    BK_CANCEL.clear()
    with LOCK:
        BK.update(busy=True, what="backup", done=0, total=0, files=0, current="Buscando qué copiar…", error="")
    out_dir = backup_dir(cfg)
    os.makedirs(out_dir, exist_ok=True)
    name = "PS5-%s-%s.zip" % (label, time.strftime("%Y-%m-%d_%H%M"))
    final = os.path.join(out_dir, name)
    tmp = final + ".part"
    try:
        f = E.Ftp(cfg).connect()
        try:
            todo = []      # (seccion, ruta, tamano)
            if "saves" in sections:
                want = {t.upper() for t in (tids or [])}
                for r in _save_roots(f):
                    if not want:
                        todo += [("saves", p, s) for p, s in _ftp_walk_sizes(f, r, [], BK_CANCEL)]
                        continue
                    try:
                        subs = [n for n, v in E.ftp_listdir(f, r) if v["type"] == "dir" and n.upper()[:9] in want]
                    except ftplib.error_perm:
                        subs = []
                    for n in subs:
                        todo += [("saves", p, s) for p, s in _ftp_walk_sizes(f, r + "/" + n, [], BK_CANCEL)]
                if want and not todo:
                    raise E.PipeError("No encuentro partidas de %s en la consola (¿no lo has jugado todavía?)"
                                      % ", ".join(sorted(want)))
            if "emu" in sections and not tids:
                emu_files = emu_save_files(f, BK_CANCEL)
                todo += [("emu", p, sz) for _, p, sz in emu_files]
                emu_of = {p: i for i, p, _ in emu_files}
            else:
                emu_of = {}
            if "config" in sections:
                for r in BK_CONFIG_DIRS:
                    todo += [("config", p, s) for p, s in _ftp_walk_sizes(f, r, [], BK_CANCEL, BK_MAX_FILE)]
            if "appdb" in sections:
                for p in BK_APPDB:
                    try:
                        sz = f.size(p)
                        todo.append(("appdb", p, sz or 0))
                    except ftplib.error_perm:
                        pass
            if not todo and not allow_empty and set(sections) != {"list"}:
                # una copia vacía no sirve y, al guardarse solo las últimas, acabaría echando a las buenas
                raise E.PipeError("No he encontrado nada que copiar en la consola. Mira que el FTP que tienes cargado "
                                  "deje leer /user (ftpsrv lo hace) y vuelve a probar.")
            with LOCK:
                BK.update(total=sum(x[2] for x in todo), files=len(todo))
            manifest = {"app": "PS5 Directo", "version": VERSION, "date": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "ps5_ip": cfg.get("ps5_ip"), "console_fw": cfg.get("console_fw"), "sections": sections,
                        "files": []}
            done = 0
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
                for sec, p, sz in todo:
                    if BK_CANCEL.is_set():
                        raise E.Cancelled()
                    with LOCK:
                        BK["current"] = p
                    arc = "consola" + p
                    try:
                        with z.open(zipfile.ZipInfo(arc, time.localtime()[:6]), "w", force_zip64=True) as dst:
                            f.retrbinary("RETR " + p, dst.write, 1024 * 1024)
                        manifest["files"].append(dict({"section": sec, "path": p, "size": sz},
                                                      **({"emu": emu_of[p]} if p in emu_of else {})))
                    except ftplib.all_errors as e:
                        manifest.setdefault("skipped", []).append({"path": p, "error": str(e)[:200]})
                        try:
                            f.close()
                        except Exception:
                            pass
                        f = E.Ftp(cfg).connect()
                    done += sz
                    with LOCK:
                        BK["done"] = done
                if "list" in sections:
                    items = (lib_load().get("entries") or {})
                    titles = lib_load().get("titles") or {}
                    z.writestr("lista_de_la_consola.json", json.dumps(
                        {"titles": titles, "paths": sorted(k for k in items if not k.startswith(("mount:", "appmeta:")))},
                        ensure_ascii=False, indent=1))
                z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
        finally:
            try:
                f.quit()
            except Exception:
                pass
        skipped = manifest.get("skipped") or []
        if todo and not manifest["files"]:
            raise E.PipeError("La consola no ha dejado leer ningún archivo (%s)" % skipped[0]["error"])
        os.replace(tmp, final)
        keep = int(cfg.get("backup_keep") or 10)
        pre = sorted(x for x in os.listdir(out_dir) if x.startswith("PS5-antes-de-restaurar-") and x.endswith(".zip"))
        olds = sorted(x for x in os.listdir(out_dir) if x.startswith("PS5-copia-") and x.endswith(".zip"))
        for x in (olds[:-keep] if keep > 0 else []) + pre[:-5]:
            try:
                os.remove(os.path.join(out_dir, x))
            except OSError:
                pass
        with LOCK:
            SETTINGS["backup_last"] = time.time()
            BK.update(last=final)
        save_settings()
        nf = len(manifest["files"])
        if skipped:
            notify("warn", "Copia de seguridad hecha, pero faltan %d archivos" % len(skipped),
                   "La consola no los ha dejado leer (el primero: %s). El resto, %d archivos, en %s"
                   % (skipped[0]["path"], nf, final), {"tab": "Backup"})
        else:
            notify("ok", "Copia de seguridad hecha", "%d archivos (%s) en %s" % (nf, human(done), final), {"tab": "Backup"})
        return final
    except E.Cancelled:
        with LOCK:
            BK["error"] = "Cancelada"
    except Exception as e:
        traceback.print_exc()
        with LOCK:
            BK["error"] = conn_error_text(e)
        notify("err", "No se pudo hacer la copia de seguridad", str(e),
               key="bk:%s:%s" % (time.strftime("%Y-%m-%d"), str(e)[:60]) if label == "copia" else None)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        with LOCK:
            BK.update(busy=False, current="", t=time.time())
    return None


def backup_list():
    d = backup_dir()
    out = []
    if os.path.isdir(d):
        import zipfile
        for x in sorted(os.listdir(d), key=lambda n: os.path.getmtime(os.path.join(d, n)), reverse=True):
            if not x.endswith(".zip") or not x.startswith("PS5-"):
                continue
            fp = os.path.join(d, x)
            info = {"name": x, "path": fp, "size": os.path.getsize(fp), "t": os.path.getmtime(fp), "saves": [],
                    "names": {}}
            try:
                with zipfile.ZipFile(fp) as z:
                    m = json.loads(z.read("manifest.json"))
                    info["sections"] = m.get("sections")
                    ids = set()
                    for it in m.get("files") or []:
                        if it.get("section") == "saves":
                            parts = it["path"].split("/")
                            if len(parts) > 5:
                                ids.add(parts[5])
                    info["saves"] = sorted(ids)
                    info["emus"] = sorted({it.get("emu") for it in m.get("files") or [] if it.get("emu")})
                    info["emu_names"] = {i: EMU_NAMES.get(i, i) for i in info["emus"]}
                    titles = lib_load().get("titles") or {}
                    info["names"] = {i: (titles.get(i.upper()) or {}).get("title") for i in ids}
                    info["files"] = len(m.get("files") or [])
            except Exception as e:
                info["error"] = str(e)
            out.append(info)
    return out


def backup_restore(path, ids, emus=None):
    """Vuelve a poner en la consola las partidas elegidas de una copia (antes guarda las de ahora)."""
    import zipfile
    cfg = cfg_snapshot()
    emus = set(emus or [])
    busy_emu = [EMU_NAMES.get(i, i) for i in emus if i in open_titles() or
                any(a in open_titles() for e in EMU_SAVES if e["id"] == i for a in e.get("also", []))]
    if busy_emu:
        with LOCK:
            BK["error"] = ("Cierra %s en la consola antes de restaurar sus partidas (si ya está cerrado, espera un "
                           "par de minutos y vuelve a probar)." % ", ".join(busy_emu))
        return
    path = os.path.abspath(path)
    if not path.startswith(os.path.abspath(backup_dir(cfg))) or not os.path.isfile(path):
        raise E.PipeError("Esa copia no está en la carpeta de copias")
    ids = set(ids or [])
    with LOCK:
        BK.update(busy=True, what="restore", done=0, total=0, files=0, current="Guardando antes las partidas de ahora…",
                  error="")
    BK_CANCEL.clear()
    try:
        if not backup_run(["saves", "emu"] if emus else ["saves"], "antes-de-restaurar", allow_empty=True):
            if BK_CANCEL.is_set():
                raise E.Cancelled()
            raise E.PipeError("No he podido guardar antes las partidas que tienes ahora (%s), así que no restauro nada."
                              % (BK.get("error") or "error desconocido"))
        with LOCK:
            BK.update(busy=True, what="restore", current="Restaurando…", error="")
        with zipfile.ZipFile(path) as z:
            m = json.loads(z.read("manifest.json"))
            files = [it for it in m.get("files") or [] if it.get("section") == "saves" and ids != ["-"]
                     and (not ids or (len(it["path"].split("/")) > 5 and it["path"].split("/")[5] in ids))]
            files += [it for it in m.get("files") or [] if it.get("section") == "emu" and it.get("emu") in emus]
            # lo que dice el manifest viene de un archivo: solo se aceptan partidas (/user/home/...) y emuladores (/data/...)
            for it in files:
                q = str(it.get("path") or "")
                parts = q.split("/")
                if ".." in parts or not (re.match(r"^/user/home/[^/]+/[^/]+/.+", q) or re.match(r"^/data/.+", q)):
                    raise E.PipeError("Esta copia tiene una ruta que no es de partidas (%s): no restauro nada." % q)
            # una partida no se cambia con su título abierto (se podría estropear)
            opened = set(open_titles())
            busy_t = sorted({it["path"].split("/")[5] for it in files if it.get("section") != "emu"
                             and len(it["path"].split("/")) > 5 and it["path"].split("/")[5] in opened})
            if busy_t:
                raise E.PipeError("Cierra %s en la consola antes de restaurar sus partidas." % ", ".join(busy_t))
            with LOCK:
                BK.update(total=sum(it.get("size") or 0 for it in files), files=len(files))
            f = E.Ftp(cfg).connect()
            done = 0
            try:
                for it in files:
                    if BK_CANCEL.is_set():
                        raise E.Cancelled()
                    p = it["path"]
                    if it.get("section") != "emu":
                        user_dir = "/".join(p.split("/")[:4])
                        try:
                            E.ftp_listdir(f, user_dir)
                        except ftplib.all_errors:
                            raise E.PipeError("En la consola no existe %s: esta copia es de otro usuario o de otra "
                                              "consola" % user_dir)
                    with LOCK:
                        BK["current"] = p
                    E.Ftp.mkdirs(f, posixpath.dirname(p))
                    # con otro nombre, se comprueba que ha llegado entero y se cambia: si se corta, la partida de
                    # antes sigue entera (nunca queda una a medias)
                    part = p + ".ps5d-nuevo"
                    with z.open("consola" + p) as src:
                        f.storbinary("STOR " + part, src, 1024 * 1024)
                    want = z.getinfo("consola" + p).file_size
                    try:
                        got = int(f.sendcmd("SIZE " + part).split()[-1])
                    except (ftplib.all_errors, ValueError):
                        got = want
                    if got != want:
                        try:
                            f.delete(part)
                        except ftplib.all_errors:
                            pass
                        raise E.PipeError("%s no ha llegado entero a la consola: lo dejo como estaba." % p)
                    f.sendcmd("RNFR " + part)
                    f.sendcmd("RNTO " + p)
                    done += it.get("size") or 0
                    with LOCK:
                        BK["done"] = done
            finally:
                try:
                    f.quit()
                except Exception:
                    pass
        notify("ok", "Partidas restauradas", "%d archivos desde %s" % (len(files), os.path.basename(path)),
               {"tab": "Backup"})
    except E.Cancelled:
        with LOCK:
            BK["error"] = "Cancelado"
    except Exception as e:
        with LOCK:
            BK["error"] = conn_error_text(e)
        notify("err", "No se pudieron restaurar las partidas", str(e))
    finally:
        with LOCK:
            BK.update(busy=False, current="", t=time.time())


def send_now(job):
    """«Enviar ahora»: pasa delante de todo; lo que se esta enviando se pausa y sigue solo al acabar este.
    Llamar con WAKE cogido."""
    JOBS.remove(job)
    first = next((i for i, x in enumerate(JOBS) if x["status"] in ("pendiente", "pausado")), len(JOBS))
    JOBS.insert(first, job)
    if job["status"] == "pausado":
        job["status"] = "pendiente"
        job["phase"] = "En cola"
        CANCELS.setdefault(job["id"], threading.Event()).clear()
    for x in JOBS:
        if x is not job and x["status"] in ("comprobando", "enviando", "convirtiendo"):
            x["_pause"] = True
            x["resume_after"] = job["id"]
            CANCELS.setdefault(x["id"], threading.Event()).set()
            jlog(x, "En pausa para enviar antes otra cosa: sigue sola cuando termine")
    WAKE.notify_all()


def resume_after_now():
    """Lo que se pauso por «Enviar ahora» sigue solo cuando ha terminado lo que se paso delante."""
    with WAKE:
        for x in JOBS:
            ra = x.get("resume_after")
            if not ra:
                continue
            other = find(ra)
            if other and other["status"] not in ("hecho", "error", "cancelado"):
                continue
            x.pop("resume_after", None)
            if x["status"] == "pausado":
                CANCELS.setdefault(x["id"], threading.Event()).clear()
                x["error"] = ""
                x["status"] = "pendiente"
                x["phase"] = "En cola"
                jlog(x, "Sigo donde lo dejé")
                WAKE.notify_all()


# ---------------------------------------------------------------------------
# Rutinas: «cuando pase esto, haz esto». Unen lo que PS5 Directo ya sabe hacer (encender, reposo, payloads, copia,
# capturas, AMPR, avisos) para que la consola se cuide sola. Cada rutina: un disparador y una lista de pasos.
# ---------------------------------------------------------------------------
RT = {"lock": threading.Lock(), "running": "", "log": [], "prev": {}, "ddp": None, "ddp_t": 0.0, "qw_t": 0.0, "hot": {}}
RT_WHEN = ("time", "queue_done", "queue_wait", "console_on", "console_rest", "temp_over", "job_error")
RT_DO = ("wake", "standby", "restore", "payloads", "resume", "backup", "shots", "ampr", "notify", "ps5_toast", "wait")


def rt_list():
    with LOCK:
        return [dict(r) for r in SETTINGS.get("routines") or [] if isinstance(r, dict)]


def rt_clean(b):
    """Valida una rutina que llega de la interfaz."""
    w = b.get("when") if isinstance(b.get("when"), dict) else {}
    typ = w.get("type")
    if typ not in RT_WHEN:
        raise E.PipeError("Elige cuándo se lanza la rutina")
    when = {"type": typ}
    if typ == "time":
        m = re.match(r"^(\d{1,2}):(\d{2})$", str(w.get("at") or ""))
        if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
            raise E.PipeError("Hora no valida (usa HH:MM)")
        when["at"] = "%02d:%s" % (int(m.group(1)), m.group(2))
        days = [int(d) for d in w.get("days") or [] if str(d).isdigit() and 0 <= int(d) <= 6]
        if days and len(set(days)) < 7:
            when["days"] = sorted(set(days))
    if typ == "temp_over":
        try:
            when["temp"] = max(50, min(100, int(w.get("temp") or 85)))
        except (TypeError, ValueError):
            when["temp"] = 85
    steps = []
    for st in b.get("steps") or []:
        if not isinstance(st, dict) or st.get("do") not in RT_DO:
            continue
        x = {"do": st["do"]}
        if st["do"] in ("notify", "ps5_toast"):
            x["text"] = str(st.get("text") or "").strip()[:120]
        if st["do"] == "wait":
            try:
                x["min"] = max(1, min(120, int(st.get("min") or 5)))
            except (TypeError, ValueError):
                x["min"] = 5
        steps.append(x)
    if not steps:
        raise E.PipeError("Añade al menos un paso a la rutina")
    return {"id": re.sub(r"[^a-z0-9]", "", str(b.get("id") or ""))[:12] or secrets.token_hex(4),
            "name": str(b.get("name") or "").strip()[:60] or "Rutina", "tpl": str(b.get("tpl") or "")[:20],
            "on": bool(b.get("on", True)), "when": when, "steps": steps[:10]}


def rt_save(b):
    r = rt_clean(b)
    with LOCK:
        lst = [x for x in SETTINGS.get("routines") or [] if isinstance(x, dict)]
        old = next((x for x in lst if x.get("id") == r["id"]), None)
        if old:
            r["last"] = old.get("last")
            lst[lst.index(old)] = r
        else:
            if len(lst) >= 20:
                raise E.PipeError("Ya tienes 20 rutinas: borra alguna antes de añadir otra")
            lst.append(r)
        SETTINGS["routines"] = lst
    save_settings()
    return rt_state()


def rt_patch(rid, **kw):
    with LOCK:
        for x in SETTINGS.get("routines") or []:
            if isinstance(x, dict) and x.get("id") == rid:
                x.update(kw)
    save_settings()


def rt_del(rid):
    with LOCK:
        SETTINGS["routines"] = [x for x in SETTINGS.get("routines") or [] if isinstance(x, dict) and x.get("id") != rid]
    save_settings()
    return rt_state()


def rt_state():
    w = SETTINGS.get("rp_wake") or {}
    return {"items": rt_list(), "log": list(RT["log"][:25]), "running": RT["running"], "wake_ready": bool(w.get("cred")),
            "console": RT["ddp"] or "", "phone": PHONE}


def _rt_log(r, ok, msg):
    e = {"t": time.time(), "id": r["id"], "name": r["name"], "ok": ok, "msg": msg[:300]}
    RT["log"].insert(0, e)
    del RT["log"][40:]
    rt_patch(r["id"], last={"t": e["t"], "ok": ok, "msg": e["msg"]})


class _RtSkip(Exception):
    pass


def _rt_wait_ftp(secs):
    cfg = cfg_snapshot()
    t0 = time.time()
    while time.time() - t0 < secs:
        if _svc_ok("ftpsrv", cfg)[0]:
            return True
        time.sleep(5)
    return False


def _rt_step(st, ctx):
    """Hace un paso. Devuelve el texto de lo hecho; _RtSkip si no tocaba; PipeError si falla."""
    do = st["do"]
    ip = SETTINGS.get("ps5_ip") or ""
    if do == "wake":
        info = ps5_ddp(ip) if ip else None
        if info and info.get("state") == "on":
            return "la consola ya estaba encendida"
        try:
            ps5_wake(wait=60)
        except E.PipeError as e:
            if str(e) == "noreg":
                raise E.PipeError("falta preparar el encendido una vez (Sistema › Encender y apagar)")
            raise
        ctx["woke"] = True
        return "consola encendida"
    if do in ("standby", "restore"):
        if do == "restore" and not ctx.get("woke"):
            raise _RtSkip("la consola ya estaba encendida antes: la dejo como estaba")
        if busy() or power_busy():
            raise _RtSkip("hay trabajos en marcha: no la pongo en reposo")
        try:
            played_poll()
        except Exception:
            pass
        if open_titles(6 * 3600):
            raise _RtSkip("hay algo abierto en la consola: no la pongo en reposo")
        ps5_power("standby")
        return "consola en reposo"
    if do == "payloads":
        if not _rt_wait_ftp(5):
            console_auto(0)
            if not _rt_wait_ftp(120 if ctx.get("woke") else 40):
                raise E.PipeError("la consola no tiene el FTP en marcha (¿está hecho el jailbreak y abierto Payload Manager?)")
        return "payloads en marcha"
    if do == "resume":
        auto_resume()
        with WAKE:
            WAKE.notify_all()
        return "cola reanudada"
    if do == "backup":
        if BK["busy"]:
            raise _RtSkip("ya hay una copia en marcha")
        backup_run(label="rutina")
        if BK.get("error"):
            raise E.PipeError("la copia ha fallado: %s" % BK["error"])
        return "copia de seguridad hecha"
    if do == "shots":
        shots_sync()
        return "capturas bajadas"
    if do == "ampr":
        ampr_auto_console()
        return "AMPR revisado"
    if do == "notify":
        notify("info", st.get("text") or ctx["name"], "Rutina «%s»" % ctx["name"], key=None)
        return "aviso en la campana"
    if do == "ps5_toast":
        ps5_toast(st.get("text") or ctx["name"])
        return "aviso en la pantalla de la consola"
    if do == "wait":
        time.sleep(60 * int(st.get("min") or 1) if not ctx.get("fast") else 0.1)
        return "espera de %d min" % int(st.get("min") or 1)
    return ""


def rt_run(r, manual=False, fast=False):
    """Ejecuta una rutina (una cada vez). Si un paso falla se para ahí y avisa; los que no tocan se saltan."""
    if not RT["lock"].acquire(blocking=False):
        if manual:
            raise E.PipeError("Ya hay otra rutina en marcha: espera a que termine")
        return
    RT["running"] = r["id"]
    done, ok = [], True
    ctx = {"name": r["name"], "woke": False, "fast": fast}
    try:
        for st in r.get("steps") or []:
            try:
                txt = _rt_step(st, ctx)
                if txt:
                    done.append(txt)
            except _RtSkip as e:
                done.append("(%s)" % e)
            except Exception as e:
                ok = False
                done.append("no pude seguir: %s" % (e if isinstance(e, E.PipeError) else conn_error_text(e)))
                break
        msg = "; ".join(done) or "sin pasos"
        _rt_log(r, ok, msg)
        print("Rutina «%s»: %s" % (r["name"], msg))
        if not ok and not manual:
            notify("warn", "La rutina «%s» no ha terminado" % r["name"], msg[:1].upper() + msg[1:] + ".",
                   {"action": "routines"}, key="rt:%s:%s" % (r["id"], time.strftime("%Y-%m-%d-%H")))
    finally:
        RT["running"] = ""
        RT["lock"].release()
    return {"ok": ok, "msg": msg}


def rt_fire(typ, test=None):
    for r in rt_list():
        if r.get("on") and (r.get("when") or {}).get("type") == typ and (test is None or test(r)):
            threading.Thread(target=rt_run, args=(r,), daemon=True).start()
            time.sleep(0.2)


def _rt_queue_waiting():
    with LOCK:
        return any(j.get("where") not in ("pc", "keep") and (j["status"] == "pendiente" or (
            j["status"] == "error" and j.get("auto_retry") and (j.get("auto_tries") or 0) < 5)) for j in JOBS)


def rt_tick():
    items = [r for r in rt_list() if r.get("on")]
    if not items:
        RT["prev"] = {}
        return
    types = {(r.get("when") or {}).get("type") for r in items}
    now = time.time()
    prev = RT["prev"]
    # hora fija (con 10 min de margen por si el PC estaba ocupado o recién abierto)
    lt = time.localtime(now)
    today = time.strftime("%Y-%m-%d", lt)
    for r in items:
        w = r.get("when") or {}
        if w.get("type") != "time" or r.get("day") == today:
            continue
        if w.get("days") and (lt.tm_wday + 1) % 7 not in w["days"]:      # 0 = domingo
            continue
        hh, mm = (int(x) for x in w["at"].split(":"))
        mins = lt.tm_hour * 60 + lt.tm_min - (hh * 60 + mm)
        if 0 <= mins < 10:
            rt_patch(r["id"], day=today)
            threading.Thread(target=rt_run, args=(r,), daemon=True).start()
    # la cola
    b = busy()
    with LOCK:
        errs = sum(1 for j in JOBS if j["status"] == "error")
    if prev.get("busy") and not b and not _rt_queue_waiting():
        rt_fire("queue_done")
    if "errs" in prev and errs > prev["errs"]:
        rt_fire("job_error")
    # estado de la consola (pregunta ligera, cada 30 s)
    ip = SETTINGS.get("ps5_ip") or ""
    if ip and types & {"console_on", "console_rest", "queue_wait"} and now - RT["ddp_t"] > 30:
        RT["ddp_t"] = now
        info = ps5_ddp(ip)
        st = (info or {}).get("state") or ""
        if st in ("on", "rest"):
            old = RT["ddp"]
            RT["ddp"] = st
            if old and old != st:
                rt_fire("console_on" if st == "on" else "console_rest")
        if st == "rest" and "queue_wait" in types and now - RT["qw_t"] > 300 and _rt_queue_waiting():
            RT["qw_t"] = now
            rt_fire("queue_wait")
    # temperatura (de la muestra que ya toma la pestaña Sistema)
    if "temp_over" in types and SYS_HIST and now - SYS_HIST[-1][0] < 200:
        temp = SYS_HIST[-1][1]
        for r in items:
            w = r.get("when") or {}
            if w.get("type") != "temp_over" or temp is None:
                continue
            lim = int(w.get("temp") or 85)
            hot = RT["hot"].get(r["id"]) or 0
            if temp >= lim and now - hot > 1800:
                RT["hot"][r["id"]] = now
                threading.Thread(target=rt_run, args=(r,), daemon=True).start()
            elif temp < lim - 3:
                RT["hot"].pop(r["id"], None)
    RT["prev"] = {"busy": b, "errs": errs}


def rt_loop():
    time.sleep(25)
    while True:
        try:
            rt_tick()
        except Exception:
            traceback.print_exc()
        time.sleep(10)


def monitor():
    """Cada pocos segundos: que el PC no se duerma con trabajo y la accion al acabar la cola."""
    awake = None
    last_auto = 0.0
    while True:
        time.sleep(5)
        try:
            resume_after_now()
        except Exception:
            traceback.print_exc()
        try:
            # copia de seguridad diaria (si esta activada y la consola responde)
            if (SETTINGS.get("backup_auto") and not BK["busy"] and not busy()
                    and time.time() - float(SETTINGS.get("backup_last") or 0) > 24 * 3600
                    and time.time() - last_auto > 1800 and not open_titles(6 * 3600)):
                # si hay algo abierto en la consola se espera a que lo cierres: asi no se copia una partida a medio guardar
                last_auto = time.time()
                try:
                    E.Ftp(cfg_snapshot()).call(lambda f: f.voidcmd("NOOP"))
                    threading.Thread(target=backup_run, daemon=True).start()
                except Exception:
                    pass       # consola apagada: se intentara mas tarde
        except Exception:
            traceback.print_exc()
        try:
            b = busy_any()
            with LOCK:
                want = bool(b and SETTINGS.get("keep_awake", True))
            if want != awake:
                F.keep_awake(want)
                awake = want
            with LOCK:
                after, cd = SCHED["after"], SCHED["countdown"]
            if after not in ("sleep", "shutdown"):
                continue
            if b or SCHED["start"]:
                with LOCK:
                    SCHED["seen_busy"] = True
                    SCHED["countdown"] = 0
                continue
            if not SCHED["seen_busy"]:
                continue
            if not cd:
                with LOCK:
                    SCHED["countdown"] = time.time() + 60
                notify("warn", "Cola terminada: el PC se %s en 1 minuto" %
                       ("apagará" if after == "shutdown" else "suspenderá"),
                       "Pulsa Cancelar en la cola si no quieres.", {"tab": "Transfers"})
            elif time.time() >= cd:
                with LOCK:
                    SCHED.update(after="none", countdown=0, seen_busy=False)
                sched_save()
                F.keep_awake(False)
                awake = False
                print(F.power_action(after))
        except Exception:
            traceback.print_exc()


# ---------------------------------------------------------------------------
# Payloads (ftpsrv, BFpilot) y PS5 Dump Forge
# ---------------------------------------------------------------------------

def payload_list():
    folder = os.path.join(DATA_DIR, "payloads")
    out = []
    for p in F.PAYLOADS + [x for x in F.EXTRA_PAYLOADS if x["id"] in ("zftpd", "overlay")]:
        cached = []
        try:
            cached = sorted(n[len(p["id"]) + 1:-4] for n in os.listdir(folder)
                            if n.startswith(p["id"] + "-") and n.endswith(".elf"))
        except OSError:
            pass
        out.append({"id": p["id"], "name": p["name"], "what": p["what"], "repo": p["repo"],
                    "cached": cached[-1] if cached else None})
    return out


FTP_PORTS = (2121, 1337)      # ftpsrv (y zftpd) / el FTP que trae etaHEN


def _ftp_answers(cfg, port):
    """¿Hay un FTP de verdad (que deja entrar) en ese puerto? Primero se mira si está abierto, que es rápido."""
    if not _port_open(cfg.get("ps5_ip"), port, 1.2):
        return False
    try:
        E.Ftp(dict(cfg, ftp_port=port)).connect().quit()
        return True
    except Exception:
        return False


def ftp_autoport(cfg, ports=FTP_PORTS):
    """El FTP no contesta en el puerto de Ajustes: si contesta en otro de los conocidos (etaHEN lo lleva en el 1337),
    se usa ese y se guarda. Devuelve True si ha encontrado uno (y lo deja puesto en cfg)."""
    cur = int(cfg.get("ftp_port") or 2121)
    if not cfg.get("ps5_ip"):
        return False
    port = next((p for p in ports if p != cur and _ftp_answers(cfg, p)), None)
    if not port:
        return False
    with LOCK:
        if E.clean_host(SETTINGS.get("ps5_ip") or "")[0] != E.clean_host(cfg["ps5_ip"])[0] \
                or int(SETTINGS.get("ftp_port") or 2121) != cur:
            return False              # mientras tanto se han cambiado los ajustes: mandan ellos
        SETTINGS["ftp_port"] = port
    cfg["ftp_port"] = port
    save_settings()
    print("El FTP de la consola no contesta en el puerto %d, pero sí en el %d: uso ese" % (cur, port))
    return True


def wait_service(pid, cfg, secs=20):
    t0 = time.time()
    while time.time() - t0 < secs:
        if pid == "ftpsrv":
            try:
                E.Ftp(cfg).connect().quit()
                return True
            except Exception:
                # se acaba de cargar ftpsrv, que va en el 2121: si en Ajustes hay otro puerto (el de etaHEN), se cambia
                if ftp_autoport(cfg, (2121,)):
                    return True
        elif pid == "bfpilot":
            if E.BFpilot(cfg).alive():
                return True
        else:
            return None
        time.sleep(1.5)
    return False


LOST = {"ftpsrv": "Sin el FTP no funciona casi nada: enviar, Biblioteca, Archivos de la consola, Copia de "
                  "seguridad ni Capturas.",
        "bfpilot": "Sin BFpilot no se puede descomprimir en la consola, ver lo que ocupa cada carpeta, la "
                   "pestaña Espacio ni copiar o mover rápido dentro de la consola. Sí se puede enviar "
                   "descomprimiendo en el PC."}
CONSOLE = {"auto": None}      # lo que hizo el arranque automatico (para ensenarlo en la ventana)


def _port_open(host, port, timeout=1.5):
    host = E.clean_host(host or "")[0]
    if not host:
        return False
    try:
        socket.create_connection((host, int(port)), timeout=timeout).close()
        return True
    except OSError:
        return False


def _svc_ok(pid, cfg):
    if pid == "ftpsrv":
        try:
            E.Ftp(cfg).connect().quit()
            return True, ""
        except Exception as e:
            return False, str(e)
    v = E.BFpilot(cfg).alive()
    return bool(v), "" if v else "no responde"


def console_status():
    """Que hay en la consola: FTP, BFpilot, Payload Manager (y si los tiene instalados y en marcha)
    y el cargador de ELF por red (9021)."""
    cfg = cfg_snapshot()
    pm = F.PayloadManager(cfg["ps5_ip"])
    ver = pm.version()
    items, procs, autoload = [], [], []
    pm_err = ""
    if ver:
        try:
            items = pm.payloads()
            procs = pm.processes()
            autoload = [x.strip() for x in re.split(r"[,\n]", pm.config().get("AUTOLOAD_LIST") or "") if x.strip()]
        except Exception as e:
            pm_err = str(e)
    out = {"ip": cfg["ps5_ip"], "pm": {"present": bool(ver), "version": ver, "error": pm_err},
           "loader": _port_open(cfg["ps5_ip"], cfg.get("elf_port") or 9021), "items": [], "auto": CONSOLE["auto"]}
    for p in F.PAYLOADS:
        ok, err = _svc_ok(p["id"], cfg)
        slot = pm.find(p["id"], items) if ver else None
        run = pm.running(p["id"], procs) if ver else []
        # colgado: Payload Manager lo tiene en marcha, o su puerto acepta conexiones pero no contesta bien
        # (por ejemplo un ftpsrv cargado dos veces da "WinError 10054")
        port = int((cfg.get("ftp_port") or 2121) if p["id"] == "ftpsrv" else (cfg.get("bf_port") or 5905))
        state = "ok" if ok else ("stuck" if (run or _port_open(cfg["ps5_ip"], port, 1.5)) else "off")
        out["items"].append({"id": p["id"], "name": p["name"], "ok": ok, "error": conn_error_text(Exception(err)) if err else "",
                             "state": state, "installed": bool(slot), "slot": (slot or {}).get("slot"),
                             "file": (slot or {}).get("filename"), "pids": [x.get("pid") for x in run],
                             "autoload": bool(slot and slot.get("slot") in autoload), "lost": LOST[p["id"]]})
    out["reachable"] = bool(ver or out["loader"] or any(i["ok"] for i in out["items"]) or
                            _port_open(cfg["ps5_ip"], cfg.get("ftp_port") or 2121, 1) or
                            _port_open(cfg["ps5_ip"], cfg.get("bf_port") or 5905, 1))
    out["mac_lan"] = mac_lan_text() if (not out["reachable"] and mac_lan_blocked(cfg["ps5_ip"])) else ""
    # sin nada que conteste: ¿esta apagada, o encendida pero sin jailbreak (por ejemplo, recien reiniciada)?
    out["alive"] = True if out["reachable"] else (False if out["mac_lan"] else _host_alive(cfg["ps5_ip"]))
    # nada de la consola contesta: ¿de verdad es la PS5 lo que hay en esa IP? (tras restablecerla o pasar de Wi-Fi a
    # cable, el router le puede dar otra dirección y en la vieja contesta otro aparato)
    if not out["reachable"] and not out["mac_lan"]:
        try:
            info = ps5_ddp(cfg["ps5_ip"]) if cfg["ps5_ip"] else None
        except Exception:
            info = None
        out["is_ps5"] = bool(info)
        out["ps5_state"] = (info or {}).get("state", "")
        if not info:
            try:
                mine = E.clean_host(cfg["ps5_ip"] or "")[0]
                out["elsewhere"] = [x for x in ddp_broadcast() if x["ip"] != mine]
            except Exception:
                out["elsewhere"] = []
    return out


def ddp_broadcast(timeout=1.6):
    """Busca PS5 en la red de casa con el mismo «SRCH» que usa Remote Play (contestan aunque no tengan jailbreak).
    [{"ip", "name", "state": "on"|"rest"}]"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    found = {}
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.settimeout(0.3)
        msg = ("SRCH * HTTP/1.1\ndevice-discovery-protocol-version:%s\n" % DDP_VER).encode()
        targets = {"255.255.255.255"} | {ip.rsplit(".", 1)[0] + ".255" for ip in _local_ipv4s()}
        for t in targets:
            try:
                s.sendto(msg, (t, DDP_PORT))
            except OSError:
                pass
        end = time.time() + timeout
        while time.time() < end:
            try:
                data, addr = s.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            t = data.decode("utf-8", "replace").splitlines()
            if not t or not t[0].startswith("HTTP/"):
                continue
            hd = {k.strip().lower(): v.strip() for k, v in (ln.split(":", 1) for ln in t[1:] if ":" in ln)}
            if "ps5" not in (hd.get("host-type") or "ps5").lower():
                continue
            code = (t[0].split() + ["", ""])[1]
            found[addr[0]] = {"ip": addr[0], "name": hd.get("host-name", ""),
                              "state": "on" if code == "200" else "rest" if code == "620" else code}
    finally:
        s.close()
    return list(found.values())


PID_LOCKS = {}


def _one_at_a_time(pid, fn):
    """Cada payload se carga una sola vez aunque lo pidan a la vez el botón y la vigilancia automática: el segundo espera
    y, si ya funciona, no lo vuelve a cargar."""
    with LOCK:
        lk = PID_LOCKS.setdefault(pid, threading.RLock())
    waited = not lk.acquire(blocking=False)
    if waited:
        lk.acquire()
    try:
        if waited and _svc_ok(pid, cfg_snapshot())[0]:
            return {"name": next((p["name"] for p in F.PAYLOADS if p["id"] == pid), pid), "tag": "", "up": True}
        return fn()
    finally:
        lk.release()


def console_fix(pid, action, auto=False, force=False):
    if action == "autoload" or not any(p["id"] == pid for p in F.PAYLOADS):
        return _console_fix(pid, action, auto, force)
    return _one_at_a_time(pid, lambda: _console_fix(pid, action, auto, force))


def _console_fix(pid, action, auto=False, force=False):
    """Arregla un payload con Payload Manager: 'start' (iniciarlo), 'install' (instalarlo e iniciarlo),
    'restart' (cerrar el que esta colgado o repetido y volver a iniciarlo) o 'autoload'.
    auto=True: lo pide PS5 Directo solo (no se repite una carga de resultado desconocido)."""
    cfg = cfg_snapshot()
    pm = F.PayloadManager(cfg["ps5_ip"])
    if not pm.version():
        if action in ("start", "install") and _port_open(cfg["ps5_ip"], cfg.get("elf_port") or 9021):
            return payload_send(pid=pid, auto=auto, force=force)
        raise E.PipeError("Abre Payload Manager en la consola (es una aplicación del menú de inicio de la PS5) "
                          "y vuelve a intentarlo: PS5 Directo lo usa para cargar los payloads.")
    if action == "autoload":
        st = console_status()
        slots = [i["slot"] for i in st["items"] if i["slot"]]
        if not slots:
            raise E.PipeError("Primero instala ftpsrv y BFpilot en Payload Manager")
        cur = PS.parse_autoload(pm.config().get("AUTOLOAD_LIST") or "")
        keys = [e["key"] for e in cur]
        new = cur + [{"key": x, "delay": None} for x in slots if x not in keys]
        PLS.pm_set_autoload(pm, PS.join_autoload(new), enabled=True, reason="ftpsrv y BFpilot al encender",
                            raw_reader=_pls_raw_text, fw=_pls_fw())
        return {"done": "autoload"}
    p = next((x for x in F.PAYLOADS if x["id"] == pid), None)
    if not p:
        raise E.PipeError("Payload desconocido")
    _pm_purge_installers(pm, pid)
    slot = pm.find(pid)
    pref = (cfg.get("pm_prefer") or {}).get(pid)   # el que se comprobó que funciona, antes que otros con el mismo nombre
    if pref:
        slot = next((x for x in pm.payloads() if x.get("filename") == pref), None) or slot
    if action == "install" or not slot:
        path, tag = F.fetch_payload(pid, DATA_DIR, log=print)
        with open(path, "rb") as fh:
            data = fh.read(64 * 1024 * 1024)
        r = PLS.pm_install(pm, "%s_%s.elf" % (p["name"], re.sub(r"[^\w.-]", "_", tag or "")), data,
                           {"name": p["name"], "version": tag, "source": "github:" + p["repo"]},
                           allow_experimental=True, fw=_pls_fw(), no_ftp_ok=True)
        slot = next((x for x in pm.payloads() if x.get("slot") == r.get("slot")), None) or pm.find(pid)
        if not slot:
            raise E.PipeError("Payload Manager no muestra %s después de instalarlo" % p["name"])
    port = int((cfg.get("ftp_port") or 2121) if pid == "ftpsrv" else (cfg.get("bf_port") or 5905))
    if action == "restart":
        if not pm.running(pid):
            raise E.PipeError("No encuentro el proceso de %s en Payload Manager para cerrarlo. Ciérralo desde "
                              "Payload Manager en la consola (Procesos activos) o reinicia la consola, y luego "
                              "pulsa «Iniciar»." % p["name"])
        for x in pm.running(pid):
            try:
                pm.kill(x["pid"])
            except Exception as e:
                print("No pude cerrar %s (%s): %s" % (x.get("name"), x.get("pid"), e))
        time.sleep(2)
    elif (pm.running(pid) or _port_open(cfg["ps5_ip"], port, 1.5)) and not _svc_ok(pid, cfg)[0]:
        raise E.PipeError("%s ya está en marcha pero no responde: pulsa «Reiniciar»" % p["name"])
    PLS.launch(slot["slot"], _pm_launch_fn(pm, slot["slot"]),
               {"name": slot.get("filename") or p["name"], "filename": slot.get("filename") or "", "fw": _pls_fw()},
               force=force or action == "restart", auto=auto)
    up = wait_service(pid, cfg)
    tried = {slot["slot"]}
    if not up and action != "install" and pid in F.NOT_INSTALLER and not _pm_known_good(slot.get("filename")):
        # cargado y su puerto sin abrir: puede ser el instalador (ftpsrv-ps5-install.elf, también el que baja el
        # repositorio de Payload Manager), que solo pone un icono. Se sube el programa de verdad y se carga ese.
        print("%s no abre su puerto tras cargarlo: subo el de GitHub" % p["name"])
        path, tag = F.fetch_payload(pid, DATA_DIR, log=print)
        with open(path, "rb") as fh:
            data = fh.read(64 * 1024 * 1024)
        r = PLS.pm_install(pm, "%s-ps5d_%s.elf" % (p["name"], re.sub(r"[^\w.-]", "_", tag or "")), data,
                           {"name": p["name"], "version": tag, "source": "github:" + p["repo"]},
                           allow_experimental=True, fw=_pls_fw(), no_ftp_ok=True)
        tried.add(r["slot"])
        PLS.launch(r["slot"], _pm_launch_fn(pm, r["slot"]),
                   {"name": p["name"], "filename": r.get("filename") or "", "fw": _pls_fw()}, force=True, auto=auto)
        up = wait_service(pid, cfg)
        if up:
            with LOCK:
                SETTINGS.setdefault("pm_prefer", {})[pid] = r.get("filename") or ""
                save_settings()
    if not up:
        # esa versión no arranca en esta consola: se prueba con otra que ya esté en Payload Manager
        old = next((x for x in pm.payloads() if F.PAYLOAD_RX[pid].search(x.get("filename") or "") and x.get("slot") not in tried
                    and "install" not in (x.get("filename") or "").lower()), None)
        if not old and not _svc_ok(pid, cfg)[0]:            # o con la anterior que haya guardada en este PC
            vers = F.cached_payloads(pid, DATA_DIR)
            prev = next((x for x in vers[1:] if x[1] not in (slot.get("filename") or "")), None)
            if prev:
                try:
                    with open(prev[0], "rb") as fh:
                        data = fh.read()
                    r = PLS.pm_install(pm, "%s_%s.elf" % (p["name"], re.sub(r"[^\w.-]", "_", prev[1])), data,
                                       {"name": p["name"], "version": prev[1], "source": "PC"},
                                       allow_experimental=True, fw=_pls_fw(), no_ftp_ok=True)
                    old = next((x for x in pm.payloads() if x.get("slot") == r.get("slot")), None)
                except Exception as e:
                    print("No pude subir la versión anterior de %s: %s" % (p["name"], e))
        if old and not _svc_ok(pid, cfg)[0]:
            for x in pm.running(pid):
                try:
                    pm.kill(x["pid"])
                except Exception as e:
                    print("No pude cerrar %s: %s" % (x.get("name"), e))
            time.sleep(2)                    # que suelte el puerto antes de cargar la otra
            print("%s no contesta con %s: pruebo con %s" % (p["name"], slot.get("filename"), old.get("filename")))
            try:
                PLS.launch(old["slot"], _pm_launch_fn(pm, old["slot"]),
                           {"name": old.get("filename") or p["name"], "filename": old.get("filename") or "", "fw": _pls_fw()}, auto=auto)
                up = wait_service(pid, cfg)
            except Exception as e:
                print("La otra versión tampoco:", e)
            if up:
                with LOCK:
                    SETTINGS.setdefault("pm_prefer", {})[pid] = old.get("filename") or ""
                    save_settings()
    try:
        test_connection(cfg)
    except Exception:
        pass
    return {"name": p["name"], "up": up}


def _pm_known_good(filename):
    """¿Ese archivo de Payload Manager lo subió PS5 Directo y es el programa (no un instalador)?"""
    for rec in reversed(PLS.s.index()):         # lo último que se subió con ese nombre
        if filename and rec.get("filename") == filename:
            try:
                return not F.is_installer(PLS.s.load_copy(rec["sha256"]))
            except Exception:
                return False
    return False


def _pm_purge_installers(pm, pid):
    """Quita de Payload Manager el instalador de ftpsrv que PS5 Directo 3.0 subió por error como si fuera ftpsrv
    (desde la v0.22 hay dos archivos y se cogía el que solo pone un icono). Se reconoce por la copia que se guardó
    en el PC al subirlo; lo demás no se toca."""
    if pid not in F.NOT_INSTALLER:
        return
    try:
        bad = set()
        latest = {}                                 # lo último que se subió con cada nombre (el índice va en orden)
        for rec in PLS.s.index():
            fn = rec.get("filename") or ""
            if fn and fn.lower().startswith(pid) and "subida a Payload Manager" in str(rec.get("note") or ""):
                latest[fn] = rec
        for fn, rec in latest.items():
            try:
                if F.is_installer(PLS.s.load_copy(rec["sha256"])):
                    bad.add(fn)
            except Exception:
                pass
        for it in pm.payloads() if bad else []:
            if it.get("filename") in bad:
                pm.delete(it["slot"])
                PLS.s.log("quitar_instalador", archivo=it.get("filename"), slot=it.get("slot"))
                print("Quitado de Payload Manager %s: era el instalador, no el programa" % it.get("filename"))
    except Exception as e:
        print("Revisar instaladores en Payload Manager:", e)


def _host_alive(host):
    """¿Contesta la consola aunque no tenga payloads? (Remote Play escucha en 9295; si no, un ping)."""
    host = E.clean_host(host or "")[0]
    if not host:
        return False
    if _port_open(host, 9295, 1.2) or _port_open(host, 997, 0.8):
        return True
    import subprocess
    try:
        # ojo: en Mac, -W va en milisegundos (en Linux, en segundos)
        args = (["ping", "-n", "1", "-w", "1000", host] if os.name == "nt" else
                ["ping", "-c", "1", "-W", "1000" if sys.platform == "darwin" else "1", host])
        r = subprocess.run(args, capture_output=True, timeout=4,
                           **({"creationflags": 0x08000000} if os.name == "nt" else {}))
        return r.returncode == 0 and b"ttl" in r.stdout.lower()
    except Exception:
        return False


AUTO_TRIED = {}
PLAYED_T = [0.0]
SHOTS_T = [0.0]
SHOTS_FILE = os.path.join(DATA_DIR, "capturas_bajadas.json")
SHOTS = {"busy": False, "done": 0, "n": 0, "last": None, "msg": ""}
SHOTS_LOCK = threading.Lock()


def _shots_seen():
    try:
        with open(SHOTS_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


SENT_FILE = os.path.join(DATA_DIR, "capturas_envios.json")
TG_API = os.environ.get("PS5D_TG_API") or "https://api.telegram.org"      # se puede cambiar para pruebas
DC_RX = re.compile(os.environ.get("PS5D_DC_RX") or r"^https://(?:\w+\.)?discord(?:app)?\.com/api/webhooks/")
SENT_LOCK = threading.Lock()


def _multipart(fields, files):
    """Cuerpo multipart/form-data: fields {nombre: texto}, files [(campo, nombre, bytes, tipo)]."""
    bnd = "----PS5Directo" + secrets.token_hex(12)
    out = io.BytesIO()
    for k, v in fields.items():
        out.write(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (bnd, k, v)).encode("utf-8"))
    for field, name, data, ctype in files:
        out.write(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\nContent-Type: %s\r\n\r\n"
                   % (bnd, field, name.replace('"', ''), ctype)).encode("utf-8"))
        out.write(data)
        out.write(b"\r\n")
    out.write(("--%s--\r\n" % bnd).encode())
    return out.getvalue(), "multipart/form-data; boundary=" + bnd


def _post_multipart(url, fields, files, timeout=300):
    body, ctype = _multipart(fields, files)
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": ctype, "User-Agent": "PS5Directo"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read(65536).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        txt = e.read(4096).decode("utf-8", "replace")
        try:
            msg = json.loads(txt).get("description") or json.loads(txt).get("message") or txt
        except Exception:
            msg = txt
        raise E.PipeError("HTTP %s: %s" % (e.code, str(msg)[:200]))


def send_capture(path, dest, title="", when=""):
    """Manda una captura o un clip que ya esta en el PC a Telegram (tu bot) o a Discord (un webhook)."""
    cfg = cfg_snapshot()
    name = os.path.basename(path)
    ext = os.path.splitext(name)[1].lower()
    size = os.path.getsize(path)
    caption = " · ".join(x for x in (title, when.replace("T", " ")[:16]) if x)
    if ext == ".jxr":                          # HDR: Telegram y Discord no lo ensenan; se manda su vista en JPG
        jpg = os.path.splitext(path)[0] + "_vista.jpg"
        if os.path.isfile(jpg) or _jxr_to_jpg(path, jpg):
            path, name, ext, size = jpg, os.path.basename(jpg), ".jpg", os.path.getsize(jpg)
    with open(path, "rb") as fh:
        data = fh.read(60 * 1024 * 1024)
    img = ext in (".jpg", ".jpeg", ".png", ".webp")
    vid = ext in (".mp4", ".mov", ".webm")
    ctype = MEDIA_TYPES.get(ext) or ("image/jpeg" if img else "application/octet-stream")
    if dest == "tg":
        tok, chat = cfg.get("shots_tg_token") or "", cfg.get("shots_tg_chat") or ""
        if not tok or not chat:
            raise E.PipeError("Falta el bot o el chat de Telegram (Capturas › Enviar también a…)")
        if size > 50 * 1024 * 1024:
            raise E.PipeError("Pesa más de 50 MB: Telegram no deja a los bots mandar archivos tan grandes")
        if img and size <= 10 * 1024 * 1024:
            method, field = "sendPhoto", "photo"
        elif ext == ".mp4":
            method, field = "sendVideo", "video"
        else:
            method, field = "sendDocument", "document"
        _post_multipart("%s/bot%s/%s" % (TG_API, tok, method), {"chat_id": chat, "caption": caption},
                        [(field, name, data, ctype)])
    elif dest == "dc":
        hook = cfg.get("shots_dc_hook") or ""
        if not DC_RX.match(hook):
            raise E.PipeError("Falta el webhook de Discord (Capturas › Enviar también a…)")
        if size > 10 * 1024 * 1024:
            raise E.PipeError("Pesa más de 10 MB: Discord no lo acepta sin Nitro en el servidor")
        _post_multipart(hook, {"content": caption}, [("files[0]", name, data, ctype)])
    else:
        raise E.PipeError("Destino desconocido")
    return True


def _sent_log(entry):
    with SENT_LOCK:
        try:
            with open(SENT_FILE, encoding="utf-8") as fh:
                lst = json.load(fh)
        except Exception:
            lst = []
        lst = [x for x in lst if not (x["file"] == entry["file"] and x["dest"] == entry["dest"])]
        lst.append(entry)
        _save_json(SENT_FILE, lst[-300:])


def shots_route(tid):
    cfg = cfg_snapshot()
    d = (cfg.get("shots_route") or {}).get(tid) or cfg.get("shots_send") or ""
    return [] if d in ("", "none") else (["tg", "dc"] if d == "both" else [d])


def shots_forward(local, it):
    for dest in shots_route(it.get("tid") or ""):
        entry = {"t": time.time(), "file": local, "dest": dest, "title": it.get("app") or it.get("tid") or "",
                 "when": it.get("when") or "", "ok": False, "err": ""}
        try:
            send_capture(local, dest, entry["title"], entry["when"])
            entry["ok"] = True
        except Exception as e:
            entry["err"] = str(e)[:300]
        _sent_log(entry)


def shots_sync(all_old=False, baseline=False):
    """Baja al PC las capturas y videos nuevos de la consola, ordenados en carpetas por titulo. Lo que ya se bajo
    (o lo que habia al activarlo, con baseline) queda apuntado y no se repite aunque lo borres del PC."""
    if not SHOTS_LOCK.acquire(blocking=False):
        return
    try:
        SHOTS.update(busy=True, done=0, n=0, msg="Mirando las capturas de la consola…")
        items = media_list()
        seen = _shots_seen()
        if baseline:
            for it in items:
                seen[it["path"]] = it["size"]
            _save_json(SHOTS_FILE, seen)
            SHOTS.update(msg="Listo: a partir de ahora se bajarán solas las nuevas (%d que ya había no)." % len(items))
            return
        todo = [it for it in items if all_old or seen.get(it["path"]) != it["size"]]
        SHOTS.update(n=len(todo))
        cfg = cfg_snapshot()
        root = MEDIA_CONV_DIR()
        got = 0
        for it in reversed(todo):          # las mas viejas primero
            folder = (E.safe_name(it["app"]) if it.get("app") else "") or it.get("tid") or "Otros"
            dst = os.path.join(root, folder, it["name"])
            if not (os.path.isfile(dst) and os.path.getsize(dst) == it["size"]):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                SHOTS["msg"] = "Bajando %s (%s)" % (it["name"], folder)
                E.ftp_download(cfg, it["path"], dst, threading.Event(), lambda n: None, it["size"])
                got += 1
                if not all_old and shots_route(it.get("tid") or ""):
                    SHOTS["msg"] = "Enviando %s…" % it["name"]
                    shots_forward(dst, it)
            seen[it["path"]] = it["size"]
            SHOTS["done"] += 1
            if SHOTS["done"] % 10 == 0:
                _save_json(SHOTS_FILE, seen)
        _save_json(SHOTS_FILE, seen)
        SHOTS.update(last=time.time(), msg=("Bajadas %d capturas o vídeos nuevos a %s" % (got, root)) if got else
                     "No hay capturas nuevas")
        if got:
            notify("ok", "Capturas nuevas en tu PC", "%d en %s" % (got, root), None, key="shots%d" % int(time.time() // 60))
    except Exception as e:
        SHOTS["msg"] = "No pude bajar las capturas: %s" % e
    finally:
        SHOTS["busy"] = False
        SHOTS_LOCK.release()
CONN_LOST_RX = re.compile(r"(?i)no puedo conectar con el ftp|conexi[oó]n con la ps5 perdida|bfpilot ha dejado de responder|"
                          r"bfpilot no responde|no hay conexi[oó]n con la consola|10054|10053|10060|10061|10065|"
                          r"connection (reset|refused|aborted)|timed out|no route|unreachable|broken pipe")


def is_conn_lost(msg):
    """¿Fallo porque se perdio la consola (reposo, reinicio, payload caido)? Entonces se puede reanudar sola."""
    m = str(msg or "")
    return bool(CONN_LOST_RX.search(m)) and not re.search(r"(?i)no cabe|no hay sitio|contrase|crc|da[nñ]ad", m)


def auto_resume():
    """Reanuda las transferencias que fallaron por perder la consola, cuando vuelve a contestar (max. 5 veces)."""
    cfg = cfg_snapshot()
    with LOCK:
        cands = [j for j in JOBS if j["status"] == "error" and j.get("auto_retry") and (j.get("auto_tries") or 0) < 5]
    if not cands:
        return
    ftp_ok = _svc_ok("ftpsrv", cfg)[0]
    if not ftp_ok:
        return
    bf_ok = None
    names = []
    with WAKE:
        for job in cands:
            if job["status"] != "error":
                continue
            if re.search(r"(?i)bfpilot", job.get("error") or ""):
                if bf_ok is None:
                    bf_ok = bool(E.BFpilot(cfg).alive())
                if not bf_ok:
                    continue
            job["auto_tries"] = (job.get("auto_tries") or 0) + 1
            CANCELS.setdefault(job["id"], threading.Event()).clear()
            jlog(job, "La consola ha vuelto: reanudo solo (intento %d de 5)" % job["auto_tries"])
            job["error"] = ""
            job.pop("need_bytes", None)
            job.pop("ask", None)
            if job.get("info") and job.get("sent", 0) >= max(0, job.get("total", 0)) and job.get("total", -1) > 0:
                job["status"] = "en cola para descomprimir"
                job["phase"] = "Reintentando la descompresion"
                EXTRACT_Q.append(job["id"])
            else:
                job["status"] = "pendiente"
                job["phase"] = "En cola"
            names.append(_job_name(job))
        WAKE.notify_all()
    if names:
        save_jobs()
        notify("info", "La consola ha vuelto: reanudo %s" % ", ".join(names[:3]), "")      # id -> momento del ultimo intento automatico (para no insistir cada pocos segundos)


FORGE_T = [0.0]
TRASH_T = [0.0]
CLIP = {"last": None, "seq": None, "ok": None}
WATCH = {"dir": None, "seen": {}, "sizes": {}}
WATCH_EXTS = (".rar", ".zip", ".7z", ".exfat", ".ffpkg", ".ffpfs", ".ffpfsc", ".pkg", ".tar", ".torrent")
WATCH_SKIP = (".part", ".crdownload", ".tmp", ".download", ".!ut", ".aria2", ".partial")


def watch_dir_tick():
    """«Carpeta vigilada»: lo nuevo que termine de bajar ahi (con FDM, JDownloader, el navegador...) va a la caja de
    enlaces como archivo del PC, todas las partes juntas. Se espera a que deje de crecer."""
    with LOCK:
        d = (SETTINGS.get("watch_dir") or "").strip()
    if not d or not os.path.isdir(d):
        WATCH["dir"] = None
        return
    names = {}
    for n in os.listdir(d):
        fp = os.path.join(d, n)
        low = n.lower()
        if not os.path.isfile(fp) or low.endswith(WATCH_SKIP):
            continue
        if not (low.endswith(WATCH_EXTS) or re.search(r"\.(\d{3}|r\d\d)$", low)):
            continue
        try:
            names[fp] = (os.path.getsize(fp), os.path.getmtime(fp))
        except OSError:
            pass
    if WATCH["dir"] != d:            # lo que ya habia al activarla (o ya se recogio antes) no cuenta
        since = float(SETTINGS.get("watch_since") or 0) or time.time()
        WATCH.update(dir=d, seen={fp: st for fp, st in names.items() if st[1] <= since}, sizes={})
    new = []
    for fp, st in names.items():
        if WATCH["seen"].get(fp) == st:
            continue
        if WATCH["sizes"].get(fp) != st:      # sigue creciendo: otra vuelta
            WATCH["sizes"][fp] = st
            continue
        WATCH["seen"][fp] = st
        WATCH["sizes"].pop(fp, None)
        new.append(fp)
    if not new:
        return
    with LOCK:
        SETTINGS["watch_since"] = max([float(SETTINGS.get("watch_since") or 0)] + [names[fp][1] for fp in new])
        for fp in sorted(new):
            if not any(x["url"] == fp for x in INBOX):
                INBOX.append({"url": fp, "name": os.path.basename(fp), "t": time.time()})
        del INBOX[:-200]
    notify("info", "%d archivo(s) nuevo(s) en la carpeta vigilada" % len(new),
           "Están en la caja de enlaces. Revísalos y pulsa «Añadir a la cola».", {"tab": "Transfers"},
           key="watch:%d" % int(time.time() // 10))
    save_settings()


HOST_PAGE_RX = re.compile(r"(?i)^https?://(?:[\w-]+\.)*(?:pixeldrain\.com/(?:u|l)/|mediafire\.com/(?:file|folder)/|mega\.nz/"
                          r"(?:file|folder)/|drive\.google\.com/(?:file|drive|open|uc)|dropbox\.com/(?:s|scl)/|gofile\.io/d/|"
                          r"1fichier\.com/\?|buzzheavier\.com/|qiwi\.gg/(?:file|folder)/|krakenfiles\.com/view/|"
                          r"github\.com/[^/]+/[^/]+/releases/download/)")


def page_links(text, base=""):
    """De un texto o una página web: los enlaces que parecen una descarga (archivos y páginas de alojamientos)."""
    import html as _h
    from urllib.parse import urljoin
    txt = _h.unescape(text or "")
    cands = re.findall(r"""(?i)(?:href|src|data-(?:url|href|link))\s*=\s*["']([^"'<>\s]+)["']""", txt)
    cands += re.findall(r"(?i)(?:https?|ftp)://[^\s\"'<>]+|magnet:\?xt=urn:[^\s\"'<>]+", txt)
    seen, out = set(), []
    for u in cands:
        u = u.strip().rstrip(".,);]")
        if base and not re.match(r"(?i)^(?:https?|ftp|magnet):", u):
            u = urljoin(base, u)
        if u in seen or u == base:
            continue
        if F.clipboard_links(u) or HOST_PAGE_RX.match(u):
            seen.add(u)
            out.append(u)
    return out[:300]


def links_scan(url):
    """«Buscar enlaces en una página» (sobre todo para el móvil, donde no hay extensión): abre la página y saca los
    enlaces de descarga que tiene, como hace la extensión al navegar. No entra en páginas con cuenta ni ejecuta nada."""
    url = (url or "").strip()
    if not re.match(r"(?i)^https?://", url):
        raise E.PipeError("Pega la dirección de la página (empieza por http:// o https://)")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
                                                             "(KHTML, like Gecko) Chrome/130 Mobile Safari/537.36",
                                               "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            ct = r.headers.get("Content-Type") or ""
            final = r.geturl()
            if not re.search(r"(?i)text|html|json|xml", ct):
                return {"links": [final], "direct": True}       # ya era un archivo
            raw = r.read(4 * 1024 * 1024)
    except urllib.error.HTTPError as e:
        raise E.PipeError("La página contesta %d: puede que pida iniciar sesión." % e.code)
    except Exception as e:
        raise E.PipeError("No he podido abrir la página (%s)" % E.net_reason(e))
    m = re.search(r"(?i)charset=([\w-]+)", ct)
    txt = raw.decode(m.group(1) if m else "utf-8", "replace")
    title = re.search(r"(?is)<title[^>]*>(.*?)</title>", txt)
    return {"links": page_links(txt, final), "title": re.sub(r"\s+", " ", title.group(1)).strip()[:120] if title else ""}


def clip_push(text):
    """El móvil manda lo que has copiado (al volver a PS5 Directo): los enlaces de descarga van a la caja."""
    links = list(dict.fromkeys(F.clipboard_links(text) + [u for u in page_links(text) if HOST_PAGE_RX.match(u)]))
    new = 0
    with LOCK:
        for u in links:
            if not any(x["url"] == u for x in INBOX):
                INBOX.append({"url": u, "name": urllib.parse.unquote(u.rstrip("/").rsplit("/", 1)[-1])[:120], "t": time.time()})
                new += 1
        del INBOX[:-200]
    return {"added": new, "found": len(links)}


def clip_watch():
    """«Captar enlaces que copies»: si copias enlaces de descarga (en cualquier programa), van a la caja de enlaces
    de PS5 Directo, como con la extension. Solo enlaces de archivos (.rar, .7z, .zip, partes, .pkg, imagenes...)."""
    while True:
        time.sleep(1.2)
        try:
            with LOCK:
                on = bool(SETTINGS.get("clip_watch"))
            if not on:
                CLIP["last"] = None
                CLIP["seq"] = None
                continue
            seq = F.clipboard_seq()
            if seq is not None and seq == CLIP["seq"]:
                continue
            CLIP["seq"] = seq
            txt = F.clipboard_text()
            CLIP["ok"] = txt is not None
            if txt is None:
                time.sleep(5)
                continue
            if CLIP["last"] is None:          # lo que ya habia al activarlo no cuenta
                CLIP["last"] = txt
                continue
            if txt == CLIP["last"]:
                continue
            CLIP["last"] = txt
            links = F.clipboard_links(txt)
            if not links:
                continue
            new = 0
            with LOCK:
                for u in links:
                    if not any(x["url"] == u for x in INBOX) and not any(u in (j.get("lines") or []) for j in JOBS):
                        INBOX.append({"url": u, "name": urllib.parse.unquote(u.split("?")[0].rsplit("/", 1)[-1])[:300],
                                      "t": time.time()})
                        new += 1
                del INBOX[:-200]
            if new:
                notify("info", "%d enlace(s) copiado(s) en la caja de enlaces" % new,
                       "Los has copiado y PS5 Directo los ha recogido. Revísalos y pulsa «Añadir a la cola».",
                       {"tab": "Transfers"}, key="clip:%d" % int(time.time() // 5))
        except Exception as e:
            print("Portapapeles:", e)
            time.sleep(5)


def console_watch():
    """Cada poco, si falta ftpsrv o BFpilot y Payload Manager esta abierto (por ejemplo, despues de reiniciar
    la consola y volver a hacer el jailbreak), los inicia solos. No repite el mismo intento antes de 2 min."""
    time.sleep(40)
    while True:
        try:
            watch_dir_tick()
        except Exception as e:
            print("Carpeta vigilada:", e)
        try:
            with LOCK:
                on = SETTINGS.get("auto_payloads", True)
            cfg = cfg_snapshot()
            if on and cfg.get("ps5_ip") and not all(_svc_ok(x, cfg)[0] for x in ("ftpsrv", "bfpilot")):
                if F.PayloadManager(cfg["ps5_ip"]).version() or _port_open(cfg["ps5_ip"], cfg.get("elf_port") or 9021) \
                        or (not _svc_ok("ftpsrv", cfg)[0] and any(_port_open(cfg["ps5_ip"], p, 1) for p in FTP_PORTS)):
                    console_auto(min_gap=120)
                else:
                    ELF_TRIES.clear()         # no contesta nada: se ha apagado o reiniciado, se empieza de cero
            auto_resume()
            if cfg.get("ps5_ip") and (PLS.s.journal() or PLS.s.launches()):
                try:
                    pls_watch_tick(_svc_ok("ftpsrv", cfg)[0], cfg)
                except Exception as e:
                    print("Payloads seguros:", e)
            if time.time() - TRASH_T[0] > 3600 and _svc_ok("ftpsrv", cfg)[0]:
                TRASH_T[0] = time.time()
                trash_tidy()
            if time.time() - SYS_T[0] > 60 and cfg.get("ps5_ip"):
                SYS_T[0] = time.time()
                threading.Thread(target=sys_sample, daemon=True).start()
            if time.time() - EMU_T[0] > 6 * 3600:
                EMU_T[0] = time.time()
                threading.Thread(target=emu_news, daemon=True).start()
            if time.time() - FORGE_T[0] > 1800:
                FORGE_T[0] = time.time()
                threading.Thread(target=forge_news, daemon=True).start()
            if cfg.get("shots_auto") and time.time() - SHOTS_T[0] > 300 and _svc_ok("ftpsrv", cfg)[0]:
                SHOTS_T[0] = time.time()
                threading.Thread(target=shots_sync, daemon=True).start()
            if time.time() - PLAYED_T[0] > 120 and _svc_ok("ftpsrv", cfg)[0]:
                PLAYED_T[0] = time.time()
                played_poll()
            if cfg.get("ps5_ip") and time.time() - PLD_T[0] > 6 * 3600:
                PLD_T[0] = time.time() - 6 * 3600 + 600          # si Payload Manager no esta, otra vez en 10 min
                if F.PayloadManager(cfg["ps5_ip"]).version(timeout=2):
                    PLD_T[0] = time.time()
                    threading.Thread(target=pld_tick, daemon=True).start()
            if cfg.get("ps5_ip") and time.time() - GUARD_T[0] > 600 and _svc_ok("ftpsrv", cfg)[0]:
                GUARD_T[0] = time.time()
                threading.Thread(target=guard_tick, daemon=True).start()
            if cfg.get("ps5_ip") and _svc_ok("ftpsrv", cfg)[0]:
                threading.Thread(target=crash_tick, daemon=True).start()
            if time.time() - RECOMP["t"] > 6 * 3600:
                threading.Thread(target=recomp_fetch, daemon=True).start()
        except Exception as e:
            print("Vigilancia de la consola:", e)
        time.sleep(15)


DISCOVER_PORTS = ((2121, "FTP"), (1337, "FTP de etaHEN"), (8084, "Payload Manager"), (5905, "BFpilot"), (9021, "cargador de ELF"),
                  (9295, "PS5"))


def _local_ipv4s():
    ips = set()
    # la IP con la que se sale hacia cada sitio (en Android getaddrinfo solo da «localhost», asi que esto es lo que vale)
    for t in ("10.255.255.255", "192.168.1.1", "192.168.0.1", "192.168.43.1", "172.16.0.1", "8.8.8.8"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect((t, 1))
                ips.add(s.getsockname()[0])
            finally:
                s.close()
        except Exception:
            pass
    try:
        for ai in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(ai[4][0])
    except Exception:
        pass
    return [ip for ip in ips if not ip.startswith(("127.", "169.254."))]


def discover_ps5(timeout=0.35, hint=""):
    """Busca la consola en la red de casa: equipos que contesten en los puertos de los payloads o de la PS5.
    hint: la IP de la Wi-Fi que da la app de Android (la red de casa va primero)."""
    from concurrent.futures import ThreadPoolExecutor
    mine = _local_ipv4s()
    hint = [h for h in re.split(r"[,\s]+", hint or "") if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", h)]
    mine = list(dict.fromkeys(hint + mine))
    # primero la Wi-Fi de la app y las redes de casa típicas (192.168…), luego el resto (los datos móviles suelen ser 10.x)
    order = lambda n: (0 if any(h.startswith(n + ".") for h in hint) else 1 if n.startswith("192.168.") else 2 if n.startswith("172.") else 3, n)
    nets = sorted({ip.rsplit(".", 1)[0] for ip in mine}, key=order)[:3]
    hosts = [n + "." + str(k) for n in nets for k in range(1, 255) if n + "." + str(k) not in mine]

    def probe(h):
        found = []
        for port, label in DISCOVER_PORTS:
            try:
                socket.create_connection((h, port), timeout=timeout).close()
                found.append(label)
            except OSError:
                pass
        return h, found
    out = []
    with ThreadPoolExecutor(max_workers=96) as ex:
        for h, found in ex.map(probe, hosts):
            if found:
                out.append({"ip": h, "found": found})
    out.sort(key=lambda x: -len(x["found"]))
    return {"items": out, "nets": [n + ".x" for n in nets]}


PLAYED_FILE = os.path.join(DATA_DIR, "abiertos.json")
PLAYED_LOCK = threading.Lock()
SMP_LOGS = ("/data/shadowmount/debug.log", "/data/shadowmountplus/debug.log")
GAME_EV_RX = re.compile(r"^\[(\d\d):(\d\d):(\d\d)\][^\n]*?\[GAME\] started: ([A-Z]{4}\d{5}) pid=(\d+)", re.M)
GAME_HAND_RX = re.compile(r"^\[(\d\d):(\d\d):(\d\d)\][^\n]*?process handoff: ([A-Z]{4}\d{5})[^\n]*?-> pid=(\d+)", re.M)
GAME_STOP_RX = re.compile(r"^\[(\d\d):(\d\d):(\d\d)\][^\n]*?game stopped: pid=(\d+) title=([A-Z]{4}\d{5})", re.M)


def played_load():
    try:
        with open(PLAYED_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"titles": {}, "seen": [], "open": {}}


def _log_ts(h, m, sec, now):
    """La hora del registro de ShadowMountPlus (sin fecha) -> fecha y hora: hoy, o ayer si aun no ha llegado."""
    t = time.mktime(time.localtime(now)[:3] + (int(h), int(m), int(sec), 0, 0, -1))
    return t - 86400 if t > now + 300 else t


def played_poll():
    """Lee el final del registro de ShadowMountPlus y apunta cuando se abre y se cierra cada titulo
    (para «Abierto hace…» y el tiempo de uso). Solo cuenta desde que PS5 Directo lo mira."""
    cfg = cfg_snapshot()
    now = time.time()

    def read(f):
        for p in SMP_LOGS:
            try:
                size = f.size(p)
            except ftplib.all_errors:
                continue
            if not size:
                continue
            off = max(0, size - 256 * 1024)
            return F.ftp_read(f, p, off, size - off).decode("utf-8", "replace")
        return ""
    try:
        txt = E.Ftp(cfg).call(read)
    except Exception:
        return
    if not txt:
        return
    with PLAYED_LOCK:
        d = played_load()
        seen = set(d.get("seen") or [])
        opened = d.setdefault("open", {})
        titles = d.setdefault("titles", {})
        evs = [(_log_ts(h, m, x, now), "start", tid, pid) for h, m, x, tid, pid in GAME_EV_RX.findall(txt)]
        evs += [(_log_ts(h, m, x, now), "stop", tid, pid) for h, m, x, pid, tid in GAME_STOP_RX.findall(txt)]
        evs += [(_log_ts(h, m, x, now) + 0.5, "hand", tid, pid) for h, m, x, tid, pid in GAME_HAND_RX.findall(txt)]
        changed = False
        for ts, kind, tid, pid in sorted(evs):
            key = "%s|%s|%s|%d" % (kind, tid, pid, int(ts) // 60)
            if key in seen:
                continue
            seen.add(key)
            changed = True
            t = titles.setdefault(tid, {"last": 0, "times": 0, "secs": 0})
            if kind == "start":
                if ts - t.get("last", 0) > 120:      # el mismo arranque sale dos veces (relevo de proceso)
                    t["times"] = t.get("times", 0) + 1
                t["last"] = max(t.get("last", 0), ts)
                opened[tid] = opened.get(tid) or ts
            elif kind == "hand":                     # el titulo sigue abierto con otro proceso
                opened[tid] = opened.get(tid) or ts
                t.setdefault("_hand", 0)
                t.pop("_hand", None)
            else:
                st = opened.pop(tid, None)
                if st and 0 < ts - st < 24 * 3600:
                    t["secs"] = t.get("secs", 0) + int(ts - st)
                # se ha cerrado a los pocos segundos de abrirse (y es reciente): si pasa dos veces seguidas, algo falla
                if st and 0 < ts - st < 45 and now - ts < 15 * 60:
                    sh = [x for x in t.get("short") or [] if now - x < 3600] + [ts]
                    t["short"] = sh[-5:]
                    if len(sh) >= 2 and now - float((CRASH.get("by") or {}).get(tid) or 0) > 600:
                        CRASH.setdefault("by", {})[tid] = now
                        threading.Thread(target=crash_explain, args=(tid, "", ts - st), daemon=True).start()
        if changed:
            d["seen"] = sorted(seen)[-3000:]
            try:
                _save_json(PLAYED_FILE, d)
            except Exception:
                pass


AUTO_LOCK = threading.Lock()


def console_kick():
    """Se ha cortado algo a media faena: mira ya si falta un payload y lo vuelve a cargar, sin esperar a la siguiente ronda."""
    def run():
        time.sleep(2)
        console_auto(min_gap=30)
    if not AUTO_LOCK.locked() and SETTINGS.get("auto_payloads", True):
        threading.Thread(target=run, daemon=True).start()


E.ON_LOST = console_kick


def console_auto(min_gap=0):
    """_console_auto, una sola a la vez."""
    if AUTO_LOCK.acquire(blocking=False):
        try:
            _console_auto(min_gap)
        finally:
            AUTO_LOCK.release()


def _console_auto(min_gap=0):
    """Al abrir PS5 Directo: si falta ftpsrv o BFpilot y Payload Manager esta abierto en la consola,
    los inicia solo (solo los que no esten ya en marcha: nunca dos veces lo mismo). Si ni siquiera estan
    instalados (por ejemplo, tras restablecer la consola), los instala por la red desde su GitHub y los inicia: sin
    pendrive y sin tocar la carga automatica. Son los dos que necesita PS5 Directo y no tocan el kernel."""
    with LOCK:
        on = SETTINGS.get("auto_payloads", True)
    if not on:
        return
    try:
        st = console_status()
    except Exception as e:
        print("Comprobación de la consola:", e)
        return
    done = []
    if not st["pm"]["present"]:
        done = _console_auto_elf(st, min_gap)
    else:
        for it in st["items"]:
            if it["state"] != "stuck":
                STUCK.pop(it["id"], None)
            elif it["pids"] and not console_in_use():     # colgado (tres veces seguidas y sin nada en marcha): se reinicia solo
                n, t = STUCK.get(it["id"], (0, 0.0))
                STUCK[it["id"]] = (n + 1, t)
                if n + 1 >= 3 and time.time() - t > 600:
                    STUCK[it["id"]] = (0, time.time())
                    try:
                        r = console_fix(it["id"], "restart", auto=True)
                        done.append({"id": it["id"], "name": it["name"], "up": r.get("up"), "installed": False})
                    except Exception as e:
                        done.append({"id": it["id"], "name": it["name"], "error": str(e)})
            if it["ok"] or it["state"] != "off":
                continue
            if min_gap and time.time() - AUTO_TRIED.get(it["id"], 0) < min_gap:
                continue
            if it.get("slot") and PLS.launch_blocked(it["slot"]):
                continue                    # la ultima carga no se sabe si llego: no se repite sola
            AUTO_TRIED[it["id"]] = time.time()
            try:
                r = console_fix(it["id"], "start" if it["installed"] else "install", auto=True)
                done.append({"id": it["id"], "name": it["name"], "up": r.get("up"), "installed": not it["installed"]})
            except Exception as e:
                done.append({"id": it["id"], "name": it["name"], "error": str(e)})
        cfg = cfg_snapshot()
        if not _svc_ok("ftpsrv", cfg)[0]:
            ftp_autoport(cfg)           # ftpsrv no arranca, pero la consola tiene otro FTP (el de etaHEN)
    # el motivo de un intento fallido se conserva mientras siga faltando (esta pasada puede no haber reintentado)
    old, ids = CONSOLE["auto"] or {}, {d["id"] for d in done}
    off = {i["id"] for i in st["items"] if not i["ok"]}
    kept = [d for d in old.get("done") or [] if d["id"] not in ids and d["id"] in off and not d.get("up")]
    CONSOLE["auto"] = {"t": time.time() if done or not kept else old["t"], "done": done + kept}
    if done:
        ok = [d["name"] for d in done if d.get("up")]
        if ok:
            notify("info", ("Iniciado desde Payload Manager: %s" if st["pm"]["present"] else
                            "Cargado en la consola: %s") % ", ".join(ok), "")


STUCK = {}          # payload -> (veces seguidas que se ha visto colgado, cuándo se reinició solo)
ELF_TRIES = {}      # payload -> veces que se ha mandado solo al cargador de ELF sin que llegase a contestar
ELF_MAX_TRIES = 2


def _console_auto_elf(st, min_gap=0):
    """Sin Payload Manager (etaHEN, elfldr…): el FTP de etaHEN vale tal cual; lo que falte se manda al cargador de ELF
    de la consola si acepta la red (9021). Como ahí no se puede mirar si ya está en marcha, no se insiste: dos veces
    como mucho hasta que conteste (o hasta que el cargador desaparezca: la consola se ha reiniciado)."""
    cfg = cfg_snapshot()
    items = {i["id"]: i for i in st["items"]}
    if "ftpsrv" in items and not items["ftpsrv"]["ok"] and ftp_autoport(cfg):
        items["ftpsrv"].update(ok=True, state="ok")
    done = []
    if not st.get("loader"):
        ELF_TRIES.clear()
        return done
    for pid, it in items.items():
        if it["ok"]:
            ELF_TRIES.pop(pid, None)
            continue
        if it["state"] != "off" or ELF_TRIES.get(pid, 0) >= ELF_MAX_TRIES or \
                (min_gap and time.time() - AUTO_TRIED.get(pid, 0) < min_gap) or PLS.launch_blocked("elf:" + pid):
            continue
        AUTO_TRIED[pid] = time.time()
        try:
            F.fetch_payload(pid, DATA_DIR, log=print)
        except Exception as e:                  # no se ha podido bajar: no se ha mandado nada, no gasta intento
            done.append({"id": pid, "name": it["name"], "error": str(e)})
            continue
        ELF_TRIES[pid] = ELF_TRIES.get(pid, 0) + 1
        try:
            r = payload_send(pid=pid, auto=True, older=ELF_TRIES[pid] > 1)
            done.append({"id": pid, "name": it["name"], "up": r.get("up"), "installed": False})
        except Exception as e:
            done.append({"id": pid, "name": it["name"], "error": str(e)})
    return done


def _pld_key(name):
    """Nombre de un payload sin versión ni signos, para comparar: «OmniPad-CE_v0.9.elf» -> omnipadce."""
    n = re.sub(r"(?i)\.(elf|bin)$", "", name or "")
    return re.sub(r"[^a-z0-9]", "", re.split(r"[_\-. ][vV]?\d", n, maxsplit=1)[0].lower())


def pm_installed(p, items):
    """Lo que hay en Payload Manager de ese payload de Descubrir, el más nuevo primero."""
    keys = {_pld_key(p.get("name")), _pld_key((p.get("repo") or "").split("/")[-1])} - {""}
    hits = [x for x in items if {_pld_key(x.get("filename")), _pld_key(x.get("name"))} & keys]
    return sorted(hits, key=functools.cmp_to_key(lambda a, b: F.pm_compare(F._pm_item_version(b), F._pm_item_version(a))))


def pm_overview(cfg):
    """(payloads, los que se cargan solos) de Payload Manager, o (None, set()) si no está abierto."""
    try:
        if not cfg.get("ps5_ip") or not _port_open(cfg["ps5_ip"], F.PLDMGR_PORT, 1.2):
            return None, set()
        pm = F.PayloadManager(cfg["ps5_ip"])
        return pm.payloads(), {e["key"] for e in PS.parse_autoload(pm.config().get("AUTOLOAD_LIST") or "") if e["delay"] is None}
    except Exception:
        return None, set()


def extra_payload_keep(pid, mode, confirm=False):
    """Desde Descubrir, sin iniciarlo: «keep» lo deja en Payload Manager para cuando quieras; «auto» además lo pone en
    la carga automática (si ya estaba otra versión suya, ocupa su sitio) y «noauto» lo quita de ella."""
    p = next((x for x in F.EXTRA_PAYLOADS if x["id"] == pid), None)
    if not p:
        raise E.PipeError("Payload desconocido")
    pm = pls_pm()
    if mode == "noauto":
        on = {e["key"] for e in PS.parse_autoload(pm.config().get("AUTOLOAD_LIST") or "")}
        for x in pm_installed(p, pm.payloads()):
            if x.get("slot") in on:
                pls_autoload_remove(x["slot"])
        return {"name": p["name"], "mode": mode}
    path, tag = F.fetch_payload(pid, DATA_DIR, log=print)
    with open(path, "rb") as fh:
        data = fh.read(64 * 1024 * 1024)
    name = "%s_%s.elf" % (p["name"].replace(" ", "_"), re.sub(r"[^\w.-]", "_", tag or ""))
    c = PS.classify(p["name"], tag or "", name, _pls_fw())
    if mode == "auto" and c["experimental"] and not confirm:
        raise PS.NeedsConfirm(c)
    r = PLS.pm_install(pm, name, data, {"name": p["name"], "version": tag, "source": "github:" + p["repo"], "fw": _pls_fw()},
                       allow_experimental=True, fw=_pls_fw(), no_ftp_ok=True)
    if mode == "auto":
        if not r.get("slot"):
            raise E.PipeError("Payload Manager no muestra %s después de instalarlo" % p["name"])
        cur = PS.parse_autoload(pm.config().get("AUTOLOAD_LIST") or "")
        mine = {x.get("slot") for x in pm_installed(p, pm.payloads())} - {r["slot"]}
        old = next((e["key"] for e in cur if e["key"] in mine), None)
        if any(e["key"] == r["slot"] for e in cur):
            pass
        elif old:
            PLS.pm_set_autoload(pm, PS.join_autoload([dict(e, key=r["slot"]) if e["key"] == old else e for e in cur]),
                                reason="nueva versión de %s (%s)" % (p["name"], tag), raw_reader=_pls_raw_text,
                                allow_experimental=confirm, fw=_pls_fw())
        else:
            pls_autoload_add(r["slot"], confirm=confirm)
    return {"name": p["name"], "tag": tag, "mode": mode, "same": bool(r.get("same"))}


def extra_payload(pid, action, force=False):
    """PS5 Dump Forge (y otros) en la consola: 'status' mira si su web contesta; 'send' lo baja de GitHub y lo
    inicia (con Payload Manager si esta abierto, si no por el cargador de ELF)."""
    cfg = cfg_snapshot()
    p = next((x for x in F.EXTRA_PAYLOADS if x["id"] == pid), None)
    if not p:
        raise E.PipeError("Payload desconocido")
    host = E.clean_host(cfg.get("ps5_ip") or "")[0]
    url = "http://%s:%d" % (host, p["port"]) if p.get("port") else ""
    if action == "send":
        path, tag = F.fetch_payload(pid, DATA_DIR, log=print)
        pm = F.PayloadManager(cfg["ps5_ip"])
        with open(path, "rb") as fh:
            data = fh.read(64 * 1024 * 1024)
        meta = {"name": p["name"], "version": tag, "source": "github:" + p["repo"], "fw": _pls_fw()}
        if pm.version():
            name = "%s_%s.elf" % (p["name"].replace(" ", "_"), re.sub(r"[^\w.-]", "_", tag or ""))
            r = PLS.pm_install(pm, name, data, meta, allow_experimental=True, fw=_pls_fw(), no_ftp_ok=True)
            hit = next((x for x in pm.payloads() if x.get("slot") == r.get("slot")), None)
            if not hit:
                raise E.PipeError("Payload Manager no muestra %s después de instalarlo" % p["name"])
            PLS.launch(hit["slot"], _pm_launch_fn(pm, hit["slot"]), dict(meta, filename=name), force=force)
        elif _port_open(cfg["ps5_ip"], cfg.get("elf_port") or 9021):
            chk = PS.elf_check(data)
            if not chk["ok"]:
                raise E.PipeError("El .elf no es válido: " + "; ".join(chk["errors"]))
            port = int(cfg.get("elf_port") or 9021)
            PLS.launch("elf:" + pid, lambda: (F.send_elf(cfg["ps5_ip"], port, data), "ok")[1],
                       dict(meta, sha256=PS.sha256(data)), force=force)
        else:
            raise E.PipeError("Abre Payload Manager en la consola (o un cargador de ELF en el puerto 9021) y vuelve a probar.")
        if not p.get("port"):
            return {"running": False, "sent": True, "url": "", "tag": tag, "name": p["name"]}
        t0 = time.time()
        while time.time() - t0 < 30 and not _port_open(cfg["ps5_ip"], p["port"], 1.5):
            time.sleep(1.5)
        return {"running": _port_open(cfg["ps5_ip"], p["port"], 1.5), "url": url, "tag": tag, "name": p["name"]}
    if not p.get("port"):
        return {"running": False, "url": "", "name": p["name"]}
    return {"running": _port_open(cfg["ps5_ip"], p["port"], 1.5), "url": url, "name": p["name"]}


# ---------------------------------------------------------------------------
# Apagar, reiniciar o poner en reposo la consola: con Prospero Manager (notmaj0r/ProsperoMgr, puerto 7070), que lo
# hace con las funciones de la propia consola. Si no está abierto, PS5 Directo lo inicia (Payload Manager o ELF).
# ---------------------------------------------------------------------------
POWER_ACTS = ("standby", "reboot", "shutdown")


def power_busy():
    """Lo que está escribiendo en la consola ahora mismo (apagarla a medias puede dañar lo que se escribe)."""
    out = []
    with LOCK:
        n = sum(1 for j in JOBS if j["status"] in ("comprobando", "enviando", "convirtiendo", "extrayendo", "colocando"))
    if n:
        out.append("%d envío%s" % (n, "" if n == 1 else "s"))
    if BK.get("busy"):
        out.append("una copia de seguridad")
    if FMOP.get("busy"):
        out.append("una operación en Archivos de la consola")
    try:
        if PLS.s.journal():
            out.append("un cambio de payload")
    except Exception:
        pass
    return out


def ps5_power(action, force=False):
    if action not in POWER_ACTS:
        raise E.PipeError("Acción desconocida")
    w = power_busy()
    if w and not force:
        return {"ask": "busy", "what": ", ".join(w), "items": w}
    cfg = cfg_snapshot()
    ip = cfg.get("ps5_ip") or ""
    if not ip:
        raise E.PipeError("Falta la IP de la PS5: ponla en Ajustes")
    started = False
    if not _port_open(ip, 7070, 1.5):
        r = extra_payload("prosperomgr", "send")      # lo baja de su GitHub y lo abre
        started = True
        if not r.get("running"):
            raise E.PipeError("Prospero Manager no ha arrancado en la consola. Ábrelo con Payload Manager y vuelve a probar.")
    host = E.clean_host(ip)[0]
    before = _pm_power_lines(host, action)
    req = urllib.request.Request("http://%s:7070/api/power" % host, method="POST",
                                 data=json.dumps({"action": action}).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            j = json.loads(r.read(4096).decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        raise E.PipeError("Prospero Manager no ha aceptado la orden (HTTP %d). Actualízalo desde Descubrir." % e.code)
    except Exception as e:
        raise E.PipeError("No he podido hablar con Prospero Manager (%s)" % E.net_reason(e))
    if not j.get("ok"):
        raise E.PipeError("Prospero Manager no lo ha hecho: %s" % (j.get("error") or "sin motivo"))
    print("Consola: %s (Prospero Manager%s)" % (action, ", recién abierto" if started else ""))
    # Prospero Manager contesta «ok» al momento y hace la orden 800 ms después: lo que diga la consola solo queda en
    # su registro. Se lee ahí; si la consola dice que no, se avisa (antes salía «hecho» aunque no se apagara).
    rc, why = _pm_power_rc(host, action, before)
    if rc is not None and rc != "0x0":
        raise E.PipeError(POWER_FAIL.get(action, "La consola no lo ha hecho") + " (la consola contesta %s%s). "
                          "No ha pasado nada: puedes hacerlo desde el mando, o actualizar Prospero Manager en Descubrir "
                          "y probar otra vez." % (rc, ": " + why if why else ""))
    threading.Thread(target=_power_watch, args=(host, action), daemon=True).start()
    return {"action": action, "started": started, "confirmed": rc == "0x0"}


POWER_FAIL = {"shutdown": "La consola no se ha apagado", "standby": "La consola no se ha puesto en reposo",
              "reboot": "La consola no se ha reiniciado"}


def _pm_logs(host, timeout=3):
    with urllib.request.urlopen("http://%s:7070/api/logs" % host, timeout=timeout) as r:
        return json.loads(r.read(512 * 1024).decode("utf-8", "replace") or "{}").get("lines") or []


def _pm_power_lines(host, action):
    """Cuántas respuestas a esta orden hay ya en el registro de Prospero Manager (para leer solo la nueva)."""
    try:
        return sum(1 for ln in _pm_logs(host) if ("Power %s returned" % action) in ln)
    except Exception:
        return None


def _pm_power_rc(host, action, before, wait=5.0):
    """(código que devolvió la consola, motivo) o (None, "") si no se sabe (se apagó antes de leerlo, o es un
    Prospero Manager viejo sin registro)."""
    if before is None:
        return None, ""
    rx = re.compile(r"Power %s returned (0x[0-9a-fA-F]+)" % re.escape(action))
    end = time.time() + wait
    while time.time() < end:
        time.sleep(0.6)
        try:
            lines = _pm_logs(host, 2)
        except Exception:
            return None, ""                              # ya no contesta: lo normal si se ha apagado
        hits = [ln for ln in lines if rx.search(ln)]
        if len(hits) > before:
            rc = rx.search(hits[-1]).group(1).lower()
            i = lines.index(hits[-1])
            why = ""
            for ln in lines[max(0, i - 3):i]:
                if "not found" in ln:
                    why = "a esta versión de Prospero Manager le falta la función de la consola para hacerlo"
            return rc, why
    return None, ""


def _power_watch(host, action):
    """Por si acaso: si a los 60 s la consola sigue contestando igual (apagar o reposo), se avisa."""
    if action not in ("shutdown", "standby"):
        return
    ftp = int(cfg_snapshot().get("ftp_port") or 2121)
    for _ in range(30):
        time.sleep(2)
        if not (_port_open(host, 7070, 1.5) or _port_open(host, ftp, 1.5)):
            print("Consola: %s hecho (ya no contesta)" % action)
            return
    notify("warn", POWER_FAIL[action], "Ha pasado un minuto y la consola sigue contestando. Puede que tenga algo "
           "abierto que no la deja, o que Prospero Manager no lo haya conseguido. Hazlo desde el mando si hace falta.",
           key="power:" + action)


# ---------------------------------------------------------------------------
# Encender desde reposo. La PS5 dormida solo escucha la señal de «despertar» de Remote Play (UDP 9302), y solo la
# acepta con la clave de un dispositivo que hayas vinculado con ella. PS5 Directo no vincula nada (eso lo hace
# chiaki-ng, una vez): lee esa clave del chiaki-ng de este PC, la guarda, y la deja también en la consola
# (/data/ps5directo/encender.json) para que el móvil u otro PC puedan encenderla sin tener chiaki-ng.
# ---------------------------------------------------------------------------
DDP_PORT = 9302
DDP_VER = "00030010"
PS5_WAKE_PATH = "/data/ps5directo/encender.json"


def _qt_unescape(v):
    """Valor @ByteArray(...) de un .conf de Qt (con sus escapes \\x.., \\0, \\n...) -> bytes."""
    v = v.strip()
    if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
        v = v[1:-1]
    out, i = bytearray(), 0
    simple = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, '"': 34, "\\": 92, "'": 39, "?": 63}
    while i < len(v):
        c = v[i]
        if c == "\\" and i + 1 < len(v):
            n = v[i + 1]
            if n in "xX":
                j = i + 2
                while j < len(v) and v[j] in "0123456789abcdefABCDEF":
                    j += 1
                out.append(int(v[i + 2:j] or "0", 16) & 255)
                i = j
                continue
            if n in "01234567":
                j = i + 1
                while j < len(v) and j < i + 4 and v[j] in "01234567":
                    j += 1
                out.append(int(v[i + 1:j], 8) & 255)
                i = j
                continue
            out.append(simple.get(n, ord(n) & 255))
            i += 2
            continue
        out.extend(c.encode("latin-1", "replace"))
        i += 1
    return bytes(out)


def _qt_bytes(v):
    """Lo que Qt guarda para un QByteArray (texto «@ByteArray(...)», REG_BINARY o datos de plist) -> bytes."""
    if isinstance(v, (bytes, bytearray)):
        b = bytes(v)
        try:                                           # el registro de Windows lo guarda como texto UTF-16
            t = b.decode("utf-16-le")
            if t.startswith("@ByteArray("):
                return t[len("@ByteArray("):].rstrip("\x00").rstrip(")").encode("latin-1", "replace")
        except UnicodeDecodeError:
            pass
        return b
    v = str(v or "")
    if v.startswith('"') and v.endswith('"'):
        v = v[1:-1]
    if v.startswith("@ByteArray(") and v.endswith(")"):
        return _qt_unescape(v[len("@ByteArray("):-1])
    return v.encode("latin-1", "replace")


def _rp_from_flat(flat, src):
    """flat: {"registered_hosts/1/rp_regist_key": valor, ...} -> vínculos con su clave de encendido."""
    hosts = {}
    for k, v in flat.items():
        m = re.match(r"^registered_hosts[/\\.](\d+)[/\\.](\w+)$", k)
        if m:
            hosts.setdefault(m.group(1), {})[m.group(2)] = v
    out = []
    for h in hosts.values():
        key = _qt_bytes(h.get("rp_regist_key")).split(b"\x00")[0]
        mac = _qt_bytes(h.get("server_mac"))
        try:
            cred = int(key.decode("ascii"), 16) if key and len(key) <= 8 else 0
        except ValueError:
            cred = 0
        if not cred:
            continue
        tgt = str(h.get("target") or "")
        out.append({"nick": str(h.get("server_nickname") or "").strip('"')[:60], "mac": mac.hex().upper() if len(mac) == 6 else "",
                    "cred": str(cred), "ps5": not tgt or (tgt.lstrip("-").isdigit() and int(tgt) >= 1000000), "src": src})
    return out


def _ini_flat(path):
    flat, sect = {}, ""
    with open(path, encoding="utf-8", errors="replace") as fh:
        for ln in fh:
            ln = ln.rstrip("\r\n")
            if ln.startswith("[") and ln.endswith("]"):
                sect = ln[1:-1]
            elif "=" in ln and sect == "registered_hosts":
                k, v = ln.split("=", 1)
                flat["registered_hosts/" + k.strip().replace("\\\\", "/").replace("\\", "/")] = v.strip()
    return flat


def chiaki_regs():
    """Los vínculos de Remote Play que tiene el chiaki-ng de este PC (todos sus perfiles)."""
    import glob
    out = []
    home = os.path.expanduser("~")
    if os.name == "nt":
        try:
            import winreg
            root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Chiaki")
            i = 0
            while True:
                try:
                    prof = winreg.EnumKey(root, i)
                except OSError:
                    break
                i += 1
                if not prof.lower().startswith("chiaki"):
                    continue
                flat = {}
                try:
                    rh = winreg.OpenKey(root, prof + r"\registered_hosts")
                except OSError:
                    continue
                j = 0
                while True:
                    try:
                        idx = winreg.EnumKey(rh, j)
                    except OSError:
                        break
                    j += 1
                    try:
                        hk = winreg.OpenKey(rh, idx)
                        k = 0
                        while True:
                            try:
                                name, val, _t = winreg.EnumValue(hk, k)
                            except OSError:
                                break
                            k += 1
                            flat["registered_hosts/%s/%s" % (idx, name)] = val
                    except OSError:
                        pass
                out += _rp_from_flat(flat, "chiaki-ng (%s)" % prof)
        except OSError:
            pass
        for d in (os.environ.get("APPDATA") or "", os.environ.get("LOCALAPPDATA") or ""):   # versiones portables
            for pth in glob.glob(os.path.join(d, "Chiaki", "Chiaki*.ini")) if d else []:
                try:
                    out += _rp_from_flat(_ini_flat(pth), pth)
                except OSError:
                    pass
    elif sys.platform == "darwin":
        import plistlib
        for pth in glob.glob(os.path.join(home, "Library", "Preferences", "com.chiaki.Chiaki*.plist")):
            try:
                with open(pth, "rb") as fh:
                    d = plistlib.load(fh)
            except Exception:
                continue
            flat = {}

            def walk(x, pre):
                if isinstance(x, dict):
                    for k2, v2 in x.items():
                        walk(v2, (pre + "/" if pre else "") + str(k2))
                elif isinstance(x, list):
                    for n2, v2 in enumerate(x, 1):
                        walk(v2, pre + "/" + str(n2))
                else:
                    flat[pre.replace(".", "/")] = x
            walk(d, "")
            out += _rp_from_flat(flat, pth)
    else:
        for base in (os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"),
                     os.path.join(home, ".var", "app", CHIAKI_FLATPAK, "config")):
            for pth in glob.glob(os.path.join(base, "Chiaki", "Chiaki*.conf")):
                try:
                    out += _rp_from_flat(_ini_flat(pth), pth)
                except OSError:
                    pass
    seen, uniq = set(), []
    for x in out:
        if x["cred"] not in seen:
            seen.add(x["cred"])
            uniq.append(x)
    return uniq


def ps5_ddp(ip, timeout=1.2):
    """Pregunta a la consola cómo está (sin entrar en ella): {"state": "on"|"rest", "id", "name"} o None si no responde."""
    host = E.clean_host(ip)[0]
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.settimeout(timeout)
        s.sendto(("SRCH * HTTP/1.1\ndevice-discovery-protocol-version:%s\n" % DDP_VER).encode(), (host, DDP_PORT))
        data, _a = s.recvfrom(4096)
    except OSError:
        return None
    finally:
        s.close()
    t = data.decode("utf-8", "replace").splitlines()
    if not t or not t[0].startswith("HTTP/"):
        return None
    hd = {}
    for ln in t[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            hd[k.strip().lower()] = v.strip()
    code = (t[0].split() + ["", ""])[1]
    return {"state": "on" if code == "200" else "rest" if code == "620" else code, "id": hd.get("host-id", "").upper(),
            "name": hd.get("host-name", "")}


def _wake_pick(regs, info):
    if not regs:
        return None
    if info and info.get("id"):
        for r in regs:
            if r.get("mac") and r["mac"] == info["id"]:
                return r
    ps5 = [r for r in regs if r.get("ps5")]
    if len(ps5) == 1:
        return ps5[0]
    if info and info.get("name"):
        for r in regs:
            if r.get("nick") and r["nick"] == info["name"]:
                return r
    return (ps5 or regs)[0] if len(regs) == 1 else None


def wake_learn(info=None):
    """Busca la clave de encendido (chiaki-ng de este PC) y la guarda. Devuelve la guardada (o None)."""
    try:
        regs = chiaki_regs()
    except Exception as e:
        print("No pude leer chiaki-ng: %s" % e)
        regs = []
    cur = SETTINGS.get("rp_wake") or {}
    if cur.get("cred") and not regs:
        return cur
    r = _wake_pick(regs, info)
    if r and (r["cred"] != cur.get("cred") or (r.get("mac") and r["mac"] != cur.get("mac"))):
        with LOCK:
            SETTINGS["rp_wake"] = {"cred": r["cred"], "mac": r.get("mac", ""), "nick": r.get("nick", ""), "t": time.time()}
        save_settings()
        return SETTINGS["rp_wake"]
    return cur if cur.get("cred") else None


def wake_sync(f):
    """Con la consola despierta: comparte la clave de encendido entre este equipo y la consola (gana la más nueva)."""
    cur = SETTINGS.get("rp_wake") or {}
    buf = bytearray()
    try:
        f.retrbinary("RETR " + PS5_WAKE_PATH, buf.extend, 65536)
        con = json.loads(bytes(buf).decode("utf-8", "replace") or "{}")
    except Exception:
        con = {}
    if not isinstance(con, dict):
        con = {}
    if con.get("cred") and float(con.get("t") or 0) > float(cur.get("t") or 0):
        with LOCK:
            SETTINGS["rp_wake"] = {k: con.get(k) for k in ("cred", "mac", "nick", "t")}
        save_settings()
    elif cur.get("cred") and (con.get("cred") != cur.get("cred") or con.get("mac") != cur.get("mac")):
        try:
            try:
                f.mkd(WORK_ROOT)
            except ftplib.all_errors:
                pass
            f.storbinary("STOR " + PS5_WAKE_PATH, io.BytesIO(json.dumps(cur).encode("utf-8")))
        except ftplib.all_errors as e:
            print("No pude guardar la clave de encendido en la consola: %s" % e)


def wake_info():
    ip = SETTINGS.get("ps5_ip") or ""
    info = ps5_ddp(ip) if ip else None
    w = None if PHONE else wake_learn(info)
    w = w or (SETTINGS.get("rp_wake") or None)
    opened = []
    if (info or {}).get("state") == "on":
        try:
            for tid in list(open_titles(12 * 3600))[:3]:
                opened.append((_lib_path_for(tid)[1] or tid)[:60])
        except Exception:
            pass
    return {"open": opened,
            "state": (info or {}).get("state") or "", "name": (info or {}).get("name") or "", "ready": bool(w and w.get("cred")),
            "nick": (w or {}).get("nick") or "", "phone": PHONE}


def ps5_wake(wait=45):
    ip = SETTINGS.get("ps5_ip") or ""
    if not ip:
        raise E.PipeError("Falta la IP de la PS5: ponla en Ajustes")
    info = ps5_ddp(ip)
    if info and info.get("state") == "on":
        return {"already": True}
    w = (None if PHONE else wake_learn(info)) or SETTINGS.get("rp_wake") or {}
    if not w.get("cred"):
        raise E.PipeError("noreg")
    host = E.clean_host(ip)[0]
    pkt = ("WAKEUP * HTTP/1.1\nclient-type:vr\nauth-type:R\nmodel:w\napp-type:r\nuser-credential:%s\n"
           "device-discovery-protocol-version:%s\n" % (w["cred"], DDP_VER)).encode()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for _i in range(3):
            s.sendto(pkt, (host, DDP_PORT))
            time.sleep(0.3)
    except OSError as e:
        raise E.PipeError("No he podido mandar la señal de encendido (%s)" % E.net_reason(e))
    finally:
        s.close()
    t0 = time.time()
    while time.time() - t0 < wait:
        time.sleep(2)
        st = ps5_ddp(ip)
        if st and st.get("state") == "on":
            print("Consola: encendida desde reposo")
            return {"woke": True, "secs": int(time.time() - t0)}
    if info is None:
        raise E.PipeError("La consola no responde: si está apagada del todo (no en reposo) hay que encenderla con su botón. "
                          "Si está en reposo, mira que tenga «Permitir encender la PS5 desde la red» activado.")
    raise E.PipeError("He mandado la señal pero no se ha despertado. Mira en la PS5 que esté activado «Permitir encender la PS5 "
                      "desde la red» y «Mantener la conexión a internet» en reposo, y que el vínculo de chiaki-ng sea de esta consola.")


# ---------------------------------------------------------------------------
# AMPR de los títulos empaquetados (zstd o LZ4 de PS5 Dump Forge): cada uno lleva su propio libSceAmpr.sprx
# (ampr-emu-ng) en fakelib, de la versión que traía Forge al convertirlo. Si un título falla, suele bastar con poner
# la última versión de ampr-emu-ng (quer3q/ampr-emu-ng): PS5 Directo la compara y la cambia (dejando .bak).
# ---------------------------------------------------------------------------
AMPR_REPO = "quer3q/ampr-emu-ng"


def _ampr_ver(data):
    m = re.search(rb"ampr-emu-ng (\d+\.\d+\.\d+)", data or b"")
    return m.group(1).decode() if m else ""


def ampr_scan():
    """Los títulos de la consola que llevan ampr-emu-ng en su fakelib, con su versión, y la última que hay."""
    cfg = cfg_snapshot()
    tag, latest = "", ""
    try:
        latest = ampr_latest()[0]
        tag = "v" + latest
    except Exception as e:
        print("ampr-emu-ng: %s" % e)
    lib = lib_load().get("titles") or {}

    def go(f):
        out = []
        for base in ("/data/homebrew", "/mnt/ext0/homebrew", "/mnt/ext1/homebrew", "/mnt/usb0/homebrew", "/mnt/usb1/homebrew"):
            try:
                ents = E.ftp_listdir(f, base)
            except Exception:
                continue
            for n, isdir in ents:
                if not isdir:
                    continue
                for fl in ("fakelib", "fakelib2"):
                    path = "%s/%s/%s/libSceAmpr.sprx" % (base, n, fl)
                    buf = bytearray()
                    try:
                        f.retrbinary("RETR " + path, buf.extend, 65536)
                    except ftplib.all_errors:
                        continue
                    ver = _ampr_ver(bytes(buf))
                    tid = E.title_id(n) or n
                    name = ((lib.get(tid) or {}).get("title") or n) if isinstance(lib.get(tid), dict) else n
                    out.append({"path": path, "folder": "%s/%s" % (base, n), "tid": tid, "name": name, "ver": ver,
                                "ng": bool(ver), "size": len(buf)})
        return out
    items = E.Ftp(cfg).call(go)
    for x in items:
        x["old"] = bool(x["ver"] and latest and _ver_tuple(x["ver"]) < _ver_tuple(latest))
    return {"latest": latest, "tag": tag, "items": items}


_AMPR = {"t": 0.0, "ver": "", "data": b""}


def ampr_latest():
    """(versión, bytes) de la última ampr-emu-ng, comprobada con su SHA256SUMS. Se guarda en el PC 6 horas."""
    if _AMPR["data"] and time.time() - _AMPR["t"] < 6 * 3600:
        return _AMPR["ver"], _AMPR["data"]
    d = os.path.join(DATA_DIR, "ampr")
    try:
        tag, assets = F.github_release(AMPR_REPO)
        lib_a = next((a for a in assets if a.get("name") == "libSceAmpr.sprx"), None)
        sums = next((a for a in assets if a.get("name") == "SHA256SUMS"), None)
        if not lib_a:
            raise E.PipeError("La última versión de ampr-emu-ng (%s) no trae libSceAmpr.sprx" % tag)
        data = F.http_get(lib_a["browser_download_url"], 8 * 1024 * 1024)
        if sums:
            txt = F.http_get(sums["browser_download_url"], 65536).decode("utf-8", "replace")
            want = next((ln.split()[0].lower() for ln in txt.splitlines() if ln.strip().endswith(" libSceAmpr.sprx")
                         or ln.strip().endswith("*libSceAmpr.sprx")), "")
            if want and hashlib.sha256(data).hexdigest() != want:
                raise E.PipeError("La descarga de ampr-emu-ng no coincide con su suma de comprobación: no he cambiado nada")
        ver = _ampr_ver(data)
        if not ver:
            raise E.PipeError("Lo descargado no parece ampr-emu-ng: no he cambiado nada")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "libSceAmpr.sprx"), "wb") as fh:
            fh.write(data)
        _AMPR.update(t=time.time(), ver=ver, data=data)
    except Exception:
        try:                                   # sin internet: la última que se bajó
            with open(os.path.join(d, "libSceAmpr.sprx"), "rb") as fh:
                data = fh.read()
            if _ampr_ver(data) and not _AMPR["data"]:
                _AMPR.update(t=time.time() - 5 * 3600, ver=_ampr_ver(data), data=data)
                return _AMPR["ver"], _AMPR["data"]
        except OSError:
            pass
        raise
    return _AMPR["ver"], _AMPR["data"]


def ampr_freshen_dir(folder, log=print):
    """Al convertir en el PC: si Forge ha metido una ampr-emu-ng más vieja que la última, se cambia antes de enviar."""
    if not SETTINGS.get("ampr_auto", True) or not os.path.isdir(folder):
        return
    for fl in ("fakelib", "fakelib2"):
        p = os.path.join(folder, fl, "libSceAmpr.sprx")
        if not os.path.isfile(p):
            continue
        with open(p, "rb") as fh:
            cur = _ampr_ver(fh.read())
        if not cur:
            continue                           # otro runtime (ampr_emu): no se toca
        try:
            ver, data = ampr_latest()
        except Exception as e:
            log("AMPR: no he podido mirar la última ampr-emu-ng (%s); se queda la %s" % (e, cur))
            return
        if _ver_tuple(cur) < _ver_tuple(ver):
            with open(p + ".tmp", "wb") as fh:
                fh.write(data)
            os.replace(p + ".tmp", p)
            log("AMPR: pongo ampr-emu-ng %s (PS5 Dump Forge traía la %s)" % (ver, cur))


def _ftp_swap(f, path, data, old):
    """Escribe al lado y renombra encima (un título abierto no se queda con el archivo a medias)."""
    f.storbinary("STOR " + path + ".bak", io.BytesIO(old))
    f.storbinary("STOR " + path + ".new", io.BytesIO(data))
    chk = bytearray()
    f.retrbinary("RETR " + path + ".new", chk.extend, 65536)
    if bytes(chk) != data:
        try:
            f.delete(path + ".new")
        except ftplib.all_errors:
            pass
        return False
    try:
        f.rename(path + ".new", path)
    except ftplib.all_errors:
        # sin renombrar encima: se aparta el actual y se pone el nuevo; si falla, vuelve el de antes (nunca se
        # escribe directamente encima, que dejaria el archivo a medias si se corta)
        try:
            f.rename(path, path + ".old")
        except ftplib.all_errors:
            try:
                f.delete(path + ".new")
            except ftplib.all_errors:
                pass
            return False
        try:
            f.rename(path + ".new", path)
        except ftplib.all_errors:
            f.rename(path + ".old", path)
            try:
                f.delete(path + ".new")
            except ftplib.all_errors:
                pass
            return False
        try:
            f.delete(path + ".old")
        except ftplib.all_errors:
            pass
    return True


def ampr_auto_console():
    """Cada 6 h (si está activado): pone la última ampr-emu-ng en los títulos de la consola que la tienen vieja."""
    if not SETTINGS.get("ampr_auto", True) or not (SETTINGS.get("ps5_ip") or ""):
        return
    try:
        r = ampr_scan()
    except Exception:
        return
    old = [x["path"] for x in r["items"] if x.get("old")]
    if not old:
        return
    # ¿alguno que ya pusimos al día ha vuelto a una versión vieja? Eso lo hace otro programa al arrancar el título,
    # casi siempre ShadowMountPlus con su opción de actualizar el fakelib: se avisa para que la quite.
    put = SETTINGS.get("ampr_set") or {}
    back = [x for x in r["items"] if x.get("old") and put.get(x["path"]) and x.get("ver")
            and _ver_tuple(x["ver"]) < _ver_tuple(put[x["path"]])]
    if back:
        names = ", ".join(sorted({x["name"] for x in back}))[:300]
        notify("warn", "Algo vuelve a poner una ampr-emu-ng vieja",
               "En %s puse la %s y ahora vuelve a estar la %s. Suele ser ShadowMountPlus actualizando el fakelib al "
               "montar: quita esa opción en su configuración (la 1.7 deja elegir el modo de fakelib de cada título en su web), porque si no se cerrará al "
               "arrancar o al cargar partida. La vuelvo a cambiar ahora." % (names, put[back[0]["path"]], back[0]["ver"]),
               {"tab": "System"}, key="amprback:%s" % ",".join(sorted(x["path"] for x in back))[:200])
    try:
        res = ampr_update(old)
    except Exception as e:
        print("AMPR automático: %s" % e)
        return
    if res["done"]:
        names = ", ".join(sorted({x["name"] for x in r["items"] if x["path"] in res["done"]}))[:300]
        notify("ok", "AMPR al día en %d título(s)" % len(res["done"]),
               "He puesto ampr-emu-ng %s en: %s. La de antes queda como .bak." % (res["ver"], names),
               {"tab": "System"}, key="ampr:%s:%d" % (res["ver"], len(res["done"])))


def ampr_update(paths):
    """Pone la última ampr-emu-ng en esos títulos (solo en los que ya la llevan), guardando la de antes como .bak."""
    cfg = cfg_snapshot()
    new_ver, data = ampr_latest()
    tag, assets = "v" + new_ver, []
    paths = [p for p in paths if re.match(r"^/(data|mnt/(ext|usb)\d)/homebrew/[^/]+/fakelib2?/libSceAmpr\.sprx$", p or "")]

    def go(f):
        done, skipped = [], []
        for path in paths:
            buf = bytearray()
            try:
                f.retrbinary("RETR " + path, buf.extend, 65536)
            except ftplib.all_errors:
                skipped.append(path)
                continue
            cur = _ampr_ver(bytes(buf))
            if not cur or _ver_tuple(cur) >= _ver_tuple(new_ver):
                skipped.append(path)          # otro runtime (ampr_emu) o ya al día: no se toca
                continue
            if _ftp_swap(f, path, data, bytes(buf)):
                done.append(path)
            else:
                skipped.append(path)
        return done, skipped
    done, skipped = E.Ftp(cfg).call(go)
    if done:                                   # se apunta qué versión pusimos, para ver si algo la deshace luego
        put = SETTINGS.setdefault("ampr_set", {})
        for pth in done:
            put[pth] = new_ver
        save_settings()
    return {"ver": new_ver, "done": done, "skipped": skipped}


def rec_installed(f):
    """Title IDs que hay en las carpetas de aplicaciones de la consola."""
    have = set()
    for base in ("/data/homebrew", "/mnt/ext0/homebrew", "/mnt/ext1/homebrew", "/mnt/usb0/homebrew", "/mnt/usb1/homebrew",
                 "/user/app"):
        try:
            for n, v in E.ftp_listdir(f, base):
                t = E.title_id(n)
                if t:
                    have.add(t.upper())
        except ftplib.all_errors:
            pass
    return have



# ---------------------------------------------------------------------------
# Arte de «Descubrir» y de las novedades: portadas e iconos oficiales de cada proyecto (su GitHub o el catálogo de
# RecompStore). Se bajan una vez y se guardan en ~/.ps5directo/arte, así se ven al instante y también sin internet.
# ---------------------------------------------------------------------------
ART_DIR = os.path.join(DATA_DIR, "arte")
ART_HOSTS = ("raw.githubusercontent.com", "githubusercontent.com", "github.com", "recompstore.com", "codeberg.org",
             "prosperostore.net")
def _art_host_ok(u):
    try:
        pu = urllib.parse.urlparse(u)
    except Exception:
        return False
    h = (pu.hostname or "").lower()
    extra = urllib.parse.urlparse(RECOMP_URL).hostname or ""
    if pu.scheme == "http" and h in ("127.0.0.1", "localhost") and h == extra:
        return True                                  # el catálogo de pruebas
    return pu.scheme == "https" and (h == extra or any(h == x or h.endswith("." + x) for x in ART_HOSTS))





# Comparte únicamente el trabajo en curso. Al terminar se libera la clave.
from concurrent.futures import Future, ThreadPoolExecutor
from functools import wraps

_TIMING = os.environ.get("PS5D_TIMING") == "1"
_FLIGHTS = {}
_FLIGHT_LOCK = threading.Lock()
_ART_SLOTS = threading.BoundedSemaphore(8)
_ART_ORIGINS = {}
_ART_ORIGINS_LOCK = threading.Lock()
_ART_SKIP_SECONDS = 120
_COVER_SLOTS = threading.BoundedSemaphore(2)


def _timed(label, fn, *args, **kwargs):
    if not _TIMING:
        return fn(*args, **kwargs)
    start = time.perf_counter()
    status = "ok"
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        status = type(exc).__name__
        raise
    finally:
        print("PS5D_TIMING", label, round(1000 * (time.perf_counter() - start), 2), status)


def _shared(key, fn, *args):
    with _FLIGHT_LOCK:
        future = _FLIGHTS.get(key)
        owner = future is None
        if owner:
            future = _FLIGHTS[key] = Future()
    if not owner:
        return _timed("flight.wait", future.result)
    try:
        value = fn(*args)
        future.set_result(value)
        return value
    except BaseException as exc:
        future.set_exception(exc)
        raise
    finally:
        with _FLIGHT_LOCK:
            del _FLIGHTS[key]


def _http_timing(fn):
    if not _TIMING:
        return fn
    @wraps(fn)
    def wrapped(handler):
        route = handler.path.partition("?")[0]
        label = route if route in ("/api/rec/list", "/api/cover", "/api/art", "/api/state") else "http.other"
        return _timed(label, fn, handler)
    return wrapped


_ART_JOBS = {}                                   # url -> Future de la descarga en curso
_ART_JOBS_LOCK = threading.Lock()
_ART_POOL = None
_ART_WARM_POOL = None


def _art_job(u, quick):
    """Lanza (o reutiliza) la descarga de una imagen en segundo plano y devuelve su Future."""
    global _ART_POOL, _ART_WARM_POOL
    with _ART_JOBS_LOCK:
        job = _ART_JOBS.get(u)
        if job is not None:
            fut, was_quick = job
            # si estaba en la cola de precarga sin empezar y ahora se ve en pantalla, pasa delante
            if not (was_quick and not quick and fut.cancel()):
                return fut
        if _ART_POOL is None:
            from concurrent.futures import ThreadPoolExecutor
            _ART_POOL = ThreadPoolExecutor(6, thread_name_prefix="arte")
            _ART_WARM_POOL = ThreadPoolExecutor(2, thread_name_prefix="arte-pre")

        holder = []

        def run():
            try:
                return _art_get(u, quick)
            finally:
                with _ART_JOBS_LOCK:
                    if _ART_JOBS.get(u, (None,))[0] is holder[0]:
                        _ART_JOBS.pop(u, None)
        with_pool = _ART_WARM_POOL if quick else _ART_POOL
        fut = with_pool.submit(run)
        holder.append(fut)
        _ART_JOBS[u] = (fut, quick)
        return fut


def _art_cached(u):
    """(datos, tipo, reciente) de la caché, o None."""
    try:
        path = os.path.join(ART_DIR, hashlib.sha1(u.encode("utf-8")).hexdigest())
        with open(path, "rb") as fh:
            data = fh.read(12 * 1024 * 1024 + 1)
        ctype = _art_type(data)
        if ctype and len(data) <= 12 * 1024 * 1024:
            return data, ctype, time.time() - os.path.getmtime(path) < 30 * 86400
    except OSError:
        pass
    return None


ART_PENDING = "pending"


def art_get(u, quick=False, wait=None):
    """Imagen de arte. Lo que está en caché sale al momento (si es vieja, se renueva por detrás). Si no está, se baja
    en segundo plano: con wait se espera como mucho esos segundos y, si aún no ha llegado, devuelve ART_PENDING para
    que el navegador lo vuelva a pedir luego. Así una web lenta o bloqueada nunca deja colgada la ventana (el navegador
    solo abre 6 conexiones a la vez con PS5 Directo: si se quedan esperando imágenes, se para todo lo demás)."""
    u = (u or "").strip()
    if not u or len(u) > 600 or not _art_host_ok(u):
        return None
    hit = _art_cached(u)
    if hit:
        if not hit[2]:
            _art_job(u, True)                    # vieja: se enseña igual y se renueva por detrás
        if _TIMING:
            print("PS5D_TIMING art.cache.hit")
        return hit[0], hit[1]
    fut = _art_job(u, quick)
    if wait is None:
        try:
            return fut.result(timeout=60)
        except Exception:
            return None
    try:
        return fut.result(timeout=wait)
    except Exception as e:
        from concurrent.futures import TimeoutError as _FTimeout
        return ART_PENDING if isinstance(e, _FTimeout) else None


_ART_SWEEP_LOCK = threading.Lock()
_ART_SWEEP = [0.0, 0]


def _art_trim(added):
    # Revisión al arrancar, por hora o cada 32 MiB nuevos. Solo pares de arte generados por la app.
    with _ART_SWEEP_LOCK:
        _ART_SWEEP[1] += added
        now = time.monotonic()
        if _ART_SWEEP[0] and now - _ART_SWEEP[0] < 3600 and _ART_SWEEP[1] < 32 * E.MiB:
            return
        _ART_SWEEP[:] = [now, 0]
    sizes = []
    for entry in os.scandir(ART_DIR):
        if re.fullmatch(r"[0-9a-f]{40}", entry.name) and entry.is_file(follow_symlinks=False):
            try:
                st = entry.stat()
                sizes.append((st.st_mtime, st.st_size, entry.path))
            except OSError:
                continue
    total = sum(size for _, size, _ in sizes)
    for _, size, path in sorted(sizes):
        if total <= 256 * E.MiB:
            break
        try:
            os.remove(path)
            total -= size
            os.remove(path + ".t")
        except OSError:
            continue


def _art_type(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n") and data[12:16] == b"IHDR":
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:12] in (b"ftypavif", b"ftypavis"):
        return "image/avif"
    head = data[:4096].removeprefix(b"\xef\xbb\xbf").lstrip()
    if re.match(br"(?:<\?xml[^>]*>\s*)?(?:<!--.*?-->\s*)*(?:<!DOCTYPE\s+svg[^>]*>\s*)?<svg(?:\s|/?>)",
                head, re.I | re.S):
        return "image/svg+xml"
    return None


_ART_NOTED = {}


def _art_note(origin, exc):
    """Deja en ps5directo.log por qué no baja el arte de un servidor (una vez cada 10 min por servidor)."""
    now = time.monotonic()
    if now - _ART_NOTED.get(origin, -1e9) < 600:
        return
    _ART_NOTED[origin] = now
    what = ("HTTP %s" % exc.code) if isinstance(exc, urllib.error.HTTPError) else (
        "%s: %s" % (type(exc).__name__, getattr(exc, "reason", exc)))
    print("Arte de Descubrir: %s no da las imágenes (%s)" % (origin, what))


def _art_network(u, quick):
    origin = urllib.parse.urlsplit(u).hostname
    req = urllib.request.Request(u, headers={"User-Agent": "PS5Directo/" + VERSION})
    with _ART_SLOTS:
        with _ART_ORIGINS_LOCK:
            if _ART_ORIGINS.get(origin, (0, 0))[1] > time.monotonic():
                return None
        try:
            with _timed("art.open", urllib.request.urlopen, req, timeout=6 if quick else 10) as r:
                data = _timed("art.read", r.read, 12 * 1024 * 1024 + 1)
        except Exception as exc:
            reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            _art_note(origin, exc)
            with _ART_ORIGINS_LOCK:
                if isinstance(exc, urllib.error.HTTPError):
                    exc.close()
                    _ART_ORIGINS.pop(origin, None)
                elif isinstance(reason, (OSError, http.client.RemoteDisconnected)) or isinstance(exc, urllib.error.URLError):
                    count, until = _ART_ORIGINS.get(origin, (0, 0))
                    now = time.monotonic()
                    if not until or until <= now:
                        count = (0 if until else count) + 1
                        _ART_ORIGINS[origin] = (count, now + _ART_SKIP_SECONDS if count >= 3 else 0)
            raise
        with _ART_ORIGINS_LOCK:
            _ART_ORIGINS.pop(origin, None)
    if len(data) <= 12 * 1024 * 1024:
        return data


def _art_get(u, quick=False):
    """Lee arte identificado por sus bytes, con límite de tamaño."""
    if not u or len(u) > 600 or not _art_host_ok(u):
        return None
    key = hashlib.sha1(u.encode("utf-8")).hexdigest()
    path = os.path.join(ART_DIR, key)
    cached = None
    try:
        with open(path, "rb") as fh:
            data = fh.read(12 * 1024 * 1024 + 1)
        ctype = _art_type(data)
        if ctype and len(data) <= 12 * 1024 * 1024:
            cached = data, ctype
            if time.time() - os.path.getmtime(path) < 30 * 86400:
                if _TIMING:
                    print("PS5D_TIMING art.cache.hit")
                return cached
    except OSError:
        pass
    if _TIMING:
        print("PS5D_TIMING art.cache.miss")
    try:
        data = _art_network(u, quick)
    except Exception:
        return cached
    ctype = _art_type(data) if data else None
    if not ctype:
        if data:
            _art_note(urllib.parse.urlsplit(u).hostname, ValueError("no es una imagen que se pueda enseñar: %r"
                                                                    % bytes(data[:12])))
        return cached
    try:
        os.makedirs(ART_DIR, exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        with open(path + ".t", "w", encoding="utf-8") as fh:
            fh.write(ctype)
        _art_trim(len(data))
    except OSError:
        pass
    return data, ctype


ART_WARM = {"t": 0.0}


def art_warm(obj):
    """Baja por detras, 2 a la vez, el arte de Descubrir que aun no esta en la cache: la proxima vez sale al momento
    y esta vez el navegador no tiene que esperar una por una."""
    if time.time() - ART_WARM["t"] < 600:
        return
    ART_WARM["t"] = time.time()
    urls = set()

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in ("icon", "hero", "img", "image") and isinstance(v, str) and v.startswith("https://"):
                    urls.add(v)
                else:
                    walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(obj)
    todo = [u for u in urls if not os.path.isfile(os.path.join(ART_DIR, hashlib.sha1(u.encode()).hexdigest()))]
    if not todo:
        return

    for u in todo[:300]:
        _art_job(u, True)                        # cola de precarga: 2 a la vez, por detrás


def rec_art(c):
    """Portada (hero) e icono de un programa de «Descubrir»: los oficiales de su proyecto o, si no, los del catálogo
    de RecompStore para ese mismo repositorio."""
    a = dict(F.CATALOG_ART.get(c["id"]) or {})
    if not (a.get("icon") and a.get("hero")):
        repo = (c.get("repo") or "").lower()
        with LOCK:
            m = next((x for x in RECOMP["items"] if (x.get("repo") or "").lower() == repo), None) if repo else None
        if m:
            a["icon"] = a.get("icon") or m.get("icon") or ""
            a["hero"] = a.get("hero") or m.get("hero") or ""
    return {"icon": a.get("icon") or "", "hero": a.get("hero") or "", "bg": a.get("bg") or []}

REC_HAVE = {"t": 0.0, "have": set()}     # lo ultimo que se vio instalado en la consola


def rec_list(preview=False):
    cfg = cfg_snapshot()
    try:
        catalog_remote()
    except Exception as e:
        print("No pude leer catalogo.json: %s" % e)
    try:
        # para el arte de los que no traen el suyo. Ya guardado en disco sale al momento (y se renueva por detrás);
        # solo la primera vez de todas hay que esperar a RecompStore, y eso no se hace en la vista rápida
        if not preview or RECOMP["items"] or os.path.isfile(RECOMP_FILE):
            _timed("rec.recomp", recomp_fetch)
    except Exception:
        pass
    # con la consola apagada, conectar al FTP espera hasta 30 s: antes se mira en 1 s si contesta y, si no, se usa lo
    # ultimo que se supo de ella (Descubrir sale al momento)
    have, ok = set(), False
    console = (cfg.get("ps5_ip"), cfg.get("ftp_port"), cfg.get("ftp_user"))
    if not preview and cfg.get("ps5_ip") and _timed("rec.port", _port_open, cfg["ps5_ip"], cfg.get("ftp_port") or 2121, 1.2):
        try:
            have = _timed("rec.installed", E.Ftp(cfg).call, rec_installed)
            ok = True
            REC_HAVE.update(t=time.time(), have=set(have), console=console)
        except Exception:
            pass
    live = ok
    if not ok and REC_HAVE.get("console") == console and REC_HAVE["t"] and time.time() - REC_HAVE["t"] < 1800:
        have, ok = set(REC_HAVE["have"]), True
    if live and time.time() - _CVERS["t"] > 120:
        inst = {c["id"] for c in F.CATALOG if c.get("kind") == "app"
                and any(t in have for t in [c.get("tid")] + list(c.get("also") or []))}
        try:
            E.Ftp(cfg).call(lambda f: (console_vers_sync(f, inst), mine_sync(f), wake_sync(f)))
        except Exception as e:
            print("No pude leer las versiones de la consola: %s" % e)
    out = []
    if not preview:
        _timed("rec.escena", escena, 4.0)
    versions = _emu_vers()
    latest = {}
    if ok and not preview:
        repos = {rec_repo(c) for c in F.CATALOG if c.get("kind") == "app"
                 and any(t in have for t in [c.get("tid")] + list(c.get("also") or []))}
        if repos:
            def read_tag(repo):
                return repo, _shared(("latest", repo), rec_latest, repo)
            with ThreadPoolExecutor(max_workers=min(3, len(repos))) as pool:
                latest = dict(_timed("rec.latest.batch", list, pool.map(read_tag, repos)))
    seen = SETTINGS.setdefault("card_seen", {})
    first, now_s, new_seen = not seen, int(time.time()), False
    for c in F.CATALOG:
        if c["id"] not in seen:
            seen[c["id"]] = 0 if first else now_s     # las de siempre cuentan como «de antes»
            new_seen = True
    if new_seen:
        save_settings()
    pm_items, pm_auto = (None, set()) if preview else _timed("rec.pm", pm_overview, cfg)
    for c in F.CATALOG:
        it = {k: c[k] for k in ("id", "kind", "group", "name", "what", "needs", "repo", "fam", "mine", "auto_tr", "show",
                                "guide_src", "readme_needs") if k in c}
        rp = [r.lower() for r in [c.get("repo")] + list(c.get("alts") or []) if r]
        rl = next((ESC["rel"][r] for r in rp if r in ESC["rel"]), None)
        it["rel_t"] = rl[1] if rl else (next((F.GH_DATES[r] for r in rp if F.GH_DATES.get(r)), "") or "")
        it["pop"] = max([ESC["pop"].get(r, 0) for r in rp] or [0])
        it["seen"] = int(seen.get(c["id"]) or 0)
        it["exp"] = bool(c.get("exp"))
        it["sys"] = c.get("sys", "")
        it["update"] = c.get("update", "")
        it.update(rec_art(c))
        if c["kind"] == "app":
            it["tid"] = c["tid"]
            tids = [c["tid"]] + list(c.get("also") or [])
            it["installed"] = any(t in have for t in tids) if ok else None
            it["emu"] = bool(c.get("emu"))
            it["ver"] = versions.get(c["id"]) or ""
            it["latest"] = (_latest_cached(rec_repo(c))[1] if preview else
                            latest.get(rec_repo(c), "")) if it["installed"] else ""
            it["latest_t"] = F.GH_DATES.get(rec_repo(c).lower(), "") if it["latest"] else ""
            it["newer"] = ver_newer(it["latest"], it["ver"], c["id"]) if it["ver"] else bool(it["latest"])
            it["repo"] = rec_repo(c)
            it["host"] = F.repo_host(it["repo"])
            it["official"] = c["repo"]
            it["alts"] = [c["repo"]] + [r for r in (c.get("alts") or []) if r.lower() != c["repo"].lower()]
            it["guide"] = (c.get("emu") or {}).get("guide") or c.get("guide") or []
            em = c.get("emu") or {}
            it["has_bios"] = bool(em.get("bios"))
            it["has_games"] = bool(em.get("games"))
            it["games_label"] = em.get("games_label") or ""
        elif c["kind"] == "payload":
            p = next((x for x in F.EXTRA_PAYLOADS if x["id"] == c["id"]), None)
            it["once"] = bool(p and not p.get("port"))
            hit = pm_installed(p, pm_items) if p and pm_items else []
            it["pm"] = pm_items is not None
            it["installed"] = bool(hit)
            it["ver"] = F._pm_item_version(hit[0]) if hit else ""
            it["auto"] = any(x.get("slot") in pm_auto for x in hit)
            if c.get("guide"):
                it["guide"] = c["guide"]
            it["running"] = _port_open(cfg["ps5_ip"], p["port"], 1.2) if not preview and p and p.get("port") else None if preview else False
            it["url"] = "http://%s:%d" % (E.clean_host(cfg.get("ps5_ip") or "")[0], p["port"]) if p and p.get("port") else ""
        elif c["kind"] == "link":
            it["url"] = "https://github.com/%s" % c["repo"]
            it["guide"] = c.get("guide") or []
        elif c["kind"] == "guide":
            it["guide"] = c.get("guide") or []
            it["doc"] = c.get("doc") or ""
            it["payload"] = c.get("payload") or ""
        else:
            it["url"] = "https://github.com/%s/releases/latest" % c["repo"]
            it["ip"] = E.clean_host(cfg.get("ps5_ip") or "")[0]
        out.append(it)
    return {"items": out, "console": ok, "tr": CAT["tr"], "timing": _TIMING}



# ---------------------------------------------------------------------------
# Linux, Bazzite y MihawkOS: lo que se puede comprobar y hacer desde aquí para sus asistentes paso a paso
# ---------------------------------------------------------------------------
OS_IMAGES = {
    "ps5linux": ("ps5-linux/ps5-linux-image", [r"(?i)ps5-ubuntu.*\.img\.xz$", r"(?i)ubuntu.*\.img\.(xz|zst|gz)$", r"(?i)\.img\.xz$"]),
    "bazzite": ("VivaLaVent/ps5-bazzite-deck", [r"(?i)\.img\.(xz|zst|gz)$", r"(?i)\.raw\.(xz|zst)$", r"(?i)\.img$",
                                                r"(?i)\.(7z|zip)$"]),
}



# ---------------------------------------------------------------------------
# Traducción automática de las descripciones de las Novedades (vienen en inglés, como las publica cada autor).
# Solo se manda ese texto al traductor de Google; cada frase se traduce una vez y se guarda en el PC.
# ---------------------------------------------------------------------------
TR_URL = os.environ.get("PS5D_TR") or "https://translate.googleapis.com/translate_a/single"
TR_FILE = os.path.join(DATA_DIR, "traducciones.json")
TR_CACHE = {"d": None}


def _tr_one(text, to):
    q = urllib.parse.urlencode({"client": "gtx", "sl": "auto", "tl": to, "dt": "t", "q": text})
    req = urllib.request.Request(TR_URL + "?" + q, headers={"User-Agent": "Mozilla/5.0 PS5Directo/" + VERSION})
    with urllib.request.urlopen(req, timeout=12) as r:
        j = json.loads(r.read(400000).decode("utf-8", "replace"))
    out = "".join(seg[0] for seg in (j[0] or []) if seg and seg[0])
    return out.strip()


def tr_texts(texts, to="es"):
    """Traduce una lista de textos (con caché en disco). Lo que no se pueda traducir vuelve vacío."""
    to = to if re.match(r"^[a-z]{2}(-[A-Z]{2})?$", to) else "es"
    with LOCK:
        if TR_CACHE["d"] is None:
            try:
                with open(TR_FILE, encoding="utf-8") as fh:
                    TR_CACHE["d"] = json.load(fh)
            except Exception:
                TR_CACHE["d"] = {}
        cache = TR_CACHE["d"]
    keys = [hashlib.sha1((to + "|" + t).encode("utf-8")).hexdigest() for t in texts]
    out = [cache.get(k, "") for k in keys]
    todo = [i for i, t in enumerate(texts) if t.strip() and not out[i]]
    if todo:
        import concurrent.futures
        def work(i):
            try:
                return i, _tr_one(texts[i][:4500], to)
            except Exception:
                return i, ""
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            for i, r in ex.map(work, todo):
                if r:
                    out[i] = r
                    cache[keys[i]] = r
        with LOCK:
            if len(cache) > 6000:
                for k in list(cache)[:2000]:
                    cache.pop(k, None)
            try:
                os.makedirs(DATA_DIR, exist_ok=True)
                with open(TR_FILE, "w", encoding="utf-8") as fh:
                    json.dump(cache, fh, ensure_ascii=False)
            except Exception:
                pass
    return out


def recomp_install(rid, elf_mode=""):
    """Instala en la consola algo del catálogo de RecompStore: la última versión de su GitHub, como los de Descubrir."""
    with LOCK:
        x = next((i for i in RECOMP["items"] if i["id"] == rid), None)
    if not x or not x.get("repo"):
        raise E.PipeError("No sé de dónde bajarlo: no tiene página en GitHub")
    p = x.get("pro") or {}
    if p.get("artifact") and re.fullmatch(r"[0-9a-f]{64}", p.get("sha256") or "") and \
            re.match(r"^https://github\.com/", p["artifact"]):
        # prosperostore.net dice el archivo exacto y su SHA-256: se baja ese y se comprueba mientras se envía
        name = p.get("name") or p["artifact"].rsplit("/", 1)[-1]
        title = "%s %s" % (x["name"], x.get("version") or "")
        low = name.lower()
        if low.endswith((".zip", ".7z", ".rar")):
            job = new_job([p["artifact"]], "", "/data/homebrew", title=title, where="ps5")
        elif re.search(r"\.(ffpkg|ffpfsc?|exfat)$", low):
            job = new_job([p["artifact"]], "", "/data/homebrew", title=title, where="ps5", raw=True)
        else:
            raise E.PipeError("%s viene como %s y no sé instalar ese formato" % (x["name"], name))
        sha = ("sha256", p["sha256"])
        job["checks"] = {name.lower(): sha, urllib.parse.unquote(p["artifact"].rsplit("/", 1)[-1]).lower(): sha}
        job["force_sums"] = True
        if p.get("internal"):
            job["note"] = "Su autor pide que vaya en el almacenamiento interno"
        with WAKE:
            JOBS.append(job)
            WAKE.notify_all()
        save_jobs()
        return {"file": name, "pkg": False, "verified": True, "id": job["id"]}
    tag, assets = F.github_release(x["repo"])
    def pick(exts):
        hits = [a for a in assets if (a.get("name") or "").lower().endswith(exts) and "source" not in (a.get("name") or "").lower()]
        hits.sort(key=lambda a: (not re.search(r"(?i)ps5|ppsa|prospero", a.get("name") or ""), -(a.get("size") or 0)))
        return hits[0] if hits else None
    a = pick((".zip", ".7z", ".rar"))
    if a:
        job = new_job([a["browser_download_url"]], "", "/data/homebrew", title="%s %s" % (x["name"], tag or ""), where="ps5")
    else:
        a = pick((".pkg",))
        if a:
            job = new_job([a["browser_download_url"]], "", "/data/pkg", title="%s %s" % (x["name"], tag or ""), where="ps5",
                          raw=True)
        elif pick((".elf", ".bin")):
            # es un payload: se instala en Payload Manager (comprobado y con copia) como una aplicación más
            if elf_mode not in ("run", "keep", "auto"):
                return {"payload": True, "name": x["name"], "file": pick((".elf", ".bin"))["name"]}
            a = pick((".elf", ".bin"))
            req = urllib.request.Request(a["browser_download_url"], headers={"User-Agent": "PS5Directo/" + VERSION})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read(PS.ELF_MAX + 1)
            d = os.path.join(DATA_DIR, "payload_tmp")
            os.makedirs(d, exist_ok=True)
            fp = os.path.join(d, os.path.basename(a["name"]))
            with open(fp, "wb") as fh:
                fh.write(data)
            out = payload_send(path=fp, mode=elf_mode, confirm=True)
            return dict(out, payload=True, done=True, file=a["name"])
        else:
            raise E.PipeError("La última versión de %s no trae nada que sepa instalar. Míralo en github.com/%s/releases"
                              % (x["name"], x["repo"]))
    with WAKE:
        JOBS.append(job)
        WAKE.notify_all()
    save_jobs()
    return {"file": a["name"], "pkg": a["name"].lower().endswith(".pkg"), "id": job["id"]}


PATCH_DIR = os.path.join(DATA_DIR, "parches")


def _patches_zip(max_age=86400):
    """patch1.zip de PS-Game-Patch (los parches de la comunidad), guardado en el PC y renovado una vez al día."""
    import zipfile
    path = os.path.join(PATCH_DIR, "patch1.zip")
    fresh = os.path.isfile(path) and time.time() - os.path.getmtime(path) < max_age
    if not fresh:
        try:
            tag, assets = F.github_release("illusionyy/PS-Game-Patch")
            a = next((x for x in assets if re.match(r"(?i)^patch.*\.zip$", x.get("name") or "")), None)
            if not a:
                raise E.PipeError("La última versión de los parches no trae patch1.zip")
            req = urllib.request.Request(a["browser_download_url"], headers={"User-Agent": "PS5Directo/" + VERSION})
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read(80 * 1024 * 1024)
            F.verify_asset(assets, a, data)
            os.makedirs(PATCH_DIR, exist_ok=True)
            with open(path + ".part", "wb") as fh:
                fh.write(data)
            os.replace(path + ".part", path)
        except Exception:
            if not os.path.isfile(path):
                raise
    return zipfile.ZipFile(path)


def patches_index():
    """Title ID -> nombres de los parches que hay para él (para avisar en la biblioteca)."""
    idx_path = os.path.join(PATCH_DIR, "indice.json")
    try:
        z = _patches_zip()
        src = os.path.getmtime(os.path.join(PATCH_DIR, "patch1.zip"))
        if os.path.isfile(idx_path) and os.path.getmtime(idx_path) >= src:
            with open(idx_path, encoding="utf-8") as fh:
                return json.load(fh)
        idx = {}
        for n in z.namelist():
            if not n.lower().endswith(".xml"):
                continue
            t = z.read(n)[:200000].decode("utf-8", "replace")
            names = re.findall(r'(?i)<Metadata[^>]*\bName="([^"]{1,80})"', t) or re.findall(r'(?i)\bName="([^"]{1,80})"', t)[:3]
            for tid in set(re.findall(r"(?:PPSA|CUSA)\d{5}", t.upper())):
                cur = idx.setdefault(tid, [])
                for nm in names[:6]:
                    if nm not in cur:
                        cur.append(nm)
        with open(idx_path, "w", encoding="utf-8") as fh:
            json.dump(idx, fh, ensure_ascii=False)
        return idx
    except Exception:
        return {}


def patches_sync():
    """Deja los parches de la comunidad (PS-Game-Patch) en /data/user/patches de la consola."""
    z = _patches_zip(max_age=3600)
    files = [n for n in z.namelist() if not n.endswith("/") and re.search(r"(?i)(^|/)xml_(prospero|orbis)/", n)]
    if not files:
        raise E.PipeError("patch1.zip no trae las carpetas xml_prospero ni xml_orbis")
    def run(f):
        done = 0
        for n in files:
            rel = n[n.lower().index("xml_"):]
            dst = "/data/user/patches/" + rel
            E.Ftp.mkdirs(f, posixpath.dirname(dst))
            f.storbinary("STOR " + dst, io.BytesIO(z.read(n)))
            done += 1
        return done
    n = E.Ftp(cfg_snapshot()).call(run)
    return {"files": n}



# ---------------------------------------------------------------------------
# Aviso en la pantalla de la PS5 al terminar un envío (con zftpd cargado: su web acepta /api/notify)
# ---------------------------------------------------------------------------
def ps5_toast(text):
    if not SETTINGS.get("ps5_toasts", True):
        return
    host = (SETTINGS.get("ps5_ip") or "").split(":")[0]
    if not host:
        return
    def go():
        try:
            u = "http://%s:%d/api/notify?text=%s" % (host, F.Zftpd.PORT, urllib.parse.quote(str(text)[:120]))
            urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "PS5Directo/" + VERSION}), timeout=4).read(64)
        except Exception:
            pass                                  # sin zftpd no hay aviso, y no pasa nada
    threading.Thread(target=go, daemon=True).start()



def os_check():
    """Firmware que tienes puesto, si hay Payload Manager y qué tiene en marcha (sin lo del propio sistema)."""
    cfg = cfg_snapshot()
    pm = F.PayloadManager(cfg["ps5_ip"])
    ver, procs, names = "", [], []
    try:
        ver = pm.version()
        if ver:
            procs = pm.processes()
    except Exception:
        pass
    for x in procs:
        n = str(x.get("name") or "")
        if n and not n.startswith("Sce") and n not in names:
            names.append(n)
    return {"fw": SETTINGS.get("console_fw") or "", "pm": bool(ver), "procs": names[:40],
            "loader": _port_open(cfg["ps5_ip"], cfg.get("elf_port") or 9021, 1.5)}


def os_image(oid):
    """Pone en la cola la imagen de Linux o de Bazzite (la última publicada en su GitHub) para bajarla a tu PC."""
    if oid not in OS_IMAGES:
        raise E.PipeError("No lo conozco")
    repo, rxs = OS_IMAGES[oid]
    tag, assets = F.github_release(repo)
    a = None
    for rx in rxs:
        hits = [x for x in assets if re.search(rx, x.get("name") or "")]
        if hits:
            a = max(hits, key=lambda x: x.get("size") or 0)
            break
    if not a:
        raise E.PipeError("La última versión (%s) no trae una imagen que reconozca. Míralo en github.com/%s/releases"
                          % (tag or "?", repo))
    job = new_job([a["browser_download_url"]], "", SETTINGS["dest"], title=a["name"], where="keep", keep_steps="dl")
    with WAKE:
        JOBS.append(job)
        WAKE.notify_all()
    save_jobs()
    return {"file": a["name"], "size": a.get("size") or 0, "tag": tag}


def rec_repo(c):
    """De qué GitHub se baja este programa: el oficial, otra versión conocida (fork) o una que hayas añadido tú."""
    want = (SETTINGS.get("rec_src") or {}).get(c["id"]) or ""
    return want if re.match(r"^[\w.-]+/[\w.-]+$", want) else c["repo"]


def rec_source(cid, repo):
    c = next((x for x in F.CATALOG if x["id"] == cid and x["kind"] == "app"), None)
    if not c:
        raise E.PipeError("No lo conozco")
    repo = (repo or "").strip()
    m = re.match(r"^(?:https?://github\.com/)?([\w.-]+/[\w.-]+?)(?:\.git)?(?:/.*)?$", repo)
    if repo and not m:
        raise E.PipeError("Pon el enlace de GitHub del proyecto (github.com/usuario/proyecto)")
    repo = m.group(1) if repo else ""
    if repo and repo.lower() != c["repo"].lower():
        tag, assets = F.github_release(repo)          # que exista y tenga una versión con algo instalable
        if not F.pick_asset(assets, c["asset"]):
            raise E.PipeError("La última versión de %s (%s) no trae un .zip que sepa instalar" % (repo, tag or "?"))
    src = dict(SETTINGS.get("rec_src") or {})
    if repo and repo.lower() != c["repo"].lower():
        src[cid] = repo
    else:
        src.pop(cid, None)
    SETTINGS["rec_src"] = src
    save_settings()
    REC_LATEST.pop(rec_repo(c), None)
    return {"repo": rec_repo(c)}

# ---------------------------------------------------------------------------
# «Añadidos por ti»: cualquier aplicación (homebrew en .zip) o payload (.elf) de GitHub que no esté en Descubrir.
# Se tratan como uno más: se instalan desde su GitHub, se abren y avisan de las versiones nuevas.
# ---------------------------------------------------------------------------
MINE_FILE = os.path.join(DATA_DIR, "mis_apps.json")
MINE_MAX = 40


class _RangeFile(io.RawIOBase):
    """Un archivo de internet que se lee a trozos (Range): para mirar dentro de un .zip sin bajarlo entero."""

    def __init__(self, url):
        super().__init__()
        self.url, self.pos, self.n = url, 0, 0
        req = urllib.request.Request(url, headers=dict(F._ua(), Range="bytes=0-0"))
        with urllib.request.urlopen(req, timeout=25) as r:
            cr = r.headers.get("Content-Range") or ""
            if r.status != 206 or "/" not in cr:
                raise E.PipeError("El servidor no deja leer el archivo a trozos")
            self.size = int(cr.rsplit("/", 1)[1])
            self.url = r.geturl()

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.size + off
        return self.pos

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self.pos
        n = min(n, self.size - self.pos)
        if n <= 0:
            return b""
        self.n += 1
        if self.n > 40:
            raise E.PipeError("Demasiadas lecturas")
        req = urllib.request.Request(self.url, headers=dict(F._ua(), Range="bytes=%d-%d" % (self.pos, self.pos + n - 1)))
        with urllib.request.urlopen(req, timeout=40) as r:
            data = r.read(n)
        self.pos += len(data)
        return data

    def readinto(self, b):
        d = self.read(len(b))
        b[:len(d)] = d
        return len(d)


def _zip_tid(url):
    """Title ID de la app que trae un .zip (su carpeta PPSA/CUSA de arriba, o el titleId de su param.json)."""
    import zipfile
    with zipfile.ZipFile(_RangeFile(url)) as z:
        names = z.namelist()
        tops = {n.split("/")[0] for n in names if n.strip("/")}
        for t in tops:
            if re.fullmatch(r"(?i)(PPSA|CUSA)\d{5}", t):
                return t.upper()
        pj = [n for n in names if n.lower().endswith("sce_sys/param.json") and n.count("/") == 2]
        if pj and len(tops) == 1:
            try:
                tid = json.loads(z.read(pj[0]).decode("utf-8", "replace")).get("titleId") or ""
            except Exception:
                tid = ""
            if re.fullmatch(r"(?i)(PPSA|CUSA)\d{5}", tid) and tid.upper() == list(tops)[0].upper():
                return tid.upper()
    return ""


def _mine_read():
    try:
        with open(MINE_FILE, encoding="utf-8") as fh:
            return [x for x in json.load(fh) if isinstance(x, dict) and x.get("id") and x.get("repo")][:MINE_MAX]
    except Exception:
        return []


def _mine_apply(lst):
    """Mete los añadidos en el catálogo (y los .elf en la lista de payloads), quitando los que ya no estén."""
    ids = {x["id"] for x in lst}
    F.CATALOG[:] = [c for c in F.CATALOG if not c.get("mine")]
    F.EXTRA_PAYLOADS[:] = [p for p in F.EXTRA_PAYLOADS if not p.get("mine")]
    for x in lst:
        c = {"id": x["id"], "kind": x["kind"], "group": "mine", "name": x["name"], "repo": x["repo"], "mine": True,
             "show": x.get("show") if x.get("show") in MINE_SHOW else "",
             "what": x.get("what") or "Añadido por ti desde GitHub.", "sys": x.get("sys") or "",
             "auto_tr": bool(x.get("what")), "guide_src": x.get("guide_src") or ""}
        if x.get("guide"):
            c["guide"] = list(x["guide"])[:8]
        if x.get("needs") or x.get("readme_needs"):
            c["needs"] = x.get("needs") or x.get("readme_needs")
        if x["kind"] == "app":
            c["tid"] = x.get("tid") or ""
            c["asset"] = x["asset"]
            if not c["tid"]:
                c["learn"] = True
        elif x["kind"] == "link":
            c["needs"] = x.get("needs") or ""
            c["guide"] = x.get("guide") or []
            c["readme_needs"] = x.get("readme_needs") or ""
        else:
            F.EXTRA_PAYLOADS.append({"id": x["id"], "name": x["name"], "repo": x["repo"], "port": None,
                                     "pick": x["asset"], "what": c["what"], "mine": True})
        F.CATALOG.append(c)
    return ids


def _asset_rx(name, ext):
    """Patrón que reconoce el mismo archivo en versiones futuras (sin los números de versión)."""
    stem = re.split(r"[-_ .]?v?\d", name.rsplit(".", 1)[0], 1)[0]
    out = []
    if len(stem) >= 3:
        out.append(r"(?i)^" + re.escape(stem) + r".*\." + ext + r"$")
    out.append(r"(?i)\." + ext + r"$")
    return out


MINE_SHOW = ("emu", "media", "rp", "tool", "patch", "os")


def _mine_guess(text):
    """En qué sección de Descubrir sale también (según lo que dice de sí mismo)."""
    t = (text or "").lower()
    if re.search(r"emulat|rpcs|pcsx|ppsspp|dolphin|retroarch|mame|\bnes\b|snes|n64|gamecube|switch|dreamcast|saturn|xbox|psp\b|ps1\b|ps2\b|ps3\b", t):
        return "emu"
    if re.search(r"media|video|vídeo|player|kodi|jellyfin|plex|emby|music|youtube|stream", t):
        return "media"
    if re.search(r"remote ?play|chiaki", t):
        return "rp"
    if re.search(r"patch|parche|60 ?fps|cheat|mod\b|trainer", t):
        return "patch"
    if re.search(r"linux|ubuntu|steam|windows|proton|bazzite", t):
        return "os"
    return "tool"


def mine_show(cid, show):
    lst = _mine_read()
    for x in lst:
        if x["id"] == cid:
            x["show"] = show if show in MINE_SHOW else ""
            x["t"] = time.time()
    with LOCK:
        _save_json(MINE_FILE, lst)
        _mine_apply(lst)
    mine_push()
    return {}


def mine_search(q):
    """Busca proyectos de PS5 en GitHub por nombre (para «Añadidos por ti»)."""
    q = re.sub(r"[^\w .+-]", " ", q or "").strip()[:60]
    if len(q) < 2:
        raise E.PipeError("Escribe al menos 2 letras")
    have = {(c.get("repo") or "").lower(): c for c in F.CATALOG}
    for c in F.CATALOG:
        for a in c.get("alts") or []:
            have.setdefault(a.lower(), c)
    out, seen = [], set()
    for qq in ("%s ps5 in:name,description,topics" % q, "%s in:name,description,topics" % q):
        try:
            req = urllib.request.Request(F.GH_API + "/search/repositories?" + urllib.parse.urlencode(
                {"q": qq, "sort": "stars", "per_page": 15}), headers=F._ua())
            with urllib.request.urlopen(req, timeout=20) as r:
                items = json.load(r).get("items") or []
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                raise E.PipeError("GitHub ha limitado las búsquedas desde tu conexión: prueba en un minuto")
            raise E.PipeError("No he podido buscar en GitHub (HTTP %d)" % e.code)
        except Exception as e:
            raise E.PipeError("No he podido buscar en GitHub (%s)" % E.net_reason(e))
        for r in items:
            full = r.get("full_name") or ""
            text = " ".join([full, r.get("description") or ""] + list(r.get("topics") or []))
            if not full or full.lower() in seen or r.get("fork") or F.scene_skip(full, r.get("description")):
                continue
            if qq.endswith("topics") and " ps5 " not in qq and not re.search(r"(?i)ps5|playstation ?5|prospero", text):
                continue                          # la segunda búsqueda, solo lo que es de PS5
            seen.add(full.lower())
            c = have.get(full.lower())
            rk = repo_risk(full, r, [])
            out.append({"risk": [x["text"] for x in rk if x["level"] == "bad"][:1],
                        "young": any(x["level"] == "warn" and "días" in x["text"] for x in rk),
                        "repo": full, "name": r.get("name") or full, "desc": (r.get("description") or "")[:200],
                        "stars": int(r.get("stargazers_count") or 0), "updated": (r.get("pushed_at") or "")[:10],
                        "in": c["name"] if c and not c.get("mine") else "", "mine": bool(c and c.get("mine")),
                        "owner_img": "https://github.com/%s.png" % full.split("/")[0]})
        if len(out) >= 8:
            break
    return {"items": out[:15]}


# ---------------------------------------------------------------------------
# Escudo para lo que añades a mano: en GitHub circulan copias falsas de proyectos conocidos (AnyPS5, KytyPS5…) que
# traen programas para Windows que roban contraseñas. Antes de guardar un añadido se miran las señales típicas.
# ---------------------------------------------------------------------------
RISK_EXE = re.compile(r"(?i)\.(exe|scr|msi|msix|bat|cmd|ps1|vbs|vbe|js|jse|hta|lnk|jar|dll|com|pif|cpl|reg|iso\.exe)$")
RISK_PC_EMU = re.compile(r"(?i)^(any.?ps5|kytt?y.?ps5|ps5.?emu(lator)?|spine.?ps5|obliteration)$")
RISK_WORDS = re.compile(r"(?i)free (ps5 )?games|download (any|all) games|crack(ed)?\b|keygen|activator|unlock all games")


def repo_risk(repo, j=None, assets=None):
    """Señales de que un proyecto de GitHub puede ser una trampa. [{"level": "bad"|"warn", "text": ...}]"""
    out = []
    j = j or {}
    owner, name = (repo.split("/") + [""])[:2]
    known = {}
    for c in F.CATALOG:
        for r in [c.get("repo")] + list(c.get("alts") or []):
            if r and "/" in r:
                known.setdefault(r.split("/")[1].lower(), set()).add(r.split("/")[0].lower())
    if name.lower() in known and owner.lower() not in known[name.lower()]:
        out.append({"level": "bad", "text": "Se llama igual que «%s», que ya está en Descubrir, pero es de otra cuenta (%s). "
                    "Las copias con el mismo nombre son el truco más usado para colar virus." % (name, owner)})
    if RISK_PC_EMU.match(name):
        out.append({"level": "bad", "text": "Dice ser un emulador de PS5 para PC: no es algo para la consola, y en GitHub hay copias "
                    "falsas de estos (AnyPS5, KytyPS5) que roban contraseñas. Bájalo solo de la web oficial del proyecto."})
    exes = sorted({a.get("name") for a in assets or [] if RISK_EXE.search(a.get("name") or "")})
    if exes:
        out.append({"level": "bad", "text": "Su versión trae programas para Windows (%s). Lo de la PS5 viene en .elf, .bin o .zip: "
                    "no abras esos archivos en tu PC si no sabes qué son." % ", ".join(exes[:4])})
    if any(re.search(r"(?i)pass(word)?|contrase", a.get("name") or "") for a in assets or []):
        out.append({"level": "bad", "text": "Un archivo dice llevar contraseña: es la forma de esconder un virus al antivirus."})
    if RISK_WORDS.search(" ".join([name, j.get("description") or ""] + list(j.get("topics") or []))):
        out.append({"level": "bad", "text": "Promete juegos gratis o desbloqueos: no es homebrew y suele ser una trampa."})
    try:
        age = time.time() - time.mktime(time.strptime((j.get("created_at") or "")[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        age = None
    if age is not None and age < 21 * 86400:
        out.append({"level": "warn", "text": "El proyecto tiene %d días." % max(0, int(age // 86400))})
    if j and int(j.get("stargazers_count") or 0) < 5:
        out.append({"level": "warn", "text": "Casi nadie lo sigue todavía (%d estrellas)." % int(j.get("stargazers_count") or 0) if int(j.get("stargazers_count") or 0) != 1 else "Casi nadie lo sigue todavía (1 estrella)."})
    return out


def mine_add(text, show=None, force=False):
    m = re.match(r"^\s*(?:https?://)?(?:www\.)?(?:github\.com/)?([\w.-]+)/([\w.-]+?)(?:\.git)?(?:[/#?].*)?\s*$", text or "")
    if not m:
        raise E.PipeError("Pega el enlace de GitHub del proyecto (github.com/autor/proyecto)")
    repo = "%s/%s" % (m.group(1), m.group(2))
    for c in F.CATALOG:
        if c.get("mine"):
            continue
        if (c.get("repo") or "").lower() == repo.lower() or any(a.lower() == repo.lower() for a in c.get("alts") or []):
            raise E.PipeError("%s ya está en Descubrir: búscalo como «%s»" % (repo, c["name"]))
    lst = _mine_read()
    if len(lst) >= MINE_MAX:
        raise E.PipeError("Ya tienes %d añadidos: quita alguno antes" % MINE_MAX)
    try:
        tag, assets = F.github_release(repo)
    except E.PipeError as e:
        if "404" in str(e):
            raise E.PipeError("No encuentro %s en GitHub, o no tiene ninguna versión publicada (Releases)" % repo)
        raise
    names = [a.get("name") or "" for a in assets]
    what, real, j = "", repo, {}
    try:
        req = urllib.request.Request(F.GH_API + "/repos/%s" % repo, headers=F._ua())
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.load(r)
        what, real = (j.get("description") or "").strip()[:300], j.get("full_name") or repo
    except Exception:
        pass
    risk = repo_risk(real, j, assets)
    if any(x["level"] == "bad" for x in risk) and not force:
        return {"risk": risk, "repo": real, "id": "", "name": real.split("/")[1], "kind": "", "tag": tag, "learn": False}
    ent = {"id": "gh-" + re.sub(r"[^a-z0-9]+", "-", real.lower()).strip("-"), "repo": real,
           "name": real.split("/")[1], "what": what, "added": int(time.time())}
    zips = [a for a in assets if (a.get("name") or "").lower().endswith(".zip")]
    elfs = [a for a in assets if re.search(r"(?i)\.(elf|bin)$", a.get("name") or "")
            and not re.search(r"(?i)(eboot|param|firmware|bios|update)", a.get("name") or "")]
    arcs = [a for a in assets if re.search(r"(?i)\.(7z|rar)$", a.get("name") or "")]
    if zips:
        zips.sort(key=lambda a: (not re.search(r"(?i)(PPSA|CUSA)\d{5}", a["name"]), -int(a.get("size") or 0)))
        a = zips[0]
        tid = ""
        try:
            tid = _zip_tid(a["browser_download_url"])
        except Exception as e:
            print("No pude mirar dentro de %s: %s" % (a["name"], e))
            mt = re.search(r"(?i)(PPSA|CUSA)\d{5}", a["name"])
            tid = mt.group(0).upper() if mt else ""
        if tid:
            ent.update(kind="app", tid=tid, asset=_asset_rx(a["name"], "zip"), sys="Aplicación · " + tid)
    if "kind" not in ent and arcs and not elfs:
        # .7z o .rar: no se puede mirar dentro sin bajarlo; la PS5 lo descomprime y se ve qué carpeta (PPSA…) aparece
        arcs.sort(key=lambda a: -int(a.get("size") or 0))
        a = arcs[0]
        mt = re.search(r"(?i)(PPSA|CUSA)\d{5}", a["name"])
        ext = a["name"].rsplit(".", 1)[1].lower()
        ent.update(kind="app", tid=mt.group(0).upper() if mt else "", asset=_asset_rx(a["name"], ext),
                   sys="Aplicación" + (" · " + mt.group(0).upper() if mt else ""))
    if "kind" not in ent and elfs:
        elfs.sort(key=lambda a: (not a["name"].lower().endswith(".elf"), len(a["name"])))
        ent.update(kind="payload", asset=_asset_rx(elfs[0]["name"], elfs[0]["name"].rsplit(".", 1)[1].lower()), sys="Payload")
    if "kind" not in ent:
        # nada que se instale solo: se guarda para seguirlo (enlace, su guía y aviso de versiones nuevas)
        build = any(re.search(r"(?i)\.(sh|bat|cmd|ps1|appimage|py)$|build", n) for n in names)
        ent.update(kind="link", sys="Seguimiento", follow=True,
                   needs=("No viene hecho: se construye en tu PC siguiendo la guía de su GitHub. Cuando tengas su carpeta "
                          "(PPSA… o CUSA…), mándala desde «Enviar» pegando su ruta." if build else
                          "No trae nada que PS5 Directo sepa instalar solo: sigue la guía de su GitHub."),
                   guide=["Ábrelo en GitHub y sigue su guía (el README).",
                          "Te aviso en la campana cuando saque una versión nueva."])
    ent["seen"] = tag or ""
    _mine_add_guide(ent)
    ent["t"] = time.time()
    ent["show"] = show if show in MINE_SHOW else "" if show == "" else _mine_guess(" ".join([real, what, " ".join(names)]))
    lst = [x for x in lst if x["id"] != ent["id"]] + [ent]
    with LOCK:
        _save_json(MINE_FILE, lst)
        _mine_apply(lst)
    mine_push()
    return {"id": ent["id"], "name": ent["name"], "kind": ent["kind"], "tag": tag, "learn": ent["kind"] == "app" and not ent.get("tid")}


def mine_learn(lt):
    """Tras instalar un añadido en .7z/.rar: la carpeta (PPSA…) nueva que ha aparecido es la suya."""
    try:
        after = E.Ftp(cfg_snapshot()).call(rec_installed)
    except Exception:
        return
    new = sorted(set(after) - set(lt.get("before") or []))
    if len(new) != 1:
        print("No sé qué carpeta es la de %s: %s" % (lt.get("id"), new or "ninguna nueva"))
        return
    lst = _mine_read()
    for x in lst:
        if x["id"] == lt.get("id") and not x.get("tid"):
            x["tid"] = new[0]
            x["sys"] = "Aplicación · " + new[0]
            x["t"] = time.time()
    with LOCK:
        _save_json(MINE_FILE, lst)
        _mine_apply(lst)
    mine_push()


_GUIDE_HOW = re.compile(r"(?i)instal|usage|how ?to|getting started|set ?up|quick ?start|uso\b|c[oó]mo|running|launch|first steps")
_GUIDE_REQ = re.compile(r"(?i)requir|prerequis|requisit|you need|you will need|dependenc|necesitas")
_GUIDE_SKIP = re.compile(r"(?i)build|compil|develop|contribut|license|credit|thank|donat|sponsor|changelog|faq|screenshot|known issues")


def _md_line(t):
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)                       # imágenes
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)                     # enlaces: se queda el texto
    t = re.sub(r"<[^>]+>", "", t)
    t = re.sub(r"[*_`]+", "", t)
    t = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", t)
    t = re.sub(r"\s+", " ", t).strip(" :")
    return t


def _short_step(t, n=150):
    t = re.split(r"(?<=[.!?])\s", t, 1)[0] if len(t) > n else t     # una frase: un paso corto, no el texto entero
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "…"


def readme_guide(repo):
    """Guía rápida de un proyecto añadido a mano, resumida de su README: los pasos de instalación y uso (cortos, como
    las demás guías) y lo que pide. Para el detalle, su README en GitHub."""
    req = urllib.request.Request(F.GH_API + "/repos/%s/readme" % repo,
                                 headers=dict(F._ua(), Accept="application/vnd.github.raw"))
    with urllib.request.urlopen(req, timeout=20) as r:
        md = r.read(400000).decode("utf-8", "replace")
    if md.lstrip().startswith("{"):                # algunas API devuelven el JSON con el contenido en base64
        try:
            import base64
            md = base64.b64decode(json.loads(md).get("content") or "").decode("utf-8", "replace")
        except Exception:
            pass
    md = re.sub(r"```.*?```", "", md, flags=re.S)
    secs, cur = [], None
    for ln in md.splitlines():
        h = re.match(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$", ln)
        if h:
            cur = {"t": _md_line(h.group(2)), "lv": len(h.group(1)), "lines": []}
            secs.append(cur)
        elif cur is not None:
            cur["lines"].append(ln)

    def items(sec):
        out = []
        for ln in sec["lines"]:
            if re.match(r"^\s*(?:[-*+]|\d+[.)])\s+\S", ln):
                t = _md_line(ln)
                if len(t) > 3 and not re.match(r"(?i)^https?://", t):
                    out.append(_short_step(t))
        if not out:                                 # sin lista: la primera frase de cada párrafo
            par = " ".join(_md_line(x) for x in sec["lines"] if x.strip()).strip()
            out = [_short_step(x) for x in re.split(r"(?<=[.!?])\s+", par) if len(x) > 12][:3]
        return out

    steps, needs = [], []
    for sec in secs:
        if _GUIDE_SKIP.search(sec["t"]):
            continue
        if _GUIDE_REQ.search(sec["t"]) and not needs:
            needs = items(sec)[:3]
        elif _GUIDE_HOW.search(sec["t"]):
            steps += items(sec)
        if len(steps) >= 6:
            break
    return {"guide": steps[:6], "needs": "; ".join(needs)[:260]}


def _mine_add_guide(ent):
    """Pone en un añadido la guía sacada de su README (si la hay). Devuelve True si ha cambiado algo."""
    try:
        g = readme_guide(ent["repo"])
    except Exception as e:
        print("Guía de %s: %s" % (ent["repo"], e))
        ent["guide_try"] = time.time()
        return True
    ent["guide_try"] = time.time()
    if not g["guide"] and not g["needs"]:
        return True
    ent["guide_src"] = "readme"
    if ent.get("kind") == "link":
        ent["guide"] = g["guide"] + ["Te aviso en la campana cuando saque una versión nueva."] if g["guide"] else ent.get("guide") or []
        ent["readme_needs"] = g["needs"]
    else:
        ent["guide"] = g["guide"]
        ent["needs"] = g["needs"]
    return True


def mine_follow():
    """Los añadidos que solo se siguen: aviso en la campana cuando sacan versión nueva. Y a los que no tienen guía se
    les hace una de su README (una vez por semana como mucho, por si el autor la añade más tarde)."""
    lst, changed = _mine_read(), False
    for x in lst:
        if x.get("guide_src") != "readme" and time.time() - float(x.get("guide_try") or 0) > 7 * 86400:
            changed = _mine_add_guide(x) or changed
    for x in lst:
        if x.get("kind") != "link":
            continue
        new = rec_latest(x["repo"])
        if new and x.get("seen") and new != x["seen"]:
            notify("info", "Versión nueva de %s: %s" % (x["name"], new),
                   "Lo sigues en Descubrir › Añadidos por ti. Mira su GitHub para ver qué cambia.",
                   {"tab": "Library", "view": "rec"}, key="mine:%s:%s" % (x["id"], new))
        if new and new != x.get("seen"):
            x["seen"] = new
            changed = True
    if changed:
        with LOCK:
            _save_json(MINE_FILE, lst)
            _mine_apply(lst)


def mine_del(cid):
    lst = [x for x in _mine_read() if x["id"] != cid]
    with LOCK:
        _save_json(MINE_FILE, lst)
        _mine_apply(lst)
        dl = dict(SETTINGS.get("mine_del") or {})
        dl[cid] = time.time()
        SETTINGS["mine_del"] = dl
    save_settings()
    mine_push()
    return {}


# «Añadidos por ti» compartidos: la lista también se guarda EN LA CONSOLA, así el PC, el móvil sin PC u otro PC
# tienen la misma. Gana el último cambio (al añadir, al cambiar de sección o al quitar).
PS5_MINE_PATH = "/data/ps5directo/anadidos.json"


def _mine_t(x):
    return float(x.get("t") or x.get("added") or 0)


def mine_sync(f):
    buf = bytearray()
    try:
        f.retrbinary("RETR " + PS5_MINE_PATH, buf.extend, 65536)
        con = json.loads(bytes(buf).decode("utf-8", "replace") or "{}")
    except Exception:
        con = {}
    citems = {x["id"]: x for x in con.get("items") or [] if isinstance(x, dict) and x.get("id") and x.get("repo")}
    cdel = {k: float(v) for k, v in (con.get("deleted") or {}).items() if isinstance(v, (int, float))}
    loc = {x["id"]: x for x in _mine_read()}
    ldel = {k: float(v) for k, v in (SETTINGS.get("mine_del") or {}).items()}
    dele = dict(cdel)
    for k, v in ldel.items():
        dele[k] = max(v, dele.get(k, 0))
    merged = {}
    for cid in set(citems) | set(loc):
        a, b = loc.get(cid), citems.get(cid)
        x = a if not b else b if not a else (a if _mine_t(a) >= _mine_t(b) else b)
        if dele.get(cid, 0) >= _mine_t(x):
            continue                                  # se quitó después de añadirlo (aquí o en otro sitio)
        merged[cid] = x
    lst = sorted(merged.values(), key=_mine_t)[:MINE_MAX]
    cutoff = time.time() - 180 * 86400            # lo quitado hace más de medio año ya no hace falta recordarlo
    dele = {k: v for k, v in dele.items() if v > cutoff}
    if [x["id"] for x in lst] != [x["id"] for x in _mine_read()] or any(
            json.dumps(x, sort_keys=True) != json.dumps(loc.get(x["id"]), sort_keys=True) for x in lst):
        with LOCK:
            _save_json(MINE_FILE, lst)
            _mine_apply(lst)
    if dele != ldel:
        with LOCK:
            SETTINGS["mine_del"] = dele
        save_settings()
    new_con = {"_como": "Lo escribe PS5 Directo: tus «Añadidos por ti», para que el PC y el móvil tengan los mismos.",
               "items": lst, "deleted": dele}
    if json.dumps(new_con.get("items"), sort_keys=True) != json.dumps(list(citems.values()), sort_keys=True) or dele != cdel:
        try:
            f.mkd(PS5_VER_DIR)
        except ftplib.all_errors:
            pass
        f.storbinary("STOR " + PS5_MINE_PATH, io.BytesIO(json.dumps(new_con, ensure_ascii=False, indent=1).encode("utf-8")))


def mine_push():
    """Tras añadir, cambiar o quitar: se apunta en la consola en segundo plano (si no está, ya se hará luego)."""
    def run():
        try:
            E.Ftp(cfg_snapshot()).call(mine_sync)
        except Exception as e:
            print("No pude guardar tus añadidos en la consola: %s" % e)
    threading.Thread(target=run, daemon=True).start()


try:
    _mine_apply(_mine_read())
except Exception as _e:
    print("No pude leer tus añadidos de GitHub: %s" % _e)


def rec_install(cid, update=False):
    """Pone en la cola la ultima version oficial (su GitHub) de un programa de «Recomendados». Con update, lo nuevo
    se copia encima de lo que hay (se conservan ajustes, partidas y lo que tengas dentro de su carpeta)."""
    c = next((x for x in F.CATALOG if x["id"] == cid and x["kind"] == "app"), None)
    if not c:
        raise E.PipeError("No lo conozco")
    repo = rec_repo(c)
    tag, assets = F.github_release(repo)
    if not tag:
        raise E.PipeError("%s no tiene ninguna versión publicada en su GitHub ahora mismo: github.com/%s/releases"
                          % (c["name"], repo))
    REC_LATEST[repo] = (time.time(), tag)
    a = F.pick_asset(assets, c["asset"])
    if not a:
        raise E.PipeError("La última versión de %s (%s) no trae un archivo que sepa instalar. Míralo en su GitHub: "
                          "github.com/%s/releases" % (c["name"], tag or "?", repo))
    job = new_job([a["browser_download_url"]], "", "/data/homebrew", title="%s %s" % (c["name"], tag), where="ps5")
    job["exact_name"] = True
    job["fmt_set"] = True
    job["rec_ver"] = {"id": cid, "tag": tag}
    if c.get("learn"):
        try:
            job["learn_tid"] = {"id": cid, "before": sorted(E.Ftp(cfg_snapshot()).call(rec_installed))}
        except Exception:
            pass
    if update:
        job["merge_into"] = True
        job["title"] = "%s: actualizar a %s" % (c["name"], tag)
    with WAKE:
        JOBS.append(job)
        WAKE.notify_all()
    save_jobs()
    return {"id": job["id"], "tag": tag, "file": a.get("name")}


# ---------------------------------------------------------------------------
# Emuladores de «Recomendados»: version instalada frente a la de su GitHub, poner tu BIOS, enviar tus juegos a su
# carpeta, y ver (y retocar) sus ajustes y registros.
# ---------------------------------------------------------------------------

EMU_VER_FILE = os.path.join(DATA_DIR, "emu_versions.json")
REC_LATEST = {}          # repo -> (t, tag)
EMU_T = [0.0]
EMU_EDIT_EXT = (".ini", ".cfg", ".json", ".txt")


def _emu_vers():
    try:
        with open(EMU_VER_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


# Qué versión de cada app se instaló, guardado también EN LA CONSOLA: así el PC, el móvil sin PC u otro PC saben lo
# mismo (si no, el que no la instaló cree que todo está por actualizar).
PS5_VER_DIR = "/data/ps5directo"
PS5_VER_PATH = PS5_VER_DIR + "/versiones.json"
_CVERS = {"t": 0.0, "d": {}}


def _console_vers_read(f):
    buf = bytearray()
    try:
        f.retrbinary("RETR " + PS5_VER_PATH, buf.extend, 65536)
        d = json.loads(bytes(buf).decode("utf-8", "replace") or "{}")
        return {k: v for k, v in d.items() if isinstance(k, str) and isinstance(v, dict) and v.get("tag")}
    except Exception:
        return {}


def _console_vers_write(f, d):
    try:
        f.mkd(PS5_VER_DIR)
    except ftplib.all_errors:
        pass
    f.storbinary("STOR " + PS5_VER_PATH, io.BytesIO(json.dumps(d, indent=1).encode("utf-8")))


def console_vers_sync(f, installed_ids):
    """Junta lo que sabe este equipo con lo que hay en la consola. Gana la instalación más reciente."""
    con = _console_vers_read(f)
    loc = _emu_vers()
    lt = SETTINGS.get("emu_vers_t") or {}
    changed_c = changed_l = False
    for cid, tag in loc.items():
        c = con.get(cid)
        t = float(lt.get(cid) or 0)
        if cid in installed_ids and (not c or (c.get("tag") != tag and t > float(c.get("t") or 0))):
            con[cid] = {"tag": tag, "t": t or time.time()}
            changed_c = True
    for cid, c in con.items():
        if loc.get(cid) != c["tag"] and float(c.get("t") or 0) >= float(lt.get(cid) or 0):
            loc[cid] = c["tag"]
            lt[cid] = float(c.get("t") or 0)
            changed_l = True
    if changed_l:
        _save_json(EMU_VER_FILE, loc)
        with LOCK:
            SETTINGS["emu_vers_t"] = lt
        save_settings()
    if changed_c:
        try:
            _console_vers_write(f, con)
        except ftplib.all_errors as e:
            print("No pude guardar las versiones en la consola: %s" % e)
    _CVERS.update(t=time.time(), d=con)


def console_vers_mark(cid, tag):
    """Tras instalar o actualizar: lo apunta en la consola (en segundo plano, sin parar nada)."""
    with LOCK:
        lt = dict(SETTINGS.get("emu_vers_t") or {})
        lt[cid] = time.time()
        SETTINGS["emu_vers_t"] = lt
    save_settings()

    def run():
        try:
            def go(f):
                con = _console_vers_read(f)
                con[cid] = {"tag": tag, "t": lt[cid]}
                _console_vers_write(f, con)
            E.Ftp(cfg_snapshot()).call(go)
        except Exception as e:
            print("No pude apuntar la versión en la consola: %s" % e)
    threading.Thread(target=run, daemon=True).start()


_LATEST_FILE = os.path.join(DATA_DIR, "rec-latest.json")
_LATEST_LOCK = threading.Lock()
_LATEST_LOADED = False
_LATEST_RETRY = {}


def _latest_cached(repo):
    global _LATEST_LOADED
    with _LATEST_LOCK:
        if not _LATEST_LOADED:
            _LATEST_LOADED = True
            try:
                with open(_LATEST_FILE, encoding="utf-8") as fh:
                    saved = json.load(fh)
                for name, value in saved.items():
                    if (isinstance(value, list) and len(value) == 2
                            and isinstance(value[0], (int, float)) and isinstance(value[1], str)):
                        REC_LATEST.setdefault(name, tuple(value))
            except (OSError, ValueError, AttributeError):
                pass
        return REC_LATEST.get(repo, (0, ""))


def rec_latest(repo, max_age=6 * 3600):
    stamp, previous = _latest_cached(repo)
    now = time.time()
    if now - stamp < max_age or _LATEST_RETRY.get(repo, 0) > now:
        return previous
    try:
        tag = F.github_release(repo)[0]
    except Exception:
        tag = ""
    if not tag:
        _LATEST_RETRY[repo] = now + 60
        return previous
    with _LATEST_LOCK:
        REC_LATEST[repo] = (time.time(), tag)
        saved = dict(sorted(REC_LATEST.items(), key=lambda x: x[1][0], reverse=True)[:512])
        try:
            _save_json(_LATEST_FILE, saved)
        except OSError:
            pass
    return tag


GH_NOTES = {}        # repo -> (hora, [releases])


def _md_translate(body, to):
    """Traduce las notas de una versión línea a línea, sin romper listas, títulos ni código."""
    lines = body.split("\n")
    idx, texts, code = [], [], False
    for i, ln in enumerate(lines):
        if ln.strip().startswith("```"):
            code = not code
            continue
        m = re.match(r"^(\s*(?:[-*+]\s+|\d+[.)]\s+|#{1,6}\s+|>\s*)*)(.*)$", ln)
        txt = m.group(2).strip()
        if code or not re.search(r"[A-Za-zÀ-ÿ]{3}", txt) or re.fullmatch(r"(!?\[[^\]]*\]\([^)]*\)|<[^>]+>|https?://\S+)\s*", txt):
            continue
        idx.append((i, m.group(1)))
        texts.append(txt)
        if len(texts) >= 160:
            break
    if not texts:
        return body
    out = tr_texts(texts, to)
    for (i, pre), t in zip(idx, out):
        if t:
            t = re.sub(r"\*\*\s*(.+?)\s*\*\*", r"**\1**", t)
            t = re.sub(r"`\s*([^`]+?)\s*`", r"`\1`", t)
            lines[i] = pre + t
    return "\n".join(lines)


def gh_notes(repo, have="", to=""):
    """Las notas de las versiones de un proyecto de GitHub más nuevas que la que tienes (como mucho 6)."""
    repo = (repo or "").strip().strip("/")
    if not re.match(r"^[\w.-]+/[\w.-]+$", repo):
        raise E.PipeError("Ese proyecto no está en GitHub")
    hit = GH_NOTES.get(repo.lower())
    if hit and time.time() - hit[0] < 1800:
        rels = hit[1]
    else:
        try:
            host = F.repo_host(repo)
            req = urllib.request.Request((F.GH_API if host == "https://github.com" else host + "/api/v1")
                                         + "/repos/%s/releases?per_page=15" % repo, headers=F._ua())
            with urllib.request.urlopen(req, timeout=20) as r:
                rels = [x for x in json.load(r) if not x.get("draft")]
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                raise E.PipeError("GitHub ha limitado las consultas desde tu conexión: prueba en un rato o léelas en GitHub")
            raise E.PipeError("No he podido leer las notas en GitHub (%s)" % E.net_reason(e))
        except Exception as e:
            raise E.PipeError("No he podido leer las notas en GitHub (%s)" % E.net_reason(e))
        GH_NOTES[repo.lower()] = (time.time(), rels)
    norm = lambda t: re.sub(r"^[vV]", "", (t or "").strip()).lower()
    have_n = norm(have)
    out = []
    for x in rels:
        tag = x.get("tag_name") or ""
        if have_n and have_n not in ("propio",):
            if norm(tag) == have_n:
                break
            if re.search(r"\d", have_n) and re.search(r"\d", tag) and _vtuple(tag) < _vtuple(have_n):
                break
        if x.get("prerelease") and out == [] and any(not y.get("prerelease") for y in rels):
            continue          # las de prueba solo si no hay otra cosa
        out.append({"tag": tag, "name": (x.get("name") or tag).strip(), "date": (x.get("published_at") or "")[:10],
                    "url": x.get("html_url") or "", "body": (x.get("body") or "").strip()[:8000]})
        if len(out) >= (6 if have_n else 1):
            break
    if to:
        for it in out:
            it["body"] = _md_translate(it["body"], to)
    return {"items": out, "url": "https://github.com/%s/releases" % repo}


# ---------------------------------------------------------------------------
# Jugar en el PC: PS5 Directo no emite nada; abre chiaki-ng (si lo tienes) directo en tu consola
# ---------------------------------------------------------------------------
CHIAKI_FLATPAK = "io.github.streetpea.Chiaki4deck"


def chiaki_find():
    """El chiaki-ng del PC: el que elegiste, o el de los sitios donde suele instalarse."""
    import glob
    import shutil
    own = (SETTINGS.get("chiaki_path") or "").strip()
    if own and os.path.isfile(own):
        return [own]
    cands = []
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                     os.path.join(os.environ.get("LOCALAPPDATA") or "", "Programs"), os.environ.get("LOCALAPPDATA"),
                     os.path.join(os.path.expanduser("~"), "Downloads"), os.path.join(os.path.expanduser("~"), "Desktop")):
            if base:
                cands += glob.glob(os.path.join(base, "chiaki*", "chiaki*.exe")) + \
                    glob.glob(os.path.join(base, "chiaki*", "*", "chiaki*.exe"))
    elif sys.platform == "darwin":
        cands += glob.glob("/Applications/chiaki*.app/Contents/MacOS/chiaki*") + \
            glob.glob(os.path.expanduser("~/Applications/chiaki*.app/Contents/MacOS/chiaki*"))
    else:
        for n in ("chiaki-ng", "chiaki"):
            w = shutil.which(n)
            if w:
                cands.append(w)
        cands += glob.glob(os.path.expanduser("~/Applications/chiaki*.AppImage")) + \
            glob.glob(os.path.expanduser("~/Downloads/chiaki*.AppImage"))
    cands = [c for c in cands if os.path.isfile(c) and not re.search(r"(?i)unins|setup|install", os.path.basename(c))]
    if cands:
        return [sorted(cands, key=lambda c: ("ng" not in c.lower(), len(c)))[0]]
    if os.name != "nt" and sys.platform != "darwin" and shutil.which("flatpak"):
        try:
            r = subprocess.run(["flatpak", "info", CHIAKI_FLATPAK], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
            if r.returncode == 0:
                return ["flatpak", "run", CHIAKI_FLATPAK]
        except Exception:
            pass
    return None


def ps5_discover(host, timeout=1.5):
    """Pregunta a la consola por la red local si está encendida o en reposo (el «SRCH» que usa cualquier
    Remote Play: sin cuentas ni claves). Devuelve {"state": "on"|"standby", "name": ...} o None."""
    import socket
    if not host:
        return None
    msg = b"SRCH * HTTP/1.1\ndevice-discovery-protocol-version:00030010\n"
    try:
        sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sk.settimeout(timeout)
        try:
            for _ in range(2):
                sk.sendto(msg, (host, 9302))
                try:
                    data = sk.recv(2048).decode("utf-8", "replace")
                    break
                except socket.timeout:
                    data = ""
        finally:
            sk.close()
    except OSError:
        return None
    if not data:
        return None
    head = data.split("\n", 1)[0]
    kv = dict(ln.split(":", 1) for ln in data.splitlines()[1:] if ":" in ln)
    return {"state": "on" if " 200" in head else "standby" if "620" in head else "other",
            "name": (kv.get("host-name") or "").strip()}


def rp_state():
    exe = chiaki_find()
    host = E.clean_host(SETTINGS.get("ps5_ip") or "")[0]
    d = ps5_discover(host)
    return {"chiaki": bool(exe), "path": (exe or [""])[-1] if exe and exe[0] != "flatpak" else ("Flatpak" if exe else ""),
            "own": bool(SETTINGS.get("chiaki_path")), "host": host, "console": d,
            "nick": SETTINGS.get("rp_nick") or (d or {}).get("name") or ""}


def rp_play(open_only=False, full=False, ds=False, nick=""):
    exe = chiaki_find()
    if not exe:
        raise E.PipeError("No encuentro chiaki-ng en este PC: instálalo o dime dónde está")
    host = E.clean_host(SETTINGS.get("ps5_ip") or "")[0]
    nick = (nick or SETTINGS.get("rp_nick") or "").strip()
    if not open_only:
        d = ps5_discover(host) or {}
        nick = nick or d.get("name") or ""
        if not host or not nick:
            raise E.PipeError("No sé el nombre de tu consola: escríbelo tal como sale en chiaki-ng")
        if d.get("state") == "standby":
            open_only = True       # dormida: chiaki-ng normal la despierta al elegirla
    args = list(exe) + ([] if open_only else ["stream", nick, host] + (["--fullscreen"] if full else []) +
                        (["--dualsense"] if ds else []))
    kw = {"creationflags": 0x00000008 | 0x00000200} if os.name == "nt" else {"start_new_session": True}
    subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     cwd=os.path.dirname(exe[-1]) if exe[0] != "flatpak" else None, **kw)
    return {"opened": "app" if open_only else "stream"}


def ver_newer(new, cur, cid=""):
    """¿La versión «new» es más nueva que la que tienes? Por número; si el número es MENOR (p. ej. 1.000.000 tras la
    1.219.029) solo cuenta como nueva si su autor la publicó después de que pusieras la tuya (ha cambiado de numeración)."""
    if not new or not cur or new == cur:
        return False
    a, b = _ver_tuple(new), _ver_tuple(cur)
    if a and b:                                      # 1.0 y 1.0.0 son la misma
        n = max(len(a), len(b))
        a, b = a + (0,) * (n - len(a)), b + (0,) * (n - len(b))
    if not a or not b or a == b:
        return new != cur and not (a and a == b)
    if a > b:
        return True
    put = float((SETTINGS.get("emu_vers_t") or {}).get(cid) or 0)
    c = next((x for x in F.CATALOG if x["id"] == cid), None)
    d = F.GH_DATES.get(rec_repo(c).lower(), "") if c else ""
    try:
        pub = time.mktime(time.strptime(d[:19], "%Y-%m-%dT%H:%M:%S")) if d else 0
    except ValueError:
        pub = 0
    return bool(put and pub and pub > put + 86400)


def emu_news():
    """Cada 6 h: si hay version nueva de un emulador que tienes, avisa en la campana (una vez por version)."""
    try:
        mine_follow()
    except Exception as e:
        print("Añadidos: %s" % e)
    try:
        ampr_auto_console()
    except Exception as e:
        print("AMPR automático: %s" % e)
    gu_news()
    vers = _emu_vers()
    for c in F.CATALOG:
        if c.get("kind") != "app" or c["id"] not in vers:
            continue
        new = rec_latest(rec_repo(c))
        if new and ver_newer(new, vers[c["id"]], c["id"]):
            notify("info", "Versión nueva de %s: %s" % (c["name"], new),
                   "Tienes la %s. En Descubrir, «Qué cambia» te enseña sus novedades y «Actualizar» la pone sin tocar "
                   "tus ajustes, partidas, BIOS ni contenido." % vers[c["id"]], {"tab": "Library", "view": "rec"}, key="emu:%s:%s" % (c["id"], new))


def _emu_cat(cid):
    c = next((x for x in F.CATALOG if x["id"] == cid and x.get("emu")), None)
    if not c:
        raise E.PipeError("No es un emulador que conozca")
    return c


def _emu_join(base, sub):
    """Carpeta de un emulador: relativa a su base, absoluta, o la propia base («.»)."""
    sub = (sub or "").strip()
    if sub in ("", "."):
        return base
    if sub.startswith("/"):
        return sub
    return base.rstrip("/") + "/" + sub


def emu_dirs(f, c):
    """Carpeta del emulador instalado y la carpeta donde guarda tus cosas."""
    em = c["emu"]
    app = None
    for t in [c["tid"]] + list(c.get("also") or []):
        for base in ("/data/homebrew", "/mnt/ext0/homebrew", "/mnt/ext1/homebrew", "/mnt/usb0/homebrew",
                     "/mnt/usb1/homebrew", "/user/app"):
            if _ftp_isdir(f, "%s/%s" % (base, t)):
                app = "%s/%s" % (base, t)
                break
        if app:
            break
    data_on = _ftp_isdir(f, em["data"])
    base = em["data"] if (em.get("fixed") or data_on) else app
    return {"app": app, "data": em["data"], "data_on": data_on, "base": base}


def _ftp_files(f, d):
    try:
        return [(n, v) for n, v in E.ftp_listdir(f, d)]
    except ftplib.all_errors:
        return None


def emu_info(cid):  # lo usa la ventana de «Instalar» y la de ajustes del emulador
    c = _emu_cat(cid)
    em = c["emu"]

    def work(f):
        d = emu_dirs(f, c)
        out = {"dirs": d, "bios": [], "games": None, "files": [], "extra": []}
        if not d["base"]:
            return out

        def files_in(sub):
            if not sub:
                return None
            lst = _ftp_files(f, _emu_join(d["base"], sub))
            if lst is None:
                return None
            return [{"name": n, "size": v.get("size") if isinstance(v, dict) else None,
                     "dir": bool(isinstance(v, dict) and v.get("type") == "dir")} for n, v in lst]
        out["bios"] = (files_in(em["bios"]) or []) if em.get("bios") else []
        if em.get("bios") == ".":                 # su carpeta es la de todo: solo cuentan los archivos de BIOS
            out["bios"] = [x for x in out["bios"] if not x["dir"] and _ext(x["name"]) in (em.get("bios_ext") or [])]
        g = files_in(em.get("games"))
        if g and em.get("bios") == em.get("games"):   # el firmware va en la misma carpeta que los juegos
            g = [x for x in g if x["dir"] or _ext(x["name"]) not in (em.get("bios_ext") or [])]
            out["bios"] = [x for x in out["bios"] if not x["dir"] and _ext(x["name"]) in (em.get("bios_ext") or [])]
        out["games"] = None if g is None else len(g)
        for x in em.get("extra_dirs") or []:
            lst = files_in(x["dir"])
            out["extra"].append({"dir": x["dir"], "what": x["what"], "n": len(lst) if lst is not None else None})
        for rel in em.get("files") or []:
            roots = [d["base"]] + ([d["app"]] if d["app"] and d["app"] != d["base"] else [])
            if rel.endswith("/"):
                for r in roots:
                    lst = _ftp_files(f, r + "/" + rel.rstrip("/"))
                    if lst:
                        for n, v in lst[:40]:
                            if isinstance(v, dict) and v.get("type") == "dir":
                                continue
                            out["files"].append({"path": "%s/%s%s" % (r, rel, n), "rel": rel + n,
                                                 "size": v.get("size") if isinstance(v, dict) else None})
                        break
                continue
            for r in roots:
                parent, name = posixpath.split(r + "/" + rel)
                lst = _ftp_files(f, parent) or []
                hit = next((v for n, v in lst if n == name), None)
                if hit is not None:
                    out["files"].append({"path": parent + "/" + name, "rel": rel,
                                         "size": hit.get("size") if isinstance(hit, dict) else None})
                    break
        for x in out["files"]:
            x["edit"] = x["rel"].lower().endswith(EMU_EDIT_EXT[:3])
        return out
    out = E.Ftp(cfg_snapshot()).call(work)
    out.update(name=c["name"], id=cid, bios_what=em.get("bios_what"), bios_dir=em.get("bios") or "",
               games_dir=em.get("games") or "", games_label=em.get("games_label") or "", exp=bool(c.get("exp")),
               needs=c.get("needs") or "", installed=bool(out["dirs"].get("app")), tid=c["tid"],
               saves=any(e["id"] == c["tid"] or c["tid"] in (e.get("also") or []) for e in EMU_SAVES),
               exts=F.emu_formats(cid).get("games") or [], need=F.emu_formats(cid).get("need") or [],
               guide=em.get("guide") or [], ver=_emu_vers().get(cid) or "", latest=rec_latest(rec_repo(c)))
    return out


def _emu_path_ok(cid, path):
    info = emu_info(cid)
    ok = {x["path"]: x for x in info["files"]}
    if path not in ok:
        raise E.PipeError("Ese archivo no es de %s" % info["name"])
    return ok[path]


def _zftpd_or_fail(what):
    z = F.Zftpd(cfg_snapshot().get("ps5_ip") or "")
    if not z.alive():
        raise E.PipeError("Para %s desde aquí hace falta zftpd en la consola: inícialo en Biblioteca › "
                          "⭐ Recomendados › zftpd y vuelve a probar." % what)
    return z


def title_launch(tid):
    """Abre en la consola un titulo instalado (con zftpd), como si lo eligieras en su menu."""
    tid = (tid or "").upper()
    if not re.match(r"^[A-Z]{4}\d{5}$", tid):
        raise E.PipeError("Title ID no válido")
    r = _zftpd_or_fail("abrirlo").launch(tid)
    if not r.get("ok") and str(r.get("status")) != "ok":
        raise E.PipeError("La consola no lo ha abierto: %s" % (r.get("message") or r.get("error") or "sin respuesta"))
    threading.Thread(target=after_launch, args=(tid,), daemon=True).start()
    return {"tid": tid}


# ---------------------------------------------------------------------------
# Desinstalar un título que instaló la consola (desde un .pkg). PS5 Directo no lo hace por su cuenta: se lo pide al
# desinstalador de la propia consola a través de un payload que ya lo trae y lo enseña en su web, primero zftpd
# (1.7.0 o posterior) y si no el ayudante de PS5Upload (si deja entrar desde la red). Las partidas no se tocan.
# ---------------------------------------------------------------------------
UNINST_ERR = {
    "game_running": "Está abierto en la consola: ciérralo antes (botón PS › cerrar) y vuelve a probar.",
    "own_tile": "Es el icono del propio ayudante de PS5Upload: se quita desde sus ajustes.",
    "system_title": "Es parte del sistema de la consola: no se desinstala.",
    "bad_title_id": "Title ID no válido.",
    "token": "El ayudante de PS5Upload ha cambiado su código de acceso: vuelve a probar.",
    "forbidden": "El ayudante de PS5Upload no deja entrar desde el PC: en sus ajustes activa «Permitir otros dispositivos de la red».",
}


def _uninst_ways(cfg=None):
    cfg = cfg or cfg_snapshot()
    ip = cfg.get("ps5_ip") or ""
    z, u = F.Zftpd(ip), F.Ps5uHelper(ip)
    out = {"zftpd": False, "zftpd_old": False, "ps5u": False}
    if ip and z.alive():
        if z.has_uninstall():
            out["zftpd"] = True
        else:
            out["zftpd_old"] = True
    if ip and not out["zftpd"] and u.alive():
        out["ps5u"] = True
    return out, z, u


def title_uninstall_check():
    w, _, _ = _uninst_ways()
    w["via"] = "zftpd" if w["zftpd"] else "ps5u" if w["ps5u"] else ""
    return w


def title_uninstall(tid):
    tid = (tid or "").upper()
    if not re.match(r"^[A-Z]{4}\d{5}$", tid):
        raise E.PipeError("Title ID no válido")
    if tid.startswith("NPXS"):
        raise E.PipeError(UNINST_ERR["system_title"])
    w, z, u = _uninst_ways()
    if w["zftpd"]:
        r = z.uninstall(tid)
        if not (r.get("ok") is True or str(r.get("status")) == "ok"):
            m = str(r.get("message") or r.get("error") or "sin respuesta")
            if "unavailable" in m.lower():
                m = "su desinstalador no ha arrancado (hace falta el cargador de ELF del jailbreak en el puerto 9021)"
            raise E.PipeError("La consola no lo ha desinstalado: %s" % m)
        via = "zftpd"
    elif w["ps5u"]:
        try:
            r = u.uninstall(tid)
        except F.Ps5uRefused as e:
            raise E.PipeError(UNINST_ERR.get(e.code) or ("La consola no lo ha desinstalado: %s" % e))
        if r.get("still_present"):
            raise E.PipeError("La consola dice que lo ha quitado, pero sigue ahí. Reinicia la consola y mira si sigue.")
        via = "PS5Upload"
    elif w["zftpd_old"]:
        raise E.PipeError("Tu zftpd es anterior a la 1.7.0 y no sabe desinstalar: actualízalo en Biblioteca › "
                          "⭐ Recomendados › zftpd y vuelve a probar.")
    else:
        raise E.PipeError("Para desinstalarlo desde aquí hace falta zftpd en la consola (Biblioteca › ⭐ Recomendados › "
                          "zftpd). Si no, hazlo en la PS5: ponte encima de su icono, botón Options › «Eliminar».")
    try:
        print("Desinstalado %s con %s" % (tid, via))
    except Exception:
        pass
    return {"tid": tid, "via": via}


# ---------------------------------------------------------------------------
# ShadowMountPlus 1.7: trae web y API propias en la consola (puerto 10101). Con ella instala .pkg (base, parches y
# DLC), y dice su versión, sus ajustes y la política de fakelib de cada título. PS5 Directo solo LEE su API
# documentada (/api/v1/version, settings, games); instalar se hace en su web, que es quien sabe hacerlo.
# ---------------------------------------------------------------------------
SMP = {"t": 0.0, "d": None}
SMP_PORT = 10101


def _smp_post(ip, route, body=None, timeout=4):
    req = urllib.request.Request("http://%s:%d%s" % (E.clean_host(ip)[0], SMP_PORT, route),
                                 data=json.dumps(body or {}).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "PS5Directo"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        j = json.loads(r.read(4 * 1024 * 1024).decode("utf-8", "replace") or "{}")
    return j if isinstance(j, dict) else {}


def smp_info(fresh=False):
    """{"on": bool, "ver", "url", "caps", "pkg": bool, "settings": {...}} de ShadowMountPlus 1.7+ (cache de 60 s)."""
    if not fresh and SMP["d"] is not None and time.time() - SMP["t"] < 60:
        return SMP["d"]
    ip = SETTINGS.get("ps5_ip") or ""
    d = {"on": False, "ver": "", "url": "", "caps": [], "pkg": False, "settings": {}}
    if ip:
        try:
            v = _smp_post(ip, "/api/v1/version")
            if v.get("status") == 0 or v.get("shadowmount_version"):
                caps = [str(c) for c in v.get("capabilities") or [] if isinstance(c, str)][:80]
                d.update(on=True, ver=str(v.get("shadowmount_version") or "")[:30], caps=caps,
                         url="http://%s:%d/" % (E.clean_host(ip)[0], SMP_PORT),
                         pkg=any("pkg" in c.lower() or "install" in c.lower() for c in caps))
                try:
                    st = _smp_post(ip, "/api/v1/settings")
                    d["settings"] = {k: st[k] for k in ("update_emulators", "auto_update_ampr", "quiet_mode",
                                                        "allow_lan_access") if k in st}
                except Exception:
                    pass
        except Exception:
            pass
    SMP.update(t=time.time(), d=d)
    return d


def smp_game(tid):
    """Lo que ShadowMountPlus sabe de un título (o None): fakelib_enabled, fakelib_effective_enabled…"""
    ip = SETTINGS.get("ps5_ip") or ""
    if not ip or not tid or not smp_info().get("on"):
        return None
    try:
        g = _smp_post(ip, "/api/v1/games", {"include_size": False}, timeout=8)
    except Exception:
        return None
    for x in g.get("games") or []:
        if isinstance(x, dict) and str(x.get("title_id") or "").upper() == tid.upper():
            return x
    return None


PKG = {"path": "", "t": 0}


def pkg_dir(dest):
    """Dónde se deja un .pkg: en /data/pkg, salvo que el destino sea un USB o disco externo; ahí va a su raíz, que es
    donde lo buscan PS4Mount (para abrirlo sin instalar) y el instalador de ShadowMountPlus."""
    m = re.match(r"^(/mnt/(?:usb|ext)\d+)(?:/|$)", dest or "")
    if m:
        return m.group(1)
    # de 12.00 a 13.60 un .pkg de PS5 no se instala: Kraken Mount lo abre si está en /data/homebrew (o una carpeta dentro)
    if fpkg_kraken() and re.match(r"^/data/homebrew(/[^/]+)?/?$", dest or ""):
        return dest.rstrip("/")
    return "/data/pkg"


def pkg_install(path, overwrite=False):
    """Instala un .pkg que ya esta en la consola (con zftpd). No firma ni cambia nada: instala lo que tu le das."""
    path = fm_clean(path)
    if not path.lower().endswith(".pkg") or not path.startswith(("/data/", "/mnt/")):
        raise E.PipeError("Elige un archivo .pkg de la consola")
    try:
        z = _zftpd_or_fail("instalar .pkg")
    except E.PipeError:
        sm = smp_info(fresh=True)          # sin zftpd: ShadowMountPlus 1.7 los instala desde su web
        if sm.get("on"):
            return {"smp": sm["url"], "ver": sm["ver"], "path": path}
        raise
    r = z.install(path, overwrite)
    if r.get("already"):
        return {"already": True, "path": path}
    if not r.get("ok", True):
        raise E.PipeError("La consola no aceptó el paquete: %s" % (r.get("message") or r.get("error") or "?"))
    PKG.update(path=path, t=time.time())
    return {"started": True, "path": path}


def pkg_state():
    try:
        st = F.Zftpd(cfg_snapshot().get("ps5_ip") or "").install_status()
    except Exception as e:
        return {"active": False, "error": str(e), "path": PKG["path"]}
    return {"active": bool(st.get("active")), "progress": st.get("progress") or 0, "error": st.get("error") or 0,
            "title_id": st.get("title_id") or "", "path": PKG["path"] or st.get("path") or ""}


def emu_read(cid, path):
    meta = _emu_path_ok(cid, path)
    buf = bytearray()
    size = meta.get("size") or 0
    start = max(0, size - 400 * 1024) if size and not meta["edit"] else 0

    def work(f):
        def cb(b):
            buf.extend(b)
            if len(buf) > 1024 * 1024:
                raise E.Cancelled()
        try:
            f.retrbinary("RETR " + path, cb, 65536, rest=start or None)
        except E.Cancelled:
            pass
    E.Ftp(cfg_snapshot()).call(work)
    return {"text": bytes(buf).decode("utf-8", "replace"), "cut": bool(start), "edit": meta["edit"], "path": path}


def emu_write(cid, path, text):
    meta = _emu_path_ok(cid, path)
    if not meta["edit"]:
        raise E.PipeError("Ese archivo solo se puede ver")
    data = str(text).encode("utf-8")
    if len(data) > 1024 * 1024:
        raise E.PipeError("Demasiado grande")

    def work(f):
        old = bytearray()
        f.retrbinary("RETR " + path, old.extend, 65536)
        f.storbinary("STOR " + path + ".bak", io.BytesIO(bytes(old)))
        f.storbinary("STOR " + path, io.BytesIO(data))
    E.Ftp(cfg_snapshot()).call(work)
    return {"saved": path, "backup": path + ".bak"}


def _emu_inside(paths):
    """Lo que hay dentro de los comprimidos y carpetas elegidos (solo nombres): {ruta: [nombres] o None si no se puede ver}."""
    exe, out = E.find_7z(cfg_snapshot().get("sevenzip_path")), {}
    firsts = {}
    for p in paths:
        if os.path.isfile(p) and E.is_archive(os.path.basename(p)):
            firsts.setdefault((os.path.dirname(p), E.set_key(os.path.basename(p))), {})[os.path.basename(p)] = p
    for (d, _), orig in firsts.items():
        names = list(orig)
        first = E.first_volume(names) or names[0]
        try:
            ent = E.open_7z(exe, os.path.join(d, first), list(cfg_snapshot().get("passwords") or [])
                            + E.password_guesses([first]))[0] if exe else None
            got = [e["path"] for e in ent if not e["dir"]] if ent else None
        except Exception:
            got = None
        for n in names:
            out[orig[n]] = got
    for p in paths:
        if os.path.isdir(p):
            got = []
            for r, _, fs in os.walk(p):
                got += [os.path.relpath(os.path.join(r, f), p) for f in fs]
                if len(got) > 2000:
                    break
            out[p] = got
    return out


def _ext(n):
    return os.path.splitext(n)[1].lower()


def emu_check(cid, what, paths):
    """Mira lo que has elegido antes de mandarlo: {"bad": [los que ese emulador no abre], "pack": cuántos se descomprimen
    antes, "exts": [lo que abre]}. No bloquea nada: solo avisa."""
    c = _emu_cat(cid)
    em, fm = c["emu"], F.emu_formats(cid)
    exts = list(fm.get("games") or []) + list(fm.get("route") or {}) if what == "games" else \
        list(em.get("bios_ext") or []) if what == "bios" else \
        next((list(x.get("ext") or []) for x in em.get("extra_dirs") or [] if x["dir"] == what), [])
    paths = [p for p in paths if p and os.path.exists(p)]
    inside = {} if fm.get("arc") and what == "games" else _emu_inside(paths)
    bad, pack = [], set()
    for p in paths:
        n = os.path.basename(p.rstrip("/\\"))
        names = inside.get(p, [n])
        if p in inside and os.path.isfile(p):
            pack.add(E.set_key(n))
        if names is None or not exts:            # con contraseña o sin formatos conocidos: no se opina
            continue
        if not any(_ext(x) in exts for x in names):
            bad.append(n)
    return {"bad": bad[:20], "pack": len(pack), "exts": exts, "n": len(paths)}


def emu_put(cid, what, paths, quiet=False):
    """Pone en la cola tus archivos del PC (BIOS, contenido, claves...) para la carpeta que toca del emulador. Si todavía se
    está instalando, se quedan esperando y salen solos al terminar."""
    c = _emu_cat(cid)
    em, fm = c["emu"], F.emu_formats(cid)
    subs = {"bios": em.get("bios"), "games": em.get("games")}
    subs.update({x["dir"]: x["dir"] for x in em.get("extra_dirs") or []})
    if subs.get(what) is None:
        raise E.PipeError("No sé dónde va eso")
    paths = [p for p in paths if p and os.path.exists(p)]
    if not paths:
        raise E.PipeError("No has elegido nada")
    d = E.Ftp(cfg_snapshot()).call(lambda f: emu_dirs(f, c))
    if not d["base"] or (not d["app"] and not quiet):
        with LOCK:
            j = next((j for j in JOBS if (j.get("rec_ver") or {}).get("id") == cid
                      and j["status"] not in ("hecho", "cancelado")), None)
            if j is not None:
                w = j.setdefault("after_put", [])
                w[:] = [x for x in w if not (x["what"] == what and x["paths"] == paths)]
                w.append({"what": what, "paths": paths})
        if j is not None:
            save_jobs()
            return {"waiting": True, "n": len(paths), "target": ""}
        if not d["base"]:
            raise E.PipeError("%s no está instalado en la consola" % c["name"])
    groups = {}                                   # algunos traen varios sistemas: cada archivo, a su carpeta
    route = (fm.get("route") or {}) if what == "games" else {}
    inside = _emu_inside([p for p in paths if os.path.isfile(p)]) if route else {}     # un .7z va donde lo de dentro
    for p in paths:
        sub = next((route[_ext(x)] for x in inside.get(p) or [p] if _ext(x) in route), subs[what])
        groups.setdefault(sub, []).append(p)
    last = None
    for sub, ps in groups.items():
        target = _emu_join(d["base"], sub)
        E.Ftp(cfg_snapshot()).call(lambda f, t=target: _ftp_makedirs(f, t))
        label = {"bios": "BIOS", "games": em.get("games_label") or "contenido"}.get(what, sub)
        job = new_job(ps, "", target, title="%s: %s (%d)" % (c["name"], label, len(ps)), raw=True)
        job["emu"] = {"id": cid, "what": what}
        if not (fm.get("arc") and what == "games") and any(os.path.isfile(p) and E.is_archive(os.path.basename(p)) for p in ps):
            job["emu_unpack"] = True
        with WAKE:
            JOBS.append(job)
            WAKE.notify_all()
        last = {"id": job["id"], "target": target, "n": len(paths)}
    save_jobs()
    return last


def emu_carry(job, old):
    """«Descargar de nuevo»: el trabajo nuevo sigue sabiendo de qué emulador es (si no, un .7z iría sin abrir) y qué
    versión instala."""
    for k in ("emu", "rec_ver", "learn_tid", "after_put", "exact_name"):
        if old.get(k):
            job[k] = old[k]
    m = job.get("emu")
    if m and not (F.emu_formats(m["id"]).get("arc") and m["what"] == "games") and \
            any(E.is_archive(os.path.basename(x)) for x in job["lines"]):
        job["emu_unpack"] = True


def _emu_tmp_root():
    return os.path.join(pc_temp_root(cfg_snapshot()), "emuladores")


def emu_tmp_tidy():
    """Borra del PC lo que se descomprimió para un emulador cuando ya no lo usa ningún trabajo."""
    import shutil
    root = _emu_tmp_root()
    if not os.path.isdir(root):
        return
    with LOCK:
        used = {j.get("emu_tmp") for j in JOBS if j["status"] != "hecho"}      # un cancelado se puede reintentar
    for n in os.listdir(root):
        if n not in used and re.fullmatch(r"[0-9a-f]{8}", n):          # solo las nuestras: llevan el número del trabajo
            shutil.rmtree(os.path.join(root, n), ignore_errors=True)
    try:
        os.rmdir(root)
    except OSError:
        pass


def emu_unpack(job, cfg, cancel):
    """Los comprimidos se abren en el PC antes de mandarlos (el emulador no los abre) y se manda solo lo que sirve."""
    cid, what = job["emu"]["id"], job["emu"]["what"]
    fm, em = F.emu_formats(cid), _emu_cat(cid)["emu"]
    want = (list(fm.get("games") or []) + list(fm.get("route") or {})) if what == "games" else \
        list(em.get("bios_ext") or []) if what == "bios" else []
    exe = E.find_7z(cfg.get("sevenzip_path"))
    if not exe:
        raise E.PipeError("Para descomprimir en el PC hace falta 7-Zip (gratis, 7-zip.org). Instálalo o pon la ruta de 7z.exe en "
                          "Ajustes.")
    work = os.path.join(_emu_tmp_root(), job["id"])
    with LOCK:
        job["emu_tmp"] = job["id"]
        job.setdefault("orig_lines", list(job["lines"]))     # lo tuyo, no lo descomprimido (que luego se borra)
    keep, sets, used = [], {}, set()
    for p in job["lines"]:
        n = os.path.basename(p)
        if os.path.isfile(p) and E.is_archive(n):
            sets.setdefault((os.path.dirname(p), E.set_key(n)), []).append(n)
        else:
            keep.append(p)
            used.add(n.lower())
    for k, ((d, key), names) in enumerate(sets.items()):
        first = os.path.join(d, E.first_volume(names) or names[0])
        base = os.path.basename(first)
        setj(job, status="comprobando", phase="Descomprimiendo en el PC: %s" % base)
        entries, pw = E.open_7z(exe, first, password_candidates(dict(job, sources=[{"name": base}]), cfg))
        if entries is None:
            raise E.PipeError("El comprimido tiene contraseña y ninguna lo abre. Escríbela en el trabajo o en Ajustes y pulsa "
                              "Reintentar.")
        out = os.path.join(work, str(k), E.safe_name(E.display_name(base)) or "juego")
        os.makedirs(out, exist_ok=True)
        total = sum(e["size"] for e in entries if not e["dir"])
        free = shutil_free(out)
        if free is not None and total + GiB > free:
            raise E.PipeError("No cabe en el PC: descomprimido ocupa %s y hay %s libres en %s." % (human(total), human(free), work))
        with tempfile.TemporaryFile() as errf:
            proc = F.child_started(subprocess.Popen(E._7z_cmd(exe, "x", first, "-o" + out, password=pw), stdin=subprocess.DEVNULL,
                                                    stdout=subprocess.DEVNULL, stderr=errf, creationflags=E._NOWIN))
            while proc.poll() is None:
                if cancel.is_set():
                    proc.kill()
                    proc.wait()
                    raise E.Cancelled()
                setj(job, phase="Descomprimiendo en el PC: %s%s" % (base, " %d%%" % min(99, _dir_size(out) * 100 // total) if total else ""))
                time.sleep(0.5)
            if proc.returncode != 0:
                errf.seek(0)
                raise E.PipeError(E.explain_7z(errf.read().decode("utf-8", "replace"))[1])
        if fm.get("folder") and what == "games":
            inn = os.listdir(out)
            keep.append(os.path.join(out, inn[0]) if len(inn) == 1 and os.path.isdir(os.path.join(out, inn[0])) else out)
            continue
        files = [os.path.join(r, f) for r, _, fs in os.walk(out) for f in fs if not f.startswith(".")]
        good = [p for p in files if _ext(p) not in F.EMU_JUNK]
        if want and any(_ext(p) in want for p in good):
            good = [p for p in good if _ext(p) in want]
        if not good:
            raise E.PipeError("Dentro de %s no hay nada que este emulador abra." % base)
        ns = [os.path.basename(p).lower() for p in good]
        if len(set(ns)) < len(ns) or used & set(ns):       # nombres repetidos (track01.bin…): cada uno en su carpeta
            for p in files:
                if p not in good:
                    os.remove(p)
            keep.append(out)
        else:
            keep += good
            used |= set(ns)
        jlog(job, "Descomprimido en el PC: %s (%d archivo(s))" % (base, len(good)))
    with LOCK:
        job["lines"] = keep
        job.pop("emu_unpack", None)
    save_jobs()


def shutil_free(path):
    import shutil
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


# ---------------------------------------------------------------------------
# La ventana de «Instalar»: comprobar la consola, instalar, poner lo que necesita y abrirlo, todo en el mismo sitio
# ---------------------------------------------------------------------------

def inst_after(job):
    """Al terminar de instalarse, salen solos los archivos que elegiste mientras tanto."""
    with LOCK:
        wait = job.pop("after_put", None) or []
        cid = (job.get("rec_ver") or {}).get("id")
    save_jobs()
    for w in wait:
        try:
            emu_put(cid, w["what"], w["paths"], quiet=True)
        except Exception as e:
            notify("err", "No pude mandar tus archivos a %s" % (job.get("title") or ""), str(e), {"tab": "Apps"})


def _smp_state(cfg):
    """True si ShadowMountPlus está en marcha, False si no, None si no se puede saber."""
    if smp_info(fresh=True).get("on"):
        return True
    try:
        pm = F.PayloadManager(cfg["ps5_ip"])
        if pm.version():
            names = [(x.get("name") or "").lower() for x in pm.processes()]
            if any("shadowmount" in n for n in names):
                return True
            return None if smp_present(cfg) else False
    except Exception:
        pass
    return None if smp_present(cfg) else False


def inst_check(cid):
    """Lo que hace falta para instalar algo: conexión, sitio y ShadowMountPlus. Cada cosa: ok True/False/None (no se sabe)."""
    cfg = cfg_snapshot()
    r = test_connection(cfg)
    ftp, bf = r.get("ftp") == "ok", str(r.get("bf")).startswith("ok")
    out = {"ftp": ftp, "bf": bf, "free": r.get("free_bytes"), "smp": _smp_state(cfg) if ftp else None, "size": None, "fw": _pls_fw()}
    c = next((x for x in F.CATALOG if x["id"] == cid and x["kind"] == "app"), None)
    if c:
        try:
            tag, assets = F.github_release(rec_repo(c))
            a = F.pick_asset(assets, c["asset"]) or {}
            out.update(tag=tag, size=a.get("size"))
        except Exception:
            pass
    if out["size"] and out["free"] is not None:
        # comprimido + descomprimido, más el margen de Ajustes
        out["room"] = out["free"] - margin_bytes() > out["size"] * 3
    return out


def inst_state(cid, jid=""):
    """Cómo va: el trabajo de la instalación, lo que espera a que termine y lo que se está mandando a su carpeta."""
    with LOCK:
        jobs = [j for j in JOBS if j["id"] == jid] or \
            [j for j in reversed(JOBS) if cid and (j.get("rec_ver") or {}).get("id") == cid and j["status"] != "cancelado"][:1]
        keys = ("id", "status", "phase", "sent", "total", "speed", "extract_pct", "error", "warning", "result", "title")
        job = {k: jobs[0].get(k) for k in keys} if jobs else None
        wait = {}
        for x in (jobs[0].get("after_put") or []) if jobs else []:
            wait[x["what"]] = wait.get(x["what"], 0) + len(x["paths"])
        files = {}
        for j in JOBS:
            m = j.get("emu") or {}
            if not cid or m.get("id") != cid or j["status"] == "cancelado":
                continue
            f = files.setdefault(m["what"], {"n": 0, "done": 0, "sent": 0, "total": 0, "error": "", "phase": "", "job": ""})
            f["n"] += 1
            f["done"] += j["status"] == "hecho"
            if j["status"] != "hecho":
                f["sent"] += max(0, j.get("sent") or 0)
                f["total"] += max(0, j.get("total") or 0)
                f["phase"] = f["phase"] or j.get("phase") or ""
                if j["status"] == "error":
                    f["error"], f["job"] = j.get("error") or "error", j["id"]
    return {"job": job, "waiting": wait, "files": files}


def console_webs():
    """Las páginas web que hay abiertas ahora en la consola (cada payload o programa abre la suya en un puerto distinto).
    La idea es de ps5-home (Eduruiz); aquí se miran desde el PC, sin cargar nada."""
    cfg = cfg_snapshot()
    host = E.clean_host(cfg.get("ps5_ip") or "")[0]
    if not host:
        return {"items": []}
    ports = {p: n for p, n in F.CONSOLE_WEBS.items()}
    ports.update({p["port"]: p["name"] for p in F.EXTRA_PAYLOADS if p.get("port")})
    ports.pop(int(cfg.get("elf_port") or 9021), None)      # a los cargadores de ELF no se les manda nada

    def look(it):
        port, name = it
        if not _port_open(host, port, 1.0):
            return None
        url = "http://%s:%d/" % (host, port)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "PS5Directo"})
            with urllib.request.urlopen(req, timeout=4) as r:
                if "html" not in (r.headers.get("Content-Type") or "html").lower():
                    return None
                m = re.search(r"(?is)<title[^>]*>(.*?)</title>", r.read(65536).decode("utf-8", "replace"))
        except Exception:
            return None                                    # contesta, pero no es una página (o pide otra cosa)
        title = html_text(m.group(1))[:60] if m else ""
        return {"port": port, "name": name or title or "Puerto %d" % port, "title": title, "url": url}
    with ThreadPoolExecutor(max_workers=16) as pool:
        got = [x for x in pool.map(look, sorted(ports.items())) if x]
    return {"items": got}


def html_text(t):
    import html
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", t or ""))).strip()


EMU_MINE = {"t": 0.0, "d": [], "ip": ""}


def emu_mine(force=False):
    """«Mis emuladores»: los que tienes en la consola, con cuánto contenido hay en cada uno y si le falta algo."""
    cfg = cfg_snapshot()
    if not force and EMU_MINE["ip"] == cfg.get("ps5_ip") and time.time() - EMU_MINE["t"] < 60:
        return {"items": EMU_MINE["d"]}
    if not cfg.get("ps5_ip") or not _port_open(cfg["ps5_ip"], cfg.get("ftp_port") or 2121, 1.2):
        return {"items": EMU_MINE["d"] if EMU_MINE["ip"] == cfg.get("ps5_ip") else [], "off": True}

    def work(f):
        have, out = rec_installed(f), []
        for c in F.CATALOG:
            if not c.get("emu") or c.get("group") != "emu" or not any(t in have for t in [c["tid"]] + list(c.get("also") or [])):
                continue
            d, em, fm = emu_dirs(f, c), c["emu"], F.emu_formats(c["id"])
            if not d["base"]:
                continue

            def names(sub):
                return [(n, v.get("type") == "dir") for n, v in _ftp_files(f, _emu_join(d["base"], sub)) or [] if n not in (".", "..")]
            exts = set(fm.get("games") or []) - {".bin", ".sbi", ".sub", ".img", ".raw", ".mds"}
            n = sum(1 for x, isdir in names(em.get("games"))
                    if isdir or not fm.get("games") or _ext(x) in exts) if em.get("games") else None
            miss = [w for w in fm.get("need") or [] if not
                    [x for x, isdir in names(em["bios"] if w == "bios" else w)
                     if not isdir and (w != "bios" or not em.get("bios_ext") or _ext(x) in em["bios_ext"])]]
            out.append({"id": c["id"], "name": c["name"], "sys": c.get("sys") or "", "tid": c["tid"], "n": n, "miss": miss,
                        "bios_what": em.get("bios_what") or "", **rec_art(c)})
        return out
    d = E.Ftp(cfg).call(work)
    EMU_MINE.update(t=time.time(), d=d, ip=cfg.get("ps5_ip"))
    return {"items": d}


def emu_guess(paths):
    """¿Lo que sueltas son juegos de una consola clásica? {"emus": [ids], "sys"} si todo vale para el mismo emulador."""
    paths = [p for p in paths if p and os.path.exists(p)]
    if not paths or len(paths) > 200:
        return {"emus": []}
    # .iso, .bin, .img… los usan muchos: solos no dicen nada, se mira la cabecera
    vague = {".iso", ".bin", ".img", ".cue", ".chd", ".cso", ".zso", ".gz", ".mdf", ".mds", ".nrg", ".ccd", ".sub", ".m3u", ".raw", ".ecm", ".sbi"}
    exts, systems = set(), set()
    inside = _emu_inside([p for p in paths if os.path.isfile(p)])
    for p in paths:
        if os.path.isdir(p):
            return {"emus": []}
        if p in inside:
            low = [x.replace("\\", "/").lower() for x in inside[p] or []]
            if not low or any("sce_sys/" in x or x.endswith(("eboot.bin", ".pkg", ".ffpkg", ".exfat", ".elf")) for x in low):
                return {"emus": []}
            got = {_ext(x) for x in low} - set(F.EMU_JUNK)
        else:
            got = {_ext(p)}
            if _ext(p) in (".iso", ".bin", ".img") and os.path.getsize(p) > 1024 * 1024:
                systems.add(F.iso_system(p))
        exts |= got
    systems.discard("")
    if not exts or len(systems) > 1 or exts & {".pkg", ".fpkg", ".elf"}:      # un .pkg suelto es casi siempre de la PS5
        return {"emus": []}
    sysn, out = next(iter(systems), ""), []
    for c in F.CATALOG:
        fm = F.EMU_FMT.get(c["id"])
        if not fm or c.get("group") != "emu" or fm.get("arc") or not fm.get("games"):
            continue
        opens = set(fm["games"]) | set(fm.get("route") or {})
        if exts <= opens and (not sysn or sysn in fm.get("sys") or []):
            out.append(c["id"])
    if exts <= vague and not sysn:                 # no se sabe de qué consola es: solo si es un formato de disco de juegos
        if not exts & {".chd", ".cso", ".zso", ".cue", ".iso"}:
            return {"emus": []}
    return {"emus": out, "sys": sysn}


def payload_send(pid=None, path=None, auto=False, force=False, confirm=False, mode="run", older=False):
    if pid and any(p["id"] == pid for p in F.PAYLOADS):
        return _one_at_a_time(pid, lambda: _payload_send(pid, path, auto, force, confirm, mode, older))
    return _payload_send(pid, path, auto, force, confirm, mode, older)


def _payload_send(pid=None, path=None, auto=False, force=False, confirm=False, mode="run", older=False):
    """Carga un payload en la consola: uno conocido (pid) o un .elf del PC (path). Con Payload Manager abierto se
    instala alli comprobado con SHA-256 y se carga; si no, va al cargador de ELF (9021). Una carga cuyo resultado no
    se sabe no se repite sola (force=True para hacerlo a mano)."""
    if pid and any(x["id"] == pid for x in F.EXTRA_PAYLOADS):
        r = extra_payload(pid, "send", force=force)
        return {"name": r.get("name") or pid, "tag": r.get("tag") or "", "up": r.get("running")}
    cfg = cfg_snapshot()
    if pid and F.PayloadManager(cfg["ps5_ip"]).version():
        # con Payload Manager abierto en la consola, lo carga el (el cargador 9021 suele ser solo local)
        r = console_fix(pid, "start", auto=auto, force=force)
        return {"name": r.get("name") or pid, "tag": "", "up": r.get("up")}
    if path:
        if not os.path.isfile(path):
            raise E.PipeError("No existe ese archivo")
        name = os.path.basename(path)
        with open(path, "rb") as fh:
            data = fh.read(PS.ELF_MAX + 1)
        chk = PS.elf_check(data)
        if not chk["ok"]:
            raise E.PipeError("Ese archivo no es un payload válido: " + "; ".join(chk["errors"]))
        c = PS.classify("", PS.version_of(name), name, _pls_fw())
        if c["fw_ok"] is False:
            raise E.PipeError(c["notes"][0])
        if c["experimental"] and c["critical"] and not confirm:
            raise PS.NeedsConfirm(c)
        meta = {"name": name, "filename": name, "version": PS.version_of(name), "sha256": PS.sha256(data),
                "fw": _pls_fw()}
        pm = F.PayloadManager(cfg["ps5_ip"])
        if pm.version():
            r = PLS.pm_install(pm, name, data, {"name": name, "version": meta["version"], "source": "PC"},
                               allow_experimental=True, fw=_pls_fw())
            # mode: run = instalarlo y cargarlo; keep = solo dejarlo en su lista; auto = cargarlo y que se cargue
            # solo al hacer el jailbreak (carga automática, con las pausas de su autor)
            res = PLS.launch(r["slot"], _pm_launch_fn(pm, r["slot"]), meta, force=force) \
                if r.get("slot") and mode in ("run", "auto") else None
            out = {"name": name, "tag": "", "up": None, "result": res, "installed": r.get("filename"), "mode": mode}
            if mode == "auto" and r.get("slot"):
                try:
                    pls_autoload_add(r["slot"], confirm=confirm)
                    out["autoload"] = True
                except E.PipeError as e:
                    out["autoload_error"] = str(e)
            return out
        if mode in ("keep", "auto"):
            raise E.PipeError("Para dejarlo instalado hace falta Payload Manager abierto en la consola. Sin él solo "
                              "se puede cargar una vez (elige «Cargarlo ahora»)")
        port = int(cfg.get("elf_port") or 9021)
        res = PLS.launch("elf:" + meta["sha256"], lambda: (F.send_elf(cfg["ps5_ip"], port, data), "ok")[1], meta,
                         force=force)
        return {"name": name, "tag": "", "up": None, "result": res}
    if not pid:
        raise E.PipeError("No existe ese archivo")
    path, tag = F.fetch_payload(pid, DATA_DIR, log=print)
    if older:                       # la última versión no arrancó: se prueba con la anterior que haya en este PC
        path, tag = next((x for x in F.cached_payloads(pid, DATA_DIR) if x[1] != tag), (path, tag))
    name = next(p["name"] for p in F.PAYLOADS if p["id"] == pid)
    with open(path, "rb") as fh:
        data = fh.read(64 * 1024 * 1024)
    chk = PS.elf_check(data)
    if not chk["ok"]:
        raise E.PipeError("El .elf de %s no es válido: %s" % (name, "; ".join(chk["errors"])))
    port = int(cfg.get("elf_port") or 9021)
    PLS.launch("elf:" + pid, lambda: (F.send_elf(cfg["ps5_ip"], port, data), "ok")[1],
               {"name": name, "version": tag, "sha256": PS.sha256(data), "fw": _pls_fw()}, force=force, auto=auto)
    up = wait_service(pid, cfg)
    try:
        test_connection(cfg)
    except Exception:
        pass
    return {"name": name, "tag": tag, "up": up}


# ---------------------------------------------------------------------------
# Abrir PS5 Directo desde el movil (misma red)
# ---------------------------------------------------------------------------

LAN = {"srv": None, "port": None, "error": ""}
LAN_HITS = []        # lo ultimo que ha pedido el movil: para saber si llega y si se corta
LAN_DEVICES = {}     # ip -> {name, first, last, n}: moviles que han entrado con el codigo actual
LAN_DENY = {"/api/locate", "/api/archive/list", "/api/archived/reveal", "/api/emu/put", "/api/emu/check", "/api/emu/guess", "/api/shots/send", "/api/cloud/install", "/api/cloud/add", "/api/cloud/manual", "/api/cloud/remove", "/api/trash/delete", "/api/col/reveal", "/api/forge/update", "/api/job/reveal", "/api/bk/restore", "/api/bk/open", "/api/report/open", "/api/col/set", "/api/col/libdir",
            "/api/col/openlibdir", "/api/lan/firewall", "/api/lan/hits", "/api/update/zip", "/api/update/github", "/api/quit", "/api/pick", "/api/open_ext_folder", "/api/diag/open",
            "/api/fm/open_local", "/api/lan", "/api/forge/download", "/api/payload/file", "/api/fixperms",
            "/api/ext/openpage", "/api/ext/setup", "/api/ui/focus", "/api/youtube", "/api/bug/list",
            "/api/rp/play", "/api/rp/path"}
# Lo que el movil SI puede pedir (lista de permitidos): cualquier ruta nueva queda cerrada desde la red hasta que
# se añada aquí a propósito. LAN_DENY gana siempre (familias con prefijo que tienen alguna ruta solo de PC).
LAN_ALLOW = frozenset({
    "/api/add", "/api/alembic", "/api/bug/js", "/api/calibrate", "/api/calibrate/state", "/api/cleanup/delete",
    "/api/cleanup/scan", "/api/clear", "/api/clip/push", "/api/cloud/ls", "/api/cloud/send", "/api/cloud/state",
    "/api/console/fix", "/api/console/status", "/api/console/webs", "/api/crash/last", "/api/credits", "/api/diag", "/api/discover",
    "/api/emu/info", "/api/emu/mine", "/api/inst/check", "/api/inst/state", "/api/emu/read", "/api/emu/write", "/api/ext/capture", "/api/ext/job", "/api/ext/pcmode",
    "/api/ext/send", "/api/ext/status", "/api/extra_payload", "/api/forge/info", "/api/forge/status",
    "/api/gh/notes", "/api/guard", "/api/health", "/api/history", "/api/history/clear", "/api/history/redo",
    "/api/inbox/take", "/api/library/cancel", "/api/library/scan", "/api/library/state", "/api/links/scan",
    "/api/md/tr", "/api/os/check", "/api/os/image", "/api/patches/index", "/api/patches/sync",
    "/api/payload/list", "/api/payload/send", "/api/payload/data", "/api/pls/state", "/api/pcinfo", "/api/pcspace", "/api/pkg/install", "/api/pkg/state",
    "/api/places", "/api/played", "/api/pld/updates", "/api/ps5/power", "/api/ps5/wakeinfo", "/api/rec/install",
    "/api/rec/kinds", "/api/rec/list", "/api/rec/mine/add", "/api/rec/mine/del", "/api/rec/mine/search",
    "/api/rec/mine/show", "/api/rec/source", "/api/recomp", "/api/recomp/install", "/api/rp/state", "/api/schedule",
    "/api/settings", "/api/shots/auto", "/api/speedtest", "/api/speedtest/result", "/api/state", "/api/sys/state",
    "/api/test", "/api/title/launch", "/api/title/uninstall", "/api/title/uninstall/check", "/api/tr", "/api/upd/state", "/api/update/check", "/api/update/prepare",
    "/api/update/progress", "/api/whatsnew", "/api/whatsnew/seen", "/api/wiki",
})
LAN_ALLOW_PREFIX = ("/api/ampr/", "/api/archived/", "/api/bk/", "/api/col/", "/api/fm/", "/api/grab/", "/api/gu/", "/api/job/", "/api/lib/", "/api/media/", "/api/notifs", "/api/report", "/api/residue/", "/api/routines", "/api/space/", "/api/trash/")
LAN_LOCKED = {"sevenzip_path", "forge_path", "chiaki_path", "pc_temp_dir", "pc_library_dir", "update_repo", "lan_access", "lan_port", "lan_token",
              "shots_tg_token", "shots_tg_chat", "shots_dc_hook", "backup_dir", "watch_dir", "ftp_pass", "passwords",
              "ftp_user", "ps5_ip", "ftp_port", "bf_port", "forge_consent", "forge_auto_update", "ext_secret"}
# lo que nunca se manda al movil (contraseñas, tokens y carpetas del PC)
LAN_HIDDEN = {"ftp_pass", "passwords", "lan_token", "ext_secret", "shots_tg_token", "shots_tg_chat", "shots_dc_hook", "backup_dir",
              "watch_dir", "pc_temp_dir", "pc_library_dir", "sevenzip_path", "forge_path", "chiaki_path"}


def token_ok(tok):
    if not tok:
        return False
    if secrets.compare_digest(str(tok), TOKEN):
        return True
    with LOCK:
        lt, on = SETTINGS.get("lan_token") or "", SETTINGS.get("lan_access")
    return bool(on and lt and secrets.compare_digest(str(tok), lt))


def lan_start():
    with LOCK:
        port = int(SETTINGS.get("lan_port") or 8780)
        if not SETTINGS.get("lan_token"):
            SETTINGS["lan_token"] = secrets.token_urlsafe(16)
    save_settings()
    if LAN["srv"]:
        return
    try:
        srv = Server(("0.0.0.0", port), LanHandler)
    except OSError as e:
        LAN["error"] = "No pude abrir el puerto %d (%s). Cambia el puerto o cierra lo que lo use." % (port, e)
        raise E.PipeError(LAN["error"])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    LAN.update(srv=srv, port=port, error="")
    print("Acceso desde el movil: puerto %d" % port)


def lan_stop():
    srv = LAN.get("srv")
    LAN["srv"] = None
    if srv:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass


def lan_info():
    with LOCK:
        tok = SETTINGS.get("lan_token") or ""
        ip_ps5 = SETTINGS.get("ps5_ip") or ""
    out = {"enabled": bool(LAN["srv"]), "url": "", "svg": "", "error": LAN.get("error") or ""}
    if LAN["srv"]:
        ip = F.lan_ip(E.clean_host(ip_ps5)[0] or None)
        if ip:
            out["url"] = "http://%s:%d/#t=%s" % (ip, LAN["port"], tok)
            out["svg"] = F.qr_svg(out["url"])
            out["test_url"] = "http://%s:%d/prueba" % (ip, LAN["port"])
            # para el atajo de iPhone («Compartir» › Enviar a PS5 Directo) y las apps de Wake-on-LAN
            out["add_url"] = "http://%s:%d/api/add" % (ip, LAN["port"])
            out["token"] = tok
            try:
                out["pc_mac"] = F.mac_for_ip(ip)
            except Exception:
                out["pc_mac"] = ""
            out["test_svg"] = F.qr_svg(out["test_url"], scale=3)
        else:
            out["error"] = "No sé la IP de este PC en la red local"
        ts = F.tailscale_ip()                 # fuera de casa: el mismo PS5 Directo por la red privada de Tailscale
        if ts:
            out["ts_url"] = "http://%s:%d/#t=%s" % (ts, LAN["port"], tok)
            out["ts_svg"] = F.qr_svg(out["ts_url"])
    return out


# ---------------------------------------------------------------------------
# Servidor web local
# ---------------------------------------------------------------------------

TOKEN = secrets.token_urlsafe(18)


CONN_STATE = {"ftp": None, "bf": None}


def _conn_change(kind, ok, detail):
    """Avisa solo cuando algo que funcionaba deja de funcionar (y cuando vuelve)."""
    name = "el FTP" if kind == "ftp" else "BFpilot"
    prev = CONN_STATE[kind]
    CONN_STATE[kind] = ok
    if prev is True and not ok:
        notify("warn", "Se perdió la conexión con %s de la PS5" % name, detail)
    elif prev is False and ok:
        notify("info", "Otra vez conectado con %s de la PS5" % name)


def test_connection(cfg):
    out = _test_connection(cfg)
    _conn_change("ftp", out["ftp"] == "ok", out["ftp"])
    _conn_change("bf", str(out["bf"]).startswith("ok"), out["bf"])
    return out


def _test_connection(cfg):
    out = {"ftp": None, "bf": None, "free": None}
    try:
        f = E.Ftp(cfg).connect()
        f.quit()
        out["ftp"] = "ok"
    except Exception as e:
        out["ftp"] = "error: %s" % e
        # la consola contesta pero ahí no hay FTP: ¿lo tiene en otro puerto? (con Payload Manager abierto no se mira:
        # él inicia ftpsrv en el de siempre)
        if isinstance(e, ConnectionRefusedError) and any(_port_open(cfg["ps5_ip"], p, 1) for p in FTP_PORTS) \
                and not F.PayloadManager(cfg["ps5_ip"]).version() and ftp_autoport(cfg):
            out["ftp"] = "ok"
    bf = E.BFpilot(cfg)
    v = bf.alive()
    out["bf"] = ("ok (%s)" % v) if v else "no responde (cargalo desde Payload Manager)"
    if v:
        try:
            st = bf._req("GET", "/api/fs/stat", {"path": "/data"})
            out["free"] = human(int(st.get("availableBytes") or 0))
            out["free_bytes"] = int(st.get("availableBytes") or 0)
            out["total_bytes"] = int(st.get("usableTotalBytes") or st.get("totalBytes") or 0)
        except Exception:
            pass
    return out


# ---------------------------------------------------------------------------
# Limpieza de restos en /data/ps5directo
# ---------------------------------------------------------------------------

def _job_dirs():
    """Carpetas de trabajo que todavia usa algun trabajo de la cola -> titulo."""
    used = {}
    with LOCK:
        jobs = [dict(j) for j in JOBS if j["status"] != "hecho"]
    for j in jobs:
        title = j.get("title") or "trabajo"
        srcs = j.get("sources") or []
        for root in {WORK_ROOT, work_root(j.get("dest"))}:
            if srcs:
                used["%s/incoming/%s" % (root, E.safe_name(E.set_key(srcs[0]["name"])))] = title
            used["%s/incoming/%s" % (root, j["id"])] = title
            used["%s/extract/%s" % (root, j["id"])] = title
            used["%s/descargas/%s" % (root, j["id"])] = title
    return used


def _cleanup_downloads(bf, root, add, items):
    """Lo que bajó la consola («La PS5 lo baja sola») es tuyo, no un resto: sale en la lista, pero sin marcar."""
    try:
        sub = bf.listdir(root + "/descargas")
    except Exception:
        return
    for x in sub:
        half = re.fullmatch(r"[0-9a-f]{8}", x["name"])     # carpeta de un trabajo que no llegó a colocarse
        add("%s/descargas/%s" % (root, x["name"]), ("Descarga de la consola a medias: " if half else "Bajado por la consola: ") + x["name"])
        items[-1]["keep"] = not half


def cleanup_scan():
    bf = E.BFpilot(cfg_snapshot())
    if not bf.alive():
        raise E.PipeError("BFpilot no responde: cargalo para poder buscar restos")
    used = _job_dirs()
    items = []

    def add(path, label):
        size = bf.du(path)
        owner = None
        for u, title in used.items():
            if path == u or path.startswith(u + ".") or path.startswith(u + "/"):
                owner = title
        items.append({"path": path, "label": label, "size": size or 0, "in_use": owner})

    try:
        top = bf.listdir(WORK_ROOT)
    except Exception:
        top = []
    for e in top:
        n = e["name"]
        if n in ("incoming", "extract") and e.get("dir"):
            try:
                sub = bf.listdir("%s/%s" % (WORK_ROOT, n))
            except Exception:
                sub = []
            for x in sub:
                add("%s/%s/%s" % (WORK_ROOT, n, x["name"]),
                    ("Partes enviadas: " if n == "incoming" else "Descompresion a medias: ") + x["name"])
        elif n == "descargas" and e.get("dir"):
            _cleanup_downloads(bf, WORK_ROOT, add, items)
        elif n in ("versiones.json", "anadidos.json", "encender.json", "papelera"):
            continue        # datos compartidos entre equipos, y la papelera (tiene su propio menú): no son restos
        elif n == "backports":
            add("%s/%s" % (WORK_ROOT, n), "Backports apartados por si tu firmware los necesita")
            items[-1]["keep"] = True
        elif n == ".pldtx":
            if PLS.s.journal():
                continue                               # copias temporales de un cambio de payload a medias
            add("%s/%s" % (WORK_ROOT, n), "Copias temporales de payloads")
        else:
            add("%s/%s" % (WORK_ROOT, n), "Otro: " + n)
    for root in EXT_WORK_ROOTS:                        # lo mismo en los discos externos
        _cleanup_downloads(bf, root, add, items)
        for n in ("incoming", "extract"):
            try:
                sub = bf.listdir("%s/%s" % (root, n))
            except Exception:
                continue
            for x in sub:
                add("%s/%s/%s" % (root, n, x["name"]),
                    ("Partes enviadas: " if n == "incoming" else "Descompresion a medias: ") + x["name"])
    items.sort(key=lambda x: -x["size"])
    return items


EXT_WORK_ROOTS = ["/mnt/%s/ps5directo" % d for d in ("ext0", "ext1", "usb0", "usb1", "usb2", "usb3")]
WORK_ITEM_RX = re.compile(r"^(?:%s/|/mnt/(?:ext|usb)\d/ps5directo/(?:incoming|extract|descargas)/)[^/]" % re.escape(WORK_ROOT))


def cleanup_delete(paths):
    with LOCK:
        if any(j["status"] in ("extrayendo", "colocando") for j in JOBS):
            raise E.PipeError("Espera a que termine la descompresion: BFpilot esta ocupado")
    bf = E.BFpilot(cfg_snapshot())
    done = []
    for p in paths:
        p = posixpath.normpath(str(p))
        if not WORK_ITEM_RX.match(p) or ".." in p:
            continue                                  # solo dentro de la carpeta de trabajo
        bf.delete(p)
        done.append(p)
    return done


# ---------------------------------------------------------------------------
# Limpiar restos (menu Espacio): envios a medias y archivos temporales que ocupan sitio
# en la consola y en el PC. Solo se puede borrar lo que salio en la ultima busqueda.
# ---------------------------------------------------------------------------

RESIDUE_RX = re.compile(r"(?i)\.(ps5part|ava-part|part|tmp|convirtiendo\.mp4)$")
RESIDUE_LAST = {}          # id -> elemento de la ultima busqueda


def _local_size(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    n = 0
    for r, _ds, fs in os.walk(path):
        for f in fs:
            try:
                n += os.path.getsize(os.path.join(r, f))
            except OSError:
                pass
    return n


def residue_scan():
    cfg = cfg_snapshot()
    items, warn = [], []
    with LOCK:
        pending = [j.get("title") or "transferencia" for j in JOBS if j["status"] not in ("hecho", "cancelado")]
        fm_busy = FMOP.get("busy")

    def add(where, path, label, size, checked=True, in_use=None, note=""):
        items.append({"id": "%s:%s" % (where, path), "where": where, "path": path, "label": label,
                      "size": int(size or 0), "checked": checked and not in_use, "in_use": in_use, "note": note})

    # --- en el PC
    pc_dirs = [(pc_library_dir(), "Bajado de la Biblioteca"), (os.path.join(downloads_dir(), "PS5 Directo"), "Descargas"),
               (MEDIA_CONV_DIR(), "Capturas")]
    seen = set()
    for d, lab in pc_dirs:
        if not os.path.isdir(d) or d in seen:
            continue
        seen.add(d)
        for r, ds, fs in os.walk(d):
            if r.count(os.sep) - d.count(os.sep) > 3:
                ds[:] = []
            for f in fs:
                fp = os.path.join(r, f)
                if RESIDUE_RX.search(f) and os.path.normcase(fp) not in seen:
                    seen.add(os.path.normcase(fp))
                    add("pc", fp, "Bajada a medias (%s): %s" % (lab, f), _local_size(fp),
                        in_use="algo se está bajando ahora" if fm_busy else None)
    tmp = pc_temp_root(cfg)
    if os.path.isdir(tmp):
        for n in sorted(os.listdir(tmp)):
            fp = os.path.join(tmp, n)
            add("pc", fp, "Temporal de transferencias por el PC: " + n, _local_size(fp),
                in_use=("puede que lo use «%s» de la cola" % pending[0]) if pending else None)
    if os.path.isdir(PCX_DIR):
        for n in os.listdir(PCX_DIR):
            fp = os.path.join(PCX_DIR, n)
            if os.path.isdir(fp):
                add("pc", fp, "Descompresión a medias en el PC: " + n, _local_size(fp),
                    in_use=("puede que lo use «%s» de la cola" % pending[0]) if pending else None)
    if os.path.isdir(MEDIA_DIR):
        sz = _local_size(MEDIA_DIR)
        if sz:
            add("pc", MEDIA_DIR, "Copias guardadas para ver las capturas (se vuelven a bajar al abrirlas)", sz)

    # --- en la consola
    try:
        bf = fm_bf_opt()
        if bf is not None:
            for it in cleanup_scan():
                add("ps5", it["path"], it["label"], it["size"], checked=not it.get("keep"),
                    in_use=("lo usa «%s» de la cola" % it["in_use"]) if it.get("in_use") else None)
        else:
            warn.append("BFpilot no responde: en la consola solo miro los archivos a medias, no la carpeta de trabajo.")
        for root in ("/data/homebrew", "/data/pkg", "/data/etaHEN/games", "/mnt/usb0/homebrew", "/mnt/ext0/homebrew"):
            try:
                ents = fm_list(root)["entries"]
            except Exception:
                continue
            for e in ents:
                path = root + "/" + e["name"]
                if not e["dir"] and RESIDUE_RX.search(e["name"]):
                    add("ps5", path, "Envío a medias: " + e["name"], e.get("size"),
                        in_use=("puede que lo use «%s» de la cola" % pending[0]) if pending else None)
                elif e["dir"] and root.endswith("homebrew") and bf is not None and not bf.exists(path + "/sce_sys/param.json"):
                    add("ps5", path, "Carpeta sin sce_sys (¿envío cortado?): " + e["name"], bf.du(path) or 0,
                        checked=False, note="No es una aplicación completa. Márcala solo si sabes que es un envío que se cortó.")
    except Exception as e:
        warn.append("No pude revisar la consola: %s" % conn_error_text(e))
    items = [x for x in items if x["size"] or x["where"] == "ps5"]
    items.sort(key=lambda x: (x["where"] != "ps5", -x["size"]))
    with LOCK:
        RESIDUE_LAST.clear()
        RESIDUE_LAST.update({x["id"]: x for x in items})
    return {"items": items, "warn": warn}


def residue_delete(ids):
    import shutil
    with LOCK:
        sel = [RESIDUE_LAST[i] for i in ids if i in RESIDUE_LAST]
    freed, errs = 0, []
    con = [x for x in sel if x["where"] == "ps5"]
    bf = fm_bf_opt() if con else None
    for x in sel:
        try:
            if x["where"] == "pc":
                if os.path.isdir(x["path"]):
                    shutil.rmtree(x["path"])
                elif os.path.exists(x["path"]):
                    os.remove(x["path"])
            elif WORK_ITEM_RX.match(x["path"]):
                cleanup_delete([x["path"]])
            elif bf is not None:
                bf.delete(x["path"])
            else:
                ftp_rmtree(cfg_snapshot(), x["path"], threading.Event())
            freed += x["size"]
            with LOCK:
                RESIDUE_LAST.pop(x["id"], None)
        except Exception as e:
            errs.append("%s: %s" % (x["label"], conn_error_text(e)))
    return {"freed": freed, "errors": errs}


# ---------------------------------------------------------------------------
# Convertir capturas para compartir: videos a MP4 (H.264) y, si estan en HDR, a SDR para que no
# se vean lavados. Usa FFmpeg: en Windows se descarga solo la primera vez (33 MB).
# ---------------------------------------------------------------------------

FFMPEG_URL = "https://github.com/GyanD/codexffmpeg/releases/download/8.1/ffmpeg-8.1-essentials_build.7z"
FFMPEG_SHA256 = "9b299a21fc1ca36ac22e4911f8958404c228e4059583c4651743122a8d0a7e56"  # fijada: si cambia, no se usa
FFMPEG_LOCK = threading.Lock()
CONV = {"busy": False, "phase": "", "i": 0, "n": 0, "pct": 0, "current": "", "done": [], "errors": [], "dir": ""}
CONV_CANCEL = threading.Event()


def MEDIA_CONV_DIR():
    return os.path.join(downloads_dir(), "PS5 Directo", "Capturas")


def media_mp4_path(path):
    """Donde queda el MP4 convertido de un clip de la consola."""
    path = fm_clean(str(path or ""))
    if not path.startswith(MEDIA_ROOT + "/"):
        return None
    return os.path.join(MEDIA_CONV_DIR(), os.path.splitext(posixpath.basename(path))[0] + ".mp4")


def ffmpeg_path():
    import shutil
    mine = os.path.join(DATA_DIR, "tools", "ffmpeg", "ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if os.path.isfile(mine):
        return mine
    w = shutil.which("ffmpeg")
    if w:
        return w
    for c in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"):
        if os.name != "nt" and os.path.isfile(c):
            return c
    return None


def ffmpeg_hint():
    if sys.platform == "darwin":
        return "Para convertir hace falta FFmpeg. Instálalo con Homebrew (brew.sh): brew install ffmpeg"
    return "Para convertir hace falta FFmpeg. Instálalo (por ejemplo: sudo apt install ffmpeg) y vuelve a probar."


def ffmpeg_install():
    """Solo Windows: baja FFmpeg (compilacion de gyan.dev publicada en GitHub) y guarda ffmpeg.exe."""
    import subprocess
    mine = os.path.join(DATA_DIR, "tools", "ffmpeg", "ffmpeg.exe")
    with FFMPEG_LOCK:
        if os.path.isfile(mine):
            return mine
        d = os.path.dirname(mine)
        os.makedirs(d, exist_ok=True)
        tmp = os.path.join(d, "ffmpeg.7z.part")
        total = 33541925

        def prog(got):
            with LOCK:
                CONV.update(pct=min(99, int(got * 100 / total)))
            if CONV_CANCEL.is_set():
                raise E.Cancelled()
        with LOCK:
            CONV.update(phase="Instalando el convertidor (FFmpeg, 33 MB, solo la primera vez)", pct=0)
        try:
            F.http_get(FFMPEG_URL, limit=200 * 1024 * 1024, timeout=120, dest=tmp, progress=prog)
            F.check_sha256(tmp, FFMPEG_SHA256, "El paquete de FFmpeg")
            exe = E.find_7z(cfg_snapshot().get("sevenzip_path") or "")
            if not exe:
                raise E.PipeError("falta 7-Zip para abrir el paquete de FFmpeg")
            r = subprocess.run([exe, "e", "-y", "-o" + d, tmp, "ffmpeg.exe", "-r"], capture_output=True,
                               timeout=300, **({"creationflags": 0x08000000} if os.name == "nt" else {}))
            if r.returncode != 0 or not os.path.isfile(mine):
                raise E.PipeError("no pude sacar ffmpeg.exe del paquete")
        except E.Cancelled:
            raise
        except Exception as e:
            raise E.PipeError("No pude instalar FFmpeg (%s). Puedes bajarlo de gyan.dev/ffmpeg y copiar ffmpeg.exe en %s"
                              % (conn_error_text(e), d))
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        return mine


def _ff_probe(ff, src):
    import subprocess
    r = subprocess.run([ff, "-hide_banner", "-nostdin", "-i", src], capture_output=True, timeout=60,
                       **({"creationflags": 0x08000000} if os.name == "nt" else {}))
    txt = r.stderr.decode("utf-8", "replace")
    m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", txt)
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0
    vline = next((ln for ln in txt.splitlines() if "Video:" in ln), "")
    hdr = "pq" if "smpte2084" in vline else bool(re.search(r"arib-std-b67|bt2020", vline))
    h = re.search(r"\b\d{2,5}x(\d{2,5})\b", vline)
    return dur, hdr, int(h.group(1)) if h else 0, "Audio:" in txt


# Lo oscuro del HDR en un monitor normal: el negro del juego (0,15 nits) baja a negro de verdad, se pasa a la curva de un
# monitor de PC (2.2; sin esto lo oscuro se queda gris y el video parece lavado) y se da algo de contraste. El blanco no cambia
SDR_LUT = ("lutrgb=" + ":".join(
    "%s='st(0,pow(max(pow(val/maxval,2.4)-0.00074,0)/0.99926,0.4545));"
    "maxval*if(lt(ld(0),0.45),0.45*pow(ld(0)/0.45,1.25),1-0.55*pow((1-min(ld(0),1))/0.55,1.25))'" % c for c in "rgb"))


# 203 nits = el blanco normal del HDR. Con «hable» y 100 salía apagado: los blancos se quedaban en gris
SDR_TONE = ("zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=mobius:desat=0:peak=5,"
            "zscale=t=bt709:r=pc,format=gbrp10le," + SDR_LUT)
SDR_CUBE_LOCK = threading.Lock()


def _sdr_cube(ff):
    """Esa misma cuenta, hecha una vez para todos los colores y guardada en una tabla: aplicarla a un vídeo va el doble
    de rápido o más. Devuelve la carpeta y el nombre (ffmpeg se lía con los «:» de las rutas de Windows), o None."""
    import array
    import subprocess
    d, name = os.path.join(DATA_DIR, "tools"), "hdr-sdr-1.cube"
    fp = os.path.join(d, name)
    with SDR_CUBE_LOCK:
        if os.path.isfile(fp):
            return d, name
        try:
            os.makedirs(d, exist_ok=True)
            r = subprocess.run([ff, "-hide_banner", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "haldclutsrc=8", "-vf",
                                "format=gbrp16le,setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=gbr:range=pc,"
                                + SDR_TONE + ",format=rgb48le", "-frames:v", "1", "-f", "rawvideo", "-"], capture_output=True,
                               timeout=60, **({"creationflags": 0x08000000} if os.name == "nt" else {}))
            a = array.array("H")
            a.frombytes(r.stdout)
            if sys.byteorder == "big":
                a.byteswap()
            if len(a) != 64 ** 3 * 3 or max(a[:3]) > 2000 or min(a[-3:]) < 60000:
                raise ValueError("tabla rara")
            with open(fp + ".tmp", "w", encoding="ascii") as fh:
                fh.write("LUT_3D_SIZE 64\n")
                fh.write("\n".join("%.5f %.5f %.5f" % (a[i] / 65535, a[i + 1] / 65535, a[i + 2] / 65535) for i in range(0, len(a), 3)))
            os.replace(fp + ".tmp", fp)
            return d, name
        except Exception as e:
            print("HDR: sin tabla de colores (%s)" % e)
            return None


def _sdr_vf(ff, hdr, small):
    """(filtros, carpeta desde la que lanzar ffmpeg) para dejar un clip en colores normales; small = alto al que reducirlo."""
    cube = _sdr_cube(ff) if hdr == "pq" else None
    size = "w=-2:h=%d:" % small if small else ""
    if cube:
        vf = ("zscale=%smin=2020_ncl:rin=tv:m=gbr:r=pc,format=gbrpf32le,lut3d=%s:interp=tetrahedral,"
              "zscale=m=bt709:r=tv" % (size, cube[1]))
    else:
        vf = ("scale=-2:%d," % small if small else "") + (SDR_TONE + ",zscale=m=bt709:r=tv" if hdr else "")
    vf = vf.rstrip(",")
    return (vf + "," if vf else "") + "format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv", \
        cube[0] if cube else None


BT709 = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]


def _ff_run(cmd, dur, cancel, prog, cwd=None):
    import subprocess
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd,
                         **({"creationflags": 0x08000000} if os.name == "nt" else {}))
    err = []
    t = threading.Thread(target=lambda: err.extend(p.stderr.read().decode("utf-8", "replace").splitlines()[-8:]), daemon=True)
    t.start()
    for ln in p.stdout:
        if cancel.is_set():
            p.kill()
            break
        m = re.match(rb"out_time_(?:us|ms)=(\d+)", ln)
        if m and dur:
            prog(max(0, min(99, int(int(m.group(1)) / 1e6 * 100 / dur))))
    rc = p.wait()
    t.join(5)
    if cancel.is_set():
        raise E.Cancelled()
    if rc != 0:
        raise E.PipeError("FFmpeg falló: " + (" ".join(err[-2:]) or "código %d" % rc))


def _conv_pct(n):
    with LOCK:
        CONV["pct"] = n


def _ff_convert(ff, src, dst, dur, hdr, height, audio, best=False):
    vf, cwd = _sdr_vf(ff, hdr, 1080 if height > 1080 and not best else 0)
    cmd = [ff, "-hide_banner", "-nostdin", "-y", "-i", os.path.abspath(src), "-map", "0:v:0", "-map", "0:a:0?", "-vf", vf,
           "-c:v", "libx264", "-preset", "fast" if best else "veryfast", "-crf", "17" if best else "20"] + BT709
    cmd += ["-c:a", "aac", "-b:a", "192k"] if audio else []
    cmd += ["-movflags", "+faststart", "-f", "mp4", "-progress", "pipe:1", "-nostats", os.path.abspath(dst)]
    _ff_run(cmd, dur, CONV_CANCEL, _conv_pct, cwd)


def _ff_keep(ff, src, dst, dur, audio):
    """A MP4 sin tocar la imagen: el vídeo pasa tal cual (misma calidad y con su HDR); solo se cambia el sonido, a AAC."""
    cmd = [ff, "-hide_banner", "-nostdin", "-y", "-i", src, "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy"]
    cmd += ["-c:a", "aac", "-b:a", "256k"] if audio else []
    cmd += ["-movflags", "+faststart", "-f", "mp4", "-progress", "pipe:1", "-nostats", dst]
    _ff_run(cmd, dur, CONV_CANCEL, _conv_pct)


# --- ver un clip HDR en una pantalla que no lo es. Cada navegador y cada gráfica lo adapta a su manera (y muchas lo dejan muy
# oscuro, con las sombras en negro): se adapta aquí, y se puede ir viendo mientras se hace. El clip no se toca.
SDRV = {}               # ruta -> {"state": prep|conv|sdr|long|err, "pct", "part", "cancel", "end"}
SDR_VIEW_MAX_S = 900    # más largo que esto no se adapta solo


def _sdr_fp(path):
    return os.path.splitext(_media_fp(path))[0] + "_sdr1.mp4"


def sdr_view(path, first=False, install=False):
    if not path.startswith(MEDIA_ROOT + "/") or not path.lower().endswith((".webm", ".mkv")):
        raise E.PipeError("Ruta no permitida")
    if os.path.isfile(_sdr_fp(path)):
        return {"state": "ready", "pct": 100}
    if not ffmpeg_path() and not (install and os.name == "nt") and path not in SDRV:
        return {"state": "noff", "pct": 0}
    with LOCK:
        j = SDRV.get(path)
        if j is None or (j["end"] and first and j["state"] != "sdr"):
            for k in [k for k in SDRV if k != path and SDRV[k]["state"] != "sdr"]:
                SDRV[k]["cancel"].set()            # solo se mira un clip a la vez
                if SDRV[k]["end"]:
                    del SDRV[k]
            j = SDRV[path] = {"state": "prep", "pct": 0, "cancel": threading.Event(), "end": False,
                              "part": "%s.%x.part" % (_sdr_fp(path), time.time_ns())}
            threading.Thread(target=_sdr_run, args=(path, j), daemon=True).start()
        return {"state": j["state"], "pct": j["pct"]}


def _sdr_run(path, j):
    out = _sdr_fp(path)
    tmp = j["part"] + ".mp4"
    try:
        ff = ffmpeg_path() or ffmpeg_install()
        src = _media_fp(path)
        if not os.path.isfile(src):
            g = media_fetch(path)
            while not g["ev"].wait(0.05) and g["got"] < 2 * 1024 * 1024:       # con el principio ya se sabe si es HDR
                if j["cancel"].is_set():
                    raise E.Cancelled()
            if not g["ev"].is_set():
                dur, hdr, _, _ = _ff_probe(ff, g["part"])
                if dur and not hdr:
                    j["state"] = "sdr"
                    return
            while not g["ev"].wait(0.2):
                if j["cancel"].is_set():
                    raise E.Cancelled()
            if g["err"]:
                raise g["err"]
        dur, hdr, height, audio = _ff_probe(ff, src)
        if not hdr:
            j["state"] = "sdr"
            return
        if dur > SDR_VIEW_MAX_S:
            j["state"] = "long"
            return
        big = 720 if (os.cpu_count() or 2) <= 4 else 1080        # en un PC justito, a 720p: se hace en la mitad de tiempo
        vf, cwd = _sdr_vf(ff, hdr, big if height > big else 0)
        cmd = [ff, "-hide_banner", "-nostdin", "-y", "-i", src, "-map", "0:v:0", "-map", "0:a:0?", "-vf", vf, "-c:v", "libx264",
               "-preset", "ultrafast", "-crf", "19", "-g", "60"] + BT709
        cmd += ["-c:a", "aac", "-b:a", "192k"] if audio else []
        cmd += ["-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "-progress", "pipe:1", "-nostats", j["part"]]

        t0 = time.monotonic()

        def prog(n):
            j["pct"] = n
            # se empieza a ver cuando ya no va a pararse: lo que falta por hacer tarda menos que lo que dura el clip
            spent = time.monotonic() - t0
            if j["state"] == "prep" and n and spent > 1 and spent * (100 - n) / n < dur * 0.85:
                if os.path.isfile(j["part"]) and os.path.getsize(j["part"]) > 100000:
                    j["state"] = "conv"
        _ff_run(cmd, dur, j["cancel"], prog, cwd)
        # entero y con su índice, para poder adelantarlo
        _ff_run([ff, "-hide_banner", "-nostdin", "-y", "-i", j["part"], "-c", "copy", "-movflags", "+faststart", "-f", "mp4", tmp],
                0, j["cancel"], lambda n: None)
        os.replace(tmp, out)
        j.update(state="ready", pct=100)
    except E.Cancelled:
        j["state"] = "err"
    except Exception as e:
        print("Clip HDR en pantalla normal: %s" % conn_error_text(e))
        j["state"] = "err"
    finally:
        j["end"] = True
        for i in range(40):                       # en Windows no se borra mientras alguien lo lee
            try:
                for x in (tmp, j["part"]):
                    if os.path.isfile(x):
                        os.remove(x)
                break
            except OSError:
                time.sleep(0.5)


def media_convert(paths, best=False, keep=False):
    with LOCK:
        if CONV["busy"]:
            raise E.PipeError("Ya se está convirtiendo")
        CONV.update(busy=True, phase="", i=0, n=len(paths), pct=0, current="", done=[], errors=[],
                    dir=MEDIA_CONV_DIR())
    CONV_CANCEL.clear()

    def run():
        try:
            ff = ffmpeg_path()
            if not ff:
                if os.name != "nt":
                    raise E.PipeError(ffmpeg_hint())
                ff = ffmpeg_install()
            out_dir = MEDIA_CONV_DIR()
            os.makedirs(out_dir, exist_ok=True)
            for k, path in enumerate(paths, 1):
                name = posixpath.basename(path)
                stem = os.path.splitext(name)[0]
                with LOCK:
                    CONV.update(i=k, current=name, pct=0, phase="Bajando de la consola")
                try:
                    src, _ = media_cached(path)
                    dst = os.path.join(out_dir, stem + (" HDR.mp4" if keep else ".mp4"))
                    with LOCK:
                        CONV.update(phase="Convirtiendo a MP4")
                    dur, hdr, height, audio = _ff_probe(ff, src)
                    if keep:
                        with LOCK:
                            CONV.update(phase="Pasando a MP4 sin tocar la imagen")
                    elif hdr:
                        with LOCK:
                            CONV.update(phase="Convirtiendo a MP4 y quitando el HDR (tarda un poco más)")
                    tmp = os.path.join(out_dir, stem + ".convirtiendo.mp4")
                    if keep:
                        _ff_keep(ff, src, tmp, dur, audio)
                    else:
                        _ff_convert(ff, src, tmp, dur, hdr, height, audio, best)
                    os.replace(tmp, dst)
                    with LOCK:
                        CONV["done"].append(os.path.basename(dst))
                except E.Cancelled:
                    try:
                        os.remove(os.path.join(out_dir, stem + ".convirtiendo.mp4"))
                    except OSError:
                        pass
                    raise
                except Exception as e:
                    with LOCK:
                        CONV["errors"].append("%s: %s" % (name, conn_error_text(e)))
            with LOCK:
                CONV.update(pct=100, phase="Hecho")
        except E.Cancelled:
            with LOCK:
                CONV.update(phase="Cancelado")
        except Exception as e:
            with LOCK:
                CONV["errors"].append(conn_error_text(e))
                CONV.update(phase="Error")
        finally:
            with LOCK:
                CONV["busy"] = False
    threading.Thread(target=run, daemon=True).start()


# ---------------------------------------------------------------------------
# Test de velocidad: descarga sola, envio solo y los dos a la vez
# ---------------------------------------------------------------------------

SPEEDTEST = {"running": False, "result": None}


def _dl_test(url, cfg, seconds, stop):
    src = E.UrlSource(url).probe()
    got = [0]
    if not src.ranges or src.size <= 0:
        gen = E._single(src.url, stop, lambda n: None)
    else:
        start = src.size // 3        # mitad del archivo: no siempre el principio cacheado
        gen = E._ranged(src.url, start, src.size, cfg, stop, lambda n: None)
    t0 = time.time()
    try:
        for data in gen:
            got[0] += len(data)
            if time.time() - t0 >= seconds or stop.is_set():
                break
    finally:
        try:
            gen.close()
        except Exception:
            pass
    return got[0] / max(0.5, time.time() - t0)


def _up_test(cfg, seconds, stop):
    path = WORK_ROOT + "/speedtest.tmp"
    f = E.Ftp(cfg).connect()
    try:
        E.Ftp.mkdirs(f, WORK_ROOT)
        conn = f.transfercmd("STOR " + path)
        block = b"\0" * E.MiB
        sent = 0
        t0 = time.time()
        with conn:
            while time.time() - t0 < seconds and not stop.is_set():
                conn.sendall(block)
                sent += len(block)
        el = time.time() - t0
        try:
            f.voidresp()
        except Exception:
            pass
        try:
            f.delete(path)
        except Exception:
            pass
        return sent / max(0.5, el)
    finally:
        try:
            f.quit()
        except Exception:
            pass


CAL = {"running": False, "results": [], "best": None, "error": "", "now": None, "before": None}


def calibrate(url):
    """«Ajustar las conexiones»: prueba ese enlace con 2, 4, 8 y 16 conexiones a la vez y se queda con la mejor (si
    otra da casi lo mismo con menos conexiones, esa: es mas amable con el servidor)."""
    stop = threading.Event()
    with LOCK:
        CAL.update(running=True, results=[], best=None, error="", now=None, before=int(SETTINGS.get("streams") or 8))
    try:
        src = E.UrlSource(url).probe()
        if not src.ranges or src.size <= 0:
            raise E.PipeError("Este servidor no deja partir la descarga en trozos: da igual cuántas conexiones uses.")
        res = []
        for n in (2, 4, 8, 16):
            with LOCK:
                CAL["now"] = n
            cfg = cfg_snapshot()
            cfg["streams"] = n
            try:
                v = _dl_test(src.url, cfg, 7, stop)
            except Exception as e:
                v = 0.0
                print("Ajuste de conexiones (%d): %s" % (n, e))
            res.append({"n": n, "speed": v})
            with LOCK:
                CAL["results"] = list(res)
        top = max(x["speed"] for x in res)
        if top <= 0:
            raise E.PipeError("No he podido medir nada con ese enlace (¿ha caducado?).")
        best = min((x for x in res if x["speed"] >= top * 0.93), key=lambda x: x["n"])["n"]
        with LOCK:
            SETTINGS["streams"] = best
            CAL["best"] = best
        save_settings()
    except Exception as e:
        with LOCK:
            CAL["error"] = str(e)
    finally:
        with LOCK:
            CAL.update(running=False, now=None)


def run_speedtest(url, seconds=10):
    """Mide por separado para saber de quien es la culpa cuando va lento."""
    cfg = cfg_snapshot()
    res = {"url": bool(url), "dl": None, "up": None, "both_dl": None, "both_up": None, "pipe": None,
           "error": None, "verdict": ""}
    stop = threading.Event()
    host = E.clean_host(cfg.get("ps5_ip") or "")[0]
    port = int(cfg.get("ftp_port") or 2121)
    idle, loaded = None, []
    try:
        idle = ND2.idle_rtt(host, port) if host else None
    except Exception:
        pass
    try:
        if url:
            res["dl"] = _dl_test(url, cfg, seconds, stop)
        with ND2.LoadSampler(host, port) as smp:
            res["up"] = _up_test(cfg, seconds, stop)
        loaded = smp.samples
        if url:
            box = {}
            th = threading.Thread(target=lambda: box.update(d=_dl_test(url, cfg, seconds, stop)))
            th.start()
            box["u"] = _up_test(cfg, seconds, stop)
            th.join()
            res["both_dl"], res["both_up"] = box.get("d"), box["u"]
    except Exception as e:
        res["error"] = str(e)
    mb = 1024 * 1024
    dl, up, both = res["dl"], res["up"], res["both_up"]
    v = []
    if up is not None:
        v.append("PC -> PS5 solo: %.1f MB/s." % (up / mb))
        if up < 6 * mb:
            v.append("Es bajo: el cuello es el Wi-Fi/cable entre PC y PS5 o el FTP de la consola.")
    if dl is not None:
        v.append("Descarga sola desde ese enlace: %.1f MB/s." % (dl / mb))
        if dl < 5 * mb:
            v.append("Es bajo: el alojamiento te esta dando poca velocidad ahora mismo "
                     "(limite de cuenta gratis, enlace castigado o servidor lento). No es tu red.")
    if dl and up and both is not None and res["both_dl"] is not None:
        ideal = 1 / (1 / dl + 1 / up)
        pipe = min(both, res["both_dl"])      # lo que llegaria de verdad descargando y enviando
        res["pipe"] = pipe
        v.append("Las dos cosas a la vez: en la practica llegarian unos %.1f MB/s a la PS5." % (pipe / mb))
        if dl >= 5 * mb:
            # solo tiene sentido cuando el enlace no es el cuello de botella
            v.append("Con una sola radio Wi-Fi lo maximo esperable seria unos %.1f MB/s." % (ideal / mb))
        if dl < 5 * mb:
            v.append("Aqui manda el alojamiento: mientras de tan poca velocidad, nada de tu lado "
                     "lo va a mejorar.")
        elif pipe < 0.6 * ideal:
            v.append("Estan compitiendo peor de lo normal: prueba el limite de velocidad en Ajustes "
                     "un poco por debajo de esa cifra, o un cable de red en el PC.")
        else:
            v.append("Es lo normal para una sola radio: compartir el aire tiene ese coste. "
                     "Solo un cable de red en el PC lo mejoraria de verdad.")
    res["verdict"] = " ".join(v)
    try:                          # diagnóstico de la red (por qué tarjeta sale, VPN, cable/Wi-Fi, latencia con carga)
        res["doctor"] = ND2.findings(host, idle, loaded, (up / mb) if up else None) if host else []
    except Exception as e:
        res["doctor"] = [{"id": "err", "level": "skip", "text": "No he podido hacer el diagnóstico: %s" % e}]
    for k in ("dl", "up", "both_dl", "both_up", "pipe"):
        if res[k] is not None:
            res[k] = round(res[k] / mb, 2)
    return res


def _speedtest_thread(url):
    try:
        SPEEDTEST["result"] = run_speedtest(url)
    finally:
        SPEEDTEST["running"] = False


def net_mismatch(cfg):
    """Si el PC y la PS5 parecen estar en redes distintas (p. ej. 192.168.50.x y 192.168.1.x), lo explica."""
    host = E.clean_host(cfg.get("ps5_ip") or "")[0]
    if not re.match(r"^\d+\.\d+\.\d+\.\d+$", host or ""):
        return ""
    pc = F.lan_ip(host)
    if not pc or pc.rsplit(".", 1)[0] == host.rsplit(".", 1)[0]:
        return ""
    return ("Tu PC está en la red %s.x y la PS5 en la %s.x: parecen redes distintas (dos routers, la Wi-Fi de "
            "invitados o una VPN). Conecta los dos al mismo router o a la misma Wi-Fi; si cambia la IP de la PS5, "
            "ponla otra vez en Ajustes." % (pc.rsplit(".", 1)[0], host.rsplit(".", 1)[0]))


SLOW_MIN = 2 * 1024 * 1024        # por debajo de 2 MB/s no se vigila (no hay caida que avisar)


def speed_watch():
    """Avisa si la velocidad hacia la PS5 cae de golpe y no se recupera. Lo tipico: la PS5 lleva un rato sin
    que nadie toque el mando y baja el ritmo; al usar su menu vuelve a ir rapida."""
    hist = {}
    while True:
        time.sleep(5)
        now = time.time()
        try:
            with LOCK:
                live = [(j["id"], float(j.get("speed") or 0), j.get("title") or "") for j in JOBS
                        if j.get("status") == "enviando" and j.get("pc_step") not in ("bajar", "convertir")]
            ids = set()
            for jid, sp, title in live:
                ids.add(jid)
                h = hist.setdefault(jid, {"s": [], "alert": False})
                h["s"].append((now, sp))
                h["s"] = [x for x in h["s"] if now - x[0] <= 300]
                old = sorted(v for t, v in h["s"] if 30 <= now - t <= 300)
                new = [v for t, v in h["s"] if now - t < 25]
                if len(old) < 6 or len(new) < 4:
                    continue
                before = old[int(len(old) * 0.75)]       # lo que solia ir (sin picos)
                after = sum(new) / len(new)
                job = find(jid)
                if job is None:
                    continue
                if not h["alert"] and before >= SLOW_MIN and max(new) < before * 0.3:
                    h["alert"] = True
                    mb = lambda v: "%.1f" % (v / 1048576)
                    with LOCK:
                        job["slow"] = {"from": mb(before), "to": mb(after), "t": now}
                    jlog(job, "La velocidad a la PS5 ha bajado de %s a %s MB/s" % (mb(before), mb(after)))
                    notify("warn", "La velocidad ha bajado mucho: %s" % title,
                           "Ha pasado de %s a %s MB/s. Si la PS5 lleva un rato sin que nadie toque el mando, pulsa "
                           "un botón: cuando está inactiva va más lenta. Si no, puede ser el Wi-Fi o el servidor de "
                           "descarga." % (mb(before), mb(after)), {"tab": "Transfers", "job": jid},
                           key="slow:%s:%d" % (jid, int(now)))
                elif h["alert"] and after > before * 0.6:
                    h["alert"] = False
                    with LOCK:
                        job.pop("slow", None)
                    jlog(job, "La velocidad ha vuelto a subir")
            for jid in list(hist):
                if jid not in ids:
                    hist.pop(jid, None)
                    j = find(jid)
                    if j is not None:
                        with LOCK:
                            j.pop("slow", None)
        except Exception:
            traceback.print_exc()


def health_check():
    """Revision completa: que funciona, que no y que hacer."""
    cfg = cfg_snapshot()
    out = []

    def add(name, ok, detail, fix=""):
        out.append({"name": name, "ok": ok, "detail": detail, "fix": fix})

    f = None
    try:
        f = E.Ftp(cfg).connect()
        add("FTP de la PS5", True, "%s:%s responde" % (cfg["ps5_ip"], cfg["ftp_port"]))
        try:
            E.Ftp.mkdirs(f, WORK_ROOT)
            path = WORK_ROOT + "/prueba_escritura.tmp"
            import io
            f.storbinary("STOR " + path, io.BytesIO(b"x" * 65536))
            ok = E.Ftp.size(f, path) == 65536
            try:
                f.delete(path)
            except Exception:
                pass
            add("Escribir en la PS5", ok, "Se puede escribir en %s" % WORK_ROOT if ok else "La prueba no se guardo bien",
                "" if ok else "Revisa que el servidor FTP permita escribir en /data")
        except Exception as e:
            add("Escribir en la PS5", False, str(e), "El FTP no deja escribir: prueba a recargar el payload FTP")
    except Exception as e:
        add("FTP de la PS5", False, str(e),
            net_mismatch(cfg) or
            "Comprueba la IP en Ajustes y que el payload FTP este cargado (puerto %s)" % cfg["ftp_port"])
    finally:
        try:
            f and f.quit()
        except Exception:
            pass
    exe = E.find_7z(cfg.get("sevenzip_path"))
    where = cfg.get("extract_where") or "ps5"
    add("7-Zip en el PC", bool(exe) or where != "pc", exe or "no instalado",
        "" if exe else ("Hace falta para 'Descomprimir en el PC': instalalo desde 7-zip.org"
                        if where == "pc" else "Solo hace falta si eliges descomprimir en el PC"))
    bf = E.BFpilot(cfg)
    v = bf.alive()
    add("BFpilot", bool(v), ("version %s" % v) if v else "no responde en el puerto %s" % cfg["bf_port"],
        "" if v else "Cargalo desde Payload Manager: sin el no se puede descomprimir")
    if v:
        try:
            sup = bf._req("GET", "/api/fs/archive/support")
            add("Descompresion", True, "Formatos: %s" % ", ".join(sup.get("supported") or []))
        except Exception as e:
            add("Descompresion", False, str(e), "Actualiza BFpilot a la ultima version")
        free = free_space(bf)
        if free is not None:
            margin = margin_bytes()
            ok = free > margin + 10 * GiB
            add("Espacio libre", ok, "%s libres (margen %s)" % (human(free), human(margin)),
                "" if ok else "Queda poco: borra restos (Limpieza) o algo que no uses")
        try:
            st = bf._req("GET", "/api/fs/archive/status")
            if st.get("state") in ("running", "prepared"):
                add("Tarea en BFpilot", True, "Ahora mismo esta descomprimiendo: %s%%" % st.get("percent", "?"))
        except Exception:
            pass
    exe_f = F.find_forge(cfg.get("forge_path"), DATA_DIR)
    if (cfg.get("pc_format") or "folder") != "folder" or exe_f:
        add("PS5 Dump Forge", True, exe_f or "se descargará solo la primera vez que lo uses",
            "" if exe_f else "Hace falta para enviar como imagen .ffpkg/.ffpfsc o LZ4")
    if not cfg.get("console_fw"):
        add("Firmware de la PS5", True, "sin poner",
            "Ponlo en Ajustes (por ejemplo 13.60) y te aviso de lo que no arrancará")
    else:
        add("Firmware de la PS5", True, cfg["console_fw"])
    return out


# ---------------------------------------------------------------------------
# Actualizaciones: desde un .zip o desde GitHub
# ---------------------------------------------------------------------------

UPDATE_EXTS = (".py", ".html", ".txt", ".bat", ".vbs", ".sh", ".ico", ".js", ".json", ".png", ".css", ".md", ".svg", ".pem")


def _ver_tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "0")[:4])


def _changelog(lang):
    """{version: [novedades]} sacado de LEEME.txt (es) o README_EN.txt (en)."""
    fn = "README_EN.txt" if lang == "en" else "LEEME.txt"
    try:
        with open(os.path.join(HERE, fn), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except Exception:
        return {}
    out, cur, item = {}, None, None
    in_en = False
    for ln in lines:
        if lang == "en":
            if ln.startswith("WHAT'S NEW"):
                in_en = True
                continue
            if not in_en:
                continue
            if ln.strip() == "" or set(ln.strip()) == {"-"}:
                cur = None                       # entre versiones (o la raya del título)
                continue
            m = re.match(r"^(\d+\.\d+(?:\.\d+)?)\s+(.*)$", ln)
            if not m and not ln.startswith(" ") and out:
                break                            # se acabó «WHAT'S NEW»
            if m:
                cur = m.group(1)
                out[cur] = []
                rest = m.group(2).strip()
                item = None
                ln = "      " + rest
        else:
            m = re.match(r"^NOVEDADES (\d+\.\d+(?:\.\d+)?)\s*$", ln)
            if m:
                cur = m.group(1)
                out[cur] = []
                item = None
                continue
            if cur and ln.strip() == "":
                cur = None
                continue
        if not cur:
            continue
        t = ln.strip()
        if t.startswith("- "):
            out[cur].append(t[2:])
        elif t and out[cur]:
            out[cur][-1] += " " + t
        elif t:
            out[cur].append(t)
    return out


def whats_new(lang, everything=False):
    """Novedades que ensenar tras actualizar (vacio si no toca). Con everything, las de las ultimas versiones."""
    if everything:
        log = _changelog(lang)
        entries = [{"version": v, "items": items} for v, items in log.items() if items and _ver_tuple(v) <= _ver_tuple(VERSION)]
        entries.sort(key=lambda e: _ver_tuple(e["version"]), reverse=True)
        return {"show": bool(entries), "version": VERSION, "entries": entries[:8], "all": True}
    with LOCK:
        seen = SETTINGS.get("seen_version") or ""
        tour_done = SETTINGS.get("tour_done")
    cur = _ver_tuple(VERSION)
    if seen and _ver_tuple(seen) >= cur:
        return {"show": False}
    if not seen:
        if not tour_done:                     # instalacion nueva: ya ve la guia de bienvenida
            with LOCK:
                SETTINGS["seen_version"] = VERSION
            save_settings()
            return {"show": False}
        # venia de una version sin este aviso: la anterior es la copia en .backup
        prev = None
        try:
            for d in os.listdir(os.path.join(HERE, ".backup")):
                if re.match(r"^\d+(\.\d+)+$", d) and _ver_tuple(d) < cur:
                    if prev is None or _ver_tuple(d) > _ver_tuple(prev):
                        prev = d
        except Exception:
            pass
        seen = prev
    log = _changelog(lang)
    pad = lambda t: (t + (0, 0, 0))[:3]
    entries = []
    for v, items in log.items():
        vt = pad(_ver_tuple(v))
        if vt <= pad(cur) and (seen is None and vt[:2] == pad(cur)[:2] or seen is not None and vt > pad(_ver_tuple(seen))):
            if items:
                entries.append({"version": v, "items": items})
    entries.sort(key=lambda e: _ver_tuple(e["version"]), reverse=True)
    return {"show": bool(entries), "version": VERSION, "entries": entries[:20]}


def install_zip(data):
    """Instala una version nueva desde los bytes de un .zip. Devuelve la version instalada."""
    import io
    import zipfile
    if busy_any():
        raise E.PipeError("Hay trabajos en marcha: espera a que terminen o pausalos antes de actualizar")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise E.PipeError("Ese archivo no es un .zip valido")
    names = z.namelist()
    roots = [n[:-len("app.py")] for n in names if n.endswith("app.py") and (n[:-len("app.py")] + "engine.py") in names]
    if not roots:
        raise E.PipeError("Ese .zip no es de PS5 Directo (no trae app.py y engine.py)")
    root = min(roots, key=len)
    m = re.search(r'VERSION = "([^"]+)"', z.read(root + "app.py").decode("utf-8", "replace"))
    if not m:
        raise E.PipeError("No encuentro la version dentro del .zip")
    new_ver = m.group(1)
    files = []
    for n in names:
        if not n.startswith(root) or n.endswith("/"):
            continue
        rel = n[len(root):]
        parts = rel.replace("\\", "/").split("/")
        if not rel or rel.startswith("/") or ".." in parts or ":" in rel:
            continue
        if not rel.lower().endswith(UPDATE_EXTS):
            continue
        files.append((n, rel))
    # copia de seguridad de lo que se va a reemplazar
    backup = os.path.join(HERE, ".backup", VERSION)
    for _, rel in files:
        cur = os.path.join(HERE, *rel.split("/"))
        if os.path.isfile(cur):
            dst = os.path.join(backup, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(cur, "rb") as fi, open(dst, "wb") as fo:
                fo.write(fi.read())
    # primero se escribe todo al lado y luego se cambia de una vez: si falta sitio o algo no deja escribir, se queda la
    # versión de antes entera (nunca mitad de una y mitad de otra)
    dsts = [os.path.join(HERE, *rel.split("/")) for _, rel in files]
    changed = []
    try:
        for (n, _), dst in zip(files, dsts):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst + ".nuevo", "wb") as fo:
                fo.write(z.read(n))
        for (_, rel), dst in zip(files, dsts):
            had = os.path.isfile(dst)
            os.replace(dst + ".nuevo", dst)
            changed.append((dst, os.path.join(backup, *rel.split("/")) if had else None))
            if dst.endswith(".sh") and os.name != "nt":
                os.chmod(dst, 0o755)
    except Exception as e:
        import shutil
        for dst, old in changed:
            try:
                if old:
                    shutil.copyfile(old, dst)
                else:
                    os.remove(dst)
            except OSError:
                pass
        for dst in dsts:
            try:
                os.remove(dst + ".nuevo")
            except OSError:
                pass
        raise E.PipeError("No he podido instalar la versión nueva (%s): sigue la %s, sin cambios." % (e, VERSION))
    return new_ver


def restart_soon():
    """Arranca la version nueva y cierra esta (la nueva espera a que esta se cierre)."""
    import subprocess
    args = [sys.executable, os.path.join(HERE, "app.py"), "--after-update"]
    kw = {"cwd": HERE}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    def go():
        time.sleep(0.8)
        try:
            subprocess.Popen(args, **kw)
        finally:
            os._exit(0)
    threading.Thread(target=go, daemon=True).start()


def update_repo():
    with LOCK:
        return (SETTINGS.get("update_repo") or DEFAULT_REPO or "").strip()


def github_latest(repo):
    """(version, url_del_zip, notas) de la ultima release de GitHub."""
    repo = (repo or "").strip().strip("/")
    if not re.match(r"^[\w.-]+/[\w.-]+$", repo):
        raise E.PipeError("Pon el repositorio como usuario/nombre en Ajustes")
    req = urllib.request.Request(F.GH_API + "/repos/%s/releases/latest" % repo,
                                 headers={"User-Agent": "PS5Directo/" + VERSION,
                                          "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code not in (403, 429):
            raise
        return _github_latest_web(repo)          # la API limita las consultas: se mira la web de releases
    url = None
    zips = [a for a in j.get("assets") or [] if a.get("name", "").lower().endswith(".zip")]
    # el mas ligero primero: "without-Python" (o el normal de antes); el que trae Python, el ultimo
    zips.sort(key=lambda a: (0 if "without-python" in a.get("name", "").lower() else
                             2 if ("portable" in a.get("name", "").lower() or "-windows.zip" in a.get("name", "").lower())
                             else 1))
    # el que publica la acción de GitHub, por su nombre exacto: otro .zip que se cuele en la release no cuenta
    own = "ps5directo-%s-windows.zip" % (j.get("tag_name") or "").lstrip("vV").lower()
    zips.sort(key=lambda a: a.get("name", "").lower() != own)
    if zips:
        url = zips[0].get("browser_download_url")
    url = url or j.get("zipball_url")
    return (j.get("tag_name") or "").lstrip("vV"), url, (j.get("body") or "")[:12000]


UPD_DL = {"got": 0, "size": 0}


def _download_update(url, limit=60 * 1024 * 1024):
    """Baja el zip de la versión nueva sin límite de tiempo total: si la conexión se corta, sigue donde iba
    (hasta 5 veces). UPD_DL lleva lo bajado, para la barra."""
    buf = bytearray()
    UPD_DL.update(got=0, size=0)
    for attempt in range(6):
        hd = {"User-Agent": "PS5Directo/" + VERSION}
        if buf:
            hd["Range"] = "bytes=%d-" % len(buf)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=hd), timeout=60) as r:
                if buf and r.status != 206:
                    buf = bytearray()          # el servidor no sabe seguir: de cero
                tot = r.headers.get("Content-Length")
                if tot and tot.isdigit():
                    UPD_DL["size"] = len(buf) + int(tot)
                while True:
                    ch = r.read(256 * 1024)
                    if not ch:
                        break
                    buf += ch
                    UPD_DL["got"] = len(buf)
                    if len(buf) > limit:
                        raise E.PipeError("El zip de la actualización es demasiado grande")
            if not UPD_DL["size"] or len(buf) >= UPD_DL["size"]:
                return bytes(buf)
        except E.PipeError:
            raise
        except Exception as e:
            if attempt == 5:
                raise E.PipeError("La descarga de la actualización se cortó (%s). Prueba otra vez: sigue donde iba"
                                  % E.net_reason(e))
            time.sleep(2 + attempt * 2)
    return bytes(buf)


def verify_update(data, url, repo):
    """La actualización solo se instala si el zip coincide con el SHA256SUMS de su release y, en el repositorio
    oficial, si ese SHA256SUMS está firmado con la clave de PS5 Directo (F.UPDATE_PUBKEY). Si algo no cuadra, error y
    no se instala nada. Un repositorio propio (Ajustes) sin firma vale si trae SHA256SUMS."""
    signed = (repo or DEFAULT_REPO).strip().strip("/").lower() == DEFAULT_REPO
    key = bytes.fromhex(os.environ["PS5D_UPDATE_PUBKEY"]) if os.environ.get("PS5D_UPDATE_PUBKEY") else F.UPDATE_PUBKEY
    if "/releases/download/" not in (url or ""):
        if signed:
            raise E.PipeError("Esa versión no se puede comprobar (no viene de una release): no la instalo por seguridad")
        return False
    base, name = url.rsplit("/", 1)
    name = urllib.parse.unquote(name)
    try:
        raw = F.http_get(base + "/SHA256SUMS", limit=1024 * 1024, timeout=30)
    except urllib.error.HTTPError as e:
        if e.code == 404 and not signed:
            return False
        raise E.PipeError("Esa versión no trae SHA256SUMS para comprobarla: no la instalo por seguridad"
                          if e.code == 404 else "No pude bajar la suma de comprobación (HTTP %d)" % e.code)
    if signed:
        try:
            sig = F.http_get(base + "/SHA256SUMS.sig", limit=4096, timeout=30)
        except Exception:
            sig = b""
        if not F.ed25519_verify(key, raw, sig):
            raise E.PipeError("La firma de la actualización no es válida: no la instalo por seguridad. "
                              "Bájala a mano de github.com/%s/releases" % DEFAULT_REPO)
    want = F.sums_parse(raw.decode("utf-8", "replace")).get(name)
    if not want:
        raise E.PipeError("%s no aparece en el SHA256SUMS de la versión: no la instalo por seguridad" % name)
    F.check_sha256(data, want, "El zip de la actualización")
    return True


UPD_PREP = {"ver": "", "data": None, "busy": False, "error": ""}


def update_prepare():
    """Baja en segundo plano la versión nueva (solo la baja: se instala cuando pulses «Reiniciar ahora»)."""
    if UPD_PREP["busy"]:
        return

    def run():
        try:
            ver, url, _ = github_latest(update_repo())
            if not url or _ver_tuple(ver) <= _ver_tuple(VERSION) or (UPD_PREP["ver"] == ver and UPD_PREP["data"]):
                return
            data = _download_update(url)
            verify_update(data, url, update_repo())
            import io
            import zipfile
            zipfile.ZipFile(io.BytesIO(data)).testzip()
            UPD_PREP.update(ver=ver, data=data, error="")
        except Exception as e:
            UPD_PREP["error"] = str(e)
        finally:
            UPD_PREP["busy"] = False
    UPD_PREP["busy"] = True
    UPD_PREP["error"] = ""
    threading.Thread(target=run, daemon=True).start()


def _github_latest_web(repo):
    """Lo mismo que github_latest sin la API de GitHub (que limita a 60 consultas por hora): la página «latest»
    redirige a la etiqueta de la última versión, y el zip se llama como lo publica la acción de GitHub."""
    req = urllib.request.Request("https://github.com/%s/releases/latest" % repo,
                                 headers={"User-Agent": "PS5Directo/" + VERSION})
    with urllib.request.urlopen(req, timeout=20) as r:
        final = r.geturl()
    m = re.search(r"/releases/tag/([^/?#]+)", final)
    if not m:
        raise E.PipeError("GitHub ha limitado las consultas desde tu conexión: prueba en un rato o instala el .zip a mano")
    tag = urllib.parse.unquote(m.group(1))
    ver = tag.lstrip("vV")
    url = "https://github.com/%s/releases/download/%s/PS5Directo-%s-Windows.zip" % (repo, urllib.parse.quote(tag), ver)
    return ver, url, ""


# ---------------------------------------------------------------------------
# Enlaces capturados por la extension del navegador
# ---------------------------------------------------------------------------

INBOX = []          # [{"url":..., "name":..., "t":...}]


class Handler(BaseHTTPRequestHandler):
    server_version = "PS5Directo"
    lan = False          # True en el servidor que se abre a la red local (movil)

    def log_message(self, *a):
        pass

    def parse_request(self):
        self._t0 = time.time()
        return super().parse_request()

    def _send_file(self, fp, ctype, name=""):
        """Un archivo del PC, entero o el trozo que pida el navegador."""
        with open(fp, "rb") as fh:
            def read(off, n):
                fh.seek(off)
                return fh.read(n)
            self._send_ranged(os.path.getsize(fp), ctype, read, name)

    def _send_ranged(self, size, ctype, read, name=""):
        """Con «Range»: es lo que hace falta para adelantar un vídeo, y para que el iPhone lo reproduzca."""
        start, end, part = 0, size - 1, False
        m = re.match(r"bytes=(\d*)-(\d*)$", (self.headers.get("Range") or "").strip())
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = min(end, int(m.group(2))) if m.group(2) else end
            else:
                start = max(0, size - int(m.group(2)))
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            part = True
        self.send_response(206 if part else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if part:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Cache-Control", "private, max-age=86400")
        if name:
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''%s" % urllib.parse.quote(name))
        self.end_headers()
        try:
            while start <= end:
                data = read(start, min(1024 * 1024, end - start + 1))
                if not data:
                    break
                self.wfile.write(data)
                start += len(data)
        except ConnectionError:
            pass                                  # el navegador ya no lo quiere (ha cerrado o adelantado el vídeo)
        except Exception as e:
            print("Vídeo de la consola: %s" % conn_error_text(e))
        if start <= end:
            self.close_connection = True

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(_clean_errors(body), ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        raw = len(body)
        gz = (len(body) > 4096 and ctype.split(";")[0] in ("text/html", "application/json", "image/svg+xml")
              and "gzip" in (self.headers.get("Accept-Encoding") or ""))
        if gz:
            body = gzip_cached(body)
        err = ""
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if gz:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")       # el código nunca viaja a otra web
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
        except OSError as e:
            err = str(e) or e.__class__.__name__
            raise
        finally:
            if self.lan:
                lan_hit(self, code, raw, len(body), err)

    def _auth(self):
        if not token_ok(self.headers.get("X-Token")):
            self._send(403, {"ok": False, "error": "token"})
            return False
        return True

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        # el zip de una actualizacion va en base64 dentro del JSON: puede pasar de los 5 MB
        limit = (200 if self.path.split("?")[0] in ("/api/update/zip", "/api/payload/data") and not self.lan
                 else 5) * 1024 * 1024
        if n > limit:
            left = n                       # leerlo entero igualmente: si no, el navegador da "Failed to fetch"
            while left > 0:
                chunk = self.rfile.read(min(left, 1 << 20))
                if not chunk:
                    break
                left -= len(chunk)
            return {"_too_big": True}
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            return {}

    @_http_timing
    def do_GET(self):
        if self.path == "/logo.svg":
            with open(os.path.join(HERE, "web", "logo.svg"), "rb") as f:
                return self._send(200, f.read(), "image/svg+xml")
        if self.path.startswith("/icon-") and self.path.split("?")[0].endswith(".png"):
            n = re.sub(r"\D", "", self.path.split("?")[0])
            fp = os.path.join(HERE, "web", "icon-%s.png" % n)
            if n and os.path.isfile(fp):
                with open(fp, "rb") as f:
                    return self._send(200, f.read(), "image/png")
        if self.path.split("?")[0] == "/manifest.webmanifest":
            # con el codigo (?t=...), el icono de la pantalla de inicio se abre ya conectado: en iPhone,
            # la app de la pantalla de inicio no comparte lo guardado con Safari y si no pediria el QR otra vez
            mt = (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("t") or [""])[0]
            start = "/#t=" + urllib.parse.quote(mt, safe="") if mt and token_ok(mt) else "/"
            man = {"name": "PS5 Directo", "short_name": "PS5 Directo", "display": "standalone",
                   "background_color": "#0f1115", "theme_color": "#0f1115", "start_url": start, "scope": "/",
                   "icons": [{"src": "/icon-%d.png?v=%s" % (n, VERSION), "sizes": "%dx%d" % (n, n),
                              "type": "image/png"} for n in (192, 256, 512)]}
            return self._send(200, json.dumps(man).encode(), "application/manifest+json")
        if self.path.split("?")[0] == "/favicon.ico":
            with open(os.path.join(HERE, "web", "ps5directo.ico"), "rb") as f:
                return self._send(200, f.read(), "image/x-icon")
        if self.path in ("/", "/index.html") or self.path.startswith("/?"):
            with open(os.path.join(HERE, "web", "index.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if self.path.split("?")[0] == "/prueba":
            # pagina minima, sin token ni JavaScript: para saber si el movil llega al PC
            return self._send(200, PRUEBA_HTML, "text/html; charset=utf-8")
        if self.path.split("?")[0] == "/api/ext/ping":
            v = (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("v") or [""])[0][:20]
            if v and self._from_extension():
                EXT_SEEN.update(version=v, t=time.time())
            c = (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("c") or [""])[0]
            out = {"ok": True, "app": "PS5 Directo", "version": VERSION,
                   "ext_version": _ext_version(os.path.join(HERE, "extension"))}
            if re.match(r"^[0-9a-f]{16,128}$", c) and not self.lan:
                out["proof"] = ext_proof("ps5d-ping:" + c)       # la extensión comprueba que somos nosotros
            return self._send(200, out)
        if self.path.startswith("/api/media/file?"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if not token_ok((q.get("t") or [""])[0]):
                return self._send(403, {"ok": False})
            try:
                path = fm_clean((q.get("p") or [""])[0])
                ctype = MEDIA_TYPES.get(posixpath.splitext(path)[1].lower(), "")
                name = posixpath.basename(path) if (q.get("dl") or [""])[0] else ""
                if ctype.startswith("video") and path.startswith(MEDIA_ROOT + "/") and not name:
                    size, read = media_stream(path)
                    if read:
                        return self._send_ranged(size, ctype, read)
                fp, ctype = media_cached(path, preview=bool((q.get("v") or [""])[0]))
            except Exception as e:
                return self._send(404, {"ok": False, "error": conn_error_text(e)})
            if name and ctype == "image/jpeg" and not name.lower().endswith((".jpg", ".jpeg")):
                name = os.path.splitext(name)[0] + ".jpg"
            return self._send_file(fp, ctype, name)
        if self.path.startswith("/api/media/sdr?"):
            # un clip HDR adaptado a una pantalla normal: si aún se está haciendo, se va mandando según sale
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if not token_ok((q.get("t") or [""])[0]):
                return self._send(403, {"ok": False})
            path = fm_clean((q.get("p") or [""])[0])
            if path.startswith(MEDIA_ROOT + "/") and os.path.isfile(_sdr_fp(path)):
                return self._send_file(_sdr_fp(path), "video/mp4")
            j = SDRV.get(path)
            try:
                fh = open(j["part"], "rb")
            except (OSError, TypeError):
                return self._send(404, {"ok": False})
            self.close_connection = True
            with fh:
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    while True:
                        end = j["pct"] >= 100 or j["end"]
                        data = fh.read(256 * 1024)
                        if data:
                            self.wfile.write(data)
                        elif end:
                            return
                        else:
                            time.sleep(0.05)
                except OSError:
                    return
        if self.path.startswith("/api/media/mp4?"):
            # el MP4 ya convertido de un clip (para verlo o guardarlo en el movil)
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if not token_ok((q.get("t") or [""])[0]):
                return self._send(403, {"ok": False})
            try:
                fp = media_mp4_path((q.get("p") or [""])[0])
            except E.PipeError:
                fp = None
            if not fp or not os.path.isfile(fp):
                return self._send(404, {"ok": False})
            return self._send_file(fp, "video/mp4", os.path.basename(fp) if (q.get("dl") or [""])[0] else "")
        if self.path.startswith("/api/report/file?"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if not token_ok((q.get("t") or [""])[0]):
                return self._send(403, {"ok": False})
            name = os.path.basename((q.get("n") or [""])[0])
            fp = os.path.join(report_dir(), name)
            if not name.endswith(".zip") or not os.path.isfile(fp):
                return self._send(404, {"ok": False})
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(os.path.getsize(fp)))
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % name)
            self.end_headers()
            with open(fp, "rb") as fh:
                self.wfile.write(fh.read())
            return
        if self.path.startswith("/api/colicon?"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if not token_ok((q.get("t") or [""])[0]):
                return self._send(403, {"ok": False})
            data = col_icon((q.get("p") or [""])[0])
            if not data:
                return self._send(404, {"ok": False})
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path.startswith("/api/art?"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if not token_ok((q.get("t") or [""])[0]):
                return self._send(403, {"ok": False})
            got = art_get((q.get("u") or [""])[0], wait=1.5)
            if got == ART_PENDING:
                self.send_response(503)            # aún bajando: el navegador lo vuelve a pedir en unos segundos
                self.send_header("Retry-After", "2")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if not got:
                return self._send(404, {"ok": False})
            data, ctype = got
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "private, max-age=604800")
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path.startswith("/api/cover?"):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if not token_ok((q.get("t") or [""])[0]):
                return self._send(403, {"ok": False})
            try:
                data = cover_png_wait((q.get("p") or [None])[0], (q.get("tid") or [None])[0],
                                      (q.get("k") or [""])[0] == "pic0")
            except Exception:
                data = None
            if data == ART_PENDING:
                self.send_response(503)
                self.send_header("Retry-After", "2")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if not data:
                return self._send(404, {"ok": False})
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "private, max-age=86400")
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path == "/api/state":
            if not self._auth():
                return
            if self.headers.get("X-UI") and not self.lan:
                UI_SEEN["t"] = time.time()
                UI_SEEN["bye"] = 0.0
            with LOCK:
                jobs = []
                for j in JOBS:
                    d = {k: v for k, v in j.items() if k not in ("lines", "info", "password")}
                    d["has_password"] = bool(j.get("password"))
                    d["pcx"] = (j.get("info") or {}).get("mode") == "pcx"
                    jobs.append(d)
                st = {"ok": True, "version": VERSION, "home": HERE,
                      "unread": sum(1 for n in NOTIFS if not n.get("read")), "settings": dict(SETTINGS), "jobs": jobs,
                      "inbox": len(INBOX), "repo": SETTINGS.get("update_repo") or DEFAULT_REPO,
                      "sched": {"start": SCHED["start"], "after": SCHED["after"], "countdown": SCHED["countdown"]},
                      "lan": bool(LAN["srv"]), "remote": self.lan, "phone": PHONE, "os": os.name,
                      "platform": sys.platform,
                      "bugs": bug_state() if not self.lan else None,
                      "now": dict(NOWPLAY) if NOWPLAY.get("tid") and time.time() - NOWPLAY.get("t", 0) < 180 else None}
            st["settings"].pop("ftp_pass", None)
            for k in ("shots_tg_token", "shots_dc_hook"):      # no se ensenan: solo si estan puestos
                st["settings"][k] = "••••" if st["settings"].get(k) else ""
            if self.lan:
                for k in list(st["settings"]):
                    if k in LAN_HIDDEN or any(x in k.lower() for x in SECRET_KEYS):
                        st["settings"].pop(k, None)
                st["home"] = ""
            return self._send(200, st)
        self._send(404, {"ok": False})

    def _from_extension(self):
        o = self.headers.get("Origin") or ""
        return o.startswith("chrome-extension://") or o.startswith("moz-extension://") \
            or o.startswith("extension://")

    def _ext_api(self):
        """Lo que usa la extension del navegador: estado de la cola, mandar enlaces y pausar/cancelar.
        Solo desde una extension en este PC (nunca desde la red)."""
        b = self._body()
        if b.get("ext_version"):
            have, want = str(b["ext_version"])[:20], _ext_version(os.path.join(HERE, "extension"))
            EXT_SEEN.update(version=have, t=time.time())
            if want and _vt(have) < _vt(want):
                notify("warn", "La extensión del navegador está desactualizada (%s, hay %s)" % (have, want),
                       "Quítala en la página de extensiones del navegador y vuelve a cargarla desde Ajustes → «Abrir "
                       "la carpeta de la extensión» (Cargar descomprimida). Desde entonces se actualiza sola.",
                       {"tab": "Transfers"}, key="extold:" + want)
        if self.path == "/api/ext/status":
            with LOCK:
                js = [{"id": j["id"], "title": _job_name(j), "status": j["status"], "pct": job_pct(j),
                       "speed": float(j.get("speed") or 0), "phase": j.get("phase") or "", "where": j.get("where") or "",
                       "left": max(0, int(j.get("total") or 0) - int(j.get("sent") or 0)) if (j.get("total") or 0) > 0 else None}
                      for j in JOBS[-12:]]
                inbox = len(INBOX)
            return self._send(200, {"ok": True, "version": VERSION, "jobs": js, "ftp": CONN_STATE["ftp"],
                                    "bf": CONN_STATE["bf"], "inbox": inbox, "pc_mode": bool(SETTINGS.get("pc_mode"))})
        if self.path == "/api/ext/send":
            links = [x for x in add_lines("\n".join(str(v) for v in (b.get("links") or [])[:500]))
                     if re.match(r"^((https?|ftp)://|magnet:\?)", x, re.I)]
            if not links:
                return self._send(400, {"ok": False, "error": "No hay enlaces"})
            cookies = b.get("cookies") if isinstance(b.get("cookies"), dict) else {}
            for u in links:
                if re.match(r"^https?://", u, re.I):
                    host = urllib.parse.urlparse(u).netloc.lower()
                    E.set_browser_headers(u, str(cookies.get(host) or ""), str(b.get("ua") or ""),
                                          str(b.get("referrer") or ""))
            pw_found = password_in_text(str(b.get("text") or ""))[:120]
            if b.get("mode") == "queue":
                with LOCK:
                    pcm = bool(SETTINGS.get("pc_mode"))
                    steps = SETTINGS.get("pc_mode_steps") or "extract"
                    pfmt = SETTINGS.get("pc_mode_fmt") or ""
                # en Modo PC va a tu PC salvo que en la extension hayas elegido otra cosa a proposito
                where = "keep" if b.get("where") == "keep" or (pcm and not b.get("where_set")) else ""
                job = new_job(links, pw_found, SETTINGS.get("dest") or "/data/homebrew", where=where,
                              keep_steps=(steps if pcm else "extract") if where else "",
                              fmt=(pfmt or None) if where and pcm and steps == "convert" else None)
                with WAKE:
                    JOBS.append(job)
                    WAKE.notify_all()
                save_jobs()
                return self._send(200, {"ok": True, "queued": len(links), "id": job["id"], "password": bool(pw_found)})
            with LOCK:
                for u in links:
                    if not any(x["url"] == u for x in INBOX):
                        it = {"url": u, "name": urllib.parse.unquote(u.split("?")[0].rsplit("/", 1)[-1])[:300],
                              "t": time.time()}
                        if pw_found:
                            it["password"] = pw_found
                        INBOX.append(it)
                del INBOX[:-200]
            return self._send(200, {"ok": True, "boxed": len(links), "password": bool(pw_found)})
        if self.path == "/api/ext/job":
            action, jid = str(b.get("action") or ""), str(b.get("id") or "")
            with WAKE:
                job = find(jid)
                if not job:
                    return self._send(404, {"ok": False, "error": "no existe"})
                if action == "pause":
                    if job["status"] == "pendiente":
                        job["status"] = "pausado"
                        job["phase"] = "En pausa (pulsa Reanudar para seguir)"
                    elif job["status"] in ("comprobando", "enviando", "convirtiendo"):
                        job["_pause"] = True
                        if SETTINGS.get("diag_mode"):
                            E.REC.mark(jid, "Pausar")
                        CANCELS.setdefault(jid, threading.Event()).set()
                elif action == "cancel":
                    CANCELS.setdefault(jid, threading.Event()).set()
                    if job["status"] in ("pendiente", "en cola para descomprimir"):
                        job["status"] = "cancelado"
                        job["phase"] = "Cancelado"
                elif action == "resume" and job["status"] == "pausado" and not job.get("ask"):
                    CANCELS.setdefault(jid, threading.Event()).clear()
                    job["status"] = "pendiente"
                    job["phase"] = "En cola"
                    if SETTINGS.get("diag_mode"):
                        E.REC.mark(jid, "Reanudar")
                    WAKE.notify_all()
                elif action == "now" and job["status"] in ("pendiente", "pausado"):
                    send_now(job)
                elif action == "reveal":
                    res = list(job.get("result") or [])
                    if job.get("where") == "keep" and res and os.path.exists(res[0]):
                        F.reveal_path(res[0])
            save_jobs()
            return self._send(200, {"ok": True})
        if self.path == "/api/ext/pcmode":
            with LOCK:
                SETTINGS["pc_mode"] = bool(b.get("on"))
            save_settings()
            return self._send(200, {"ok": True, "pc_mode": bool(b.get("on"))})
        return self._send(404, {"ok": False})

    @_http_timing
    def do_POST(self):
        if self.path in ("/api/ext/status", "/api/ext/send", "/api/ext/job", "/api/ext/pcmode", "/api/ext/capture"):
            if self.lan or not self._from_extension():
                return self._send(403, {"ok": False, "error": "solo desde la extension"})
            if not ext_auth_ok(self):
                return self._send(403, {"ok": False, "error": "pair"})
        if self.path in ("/api/ext/status", "/api/ext/send", "/api/ext/job", "/api/ext/pcmode"):
            return self._ext_api()
        if self.path.split("?")[0] == "/api/bye":
            # la ventana se esta cerrando (sendBeacon no deja poner cabeceras: token en la URL)
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if (q.get("t") or [""])[0] == TOKEN and not self.lan:
                UI_SEEN["bye"] = time.time()
            return self._send(200, {"ok": True})
        if self.path == "/api/ext/capture":
            if self.lan or not self._from_extension():
                return self._send(403, {"ok": False, "error": "solo desde la extension"})
            b = self._body()
            url = str(b.get("url") or "").strip()
            if not re.match(r"^https?://", url, re.I) or len(url) > 4000:
                return self._send(400, {"ok": False, "error": "enlace no valido"})
            # cookies y navegador que usa ese alojamiento: el servidor nos dara la misma
            # velocidad y el mismo permiso que al navegador (sesion, cuenta premium)
            cookies = b.get("cookies") if isinstance(b.get("cookies"), dict) else {}
            for u in (url, str(b.get("original") or "")):
                if re.match(r"^https?://", u, re.I):
                    host = urllib.parse.urlparse(u).netloc.lower()
                    E.set_browser_headers(u, str(cookies.get(host) or ""), str(b.get("ua") or ""),
                                          str(b.get("referrer") or ""))
            with LOCK:
                if not any(x["url"] == url for x in INBOX):
                    INBOX.append({"url": url, "name": str(b.get("name") or "")[:300], "t": time.time()})
                    del INBOX[:-200]
            return self._send(200, {"ok": True})
        if not self._auth():
            return
        b = self._body()
        p = self.path.split("?", 1)[0]
        if self.lan:
            b["_lan"] = True
            if p in LAN_DENY or not (p in LAN_ALLOW or p.startswith(LAN_ALLOW_PREFIX)):
                return self._send(403, {"ok": False, "error": "Eso solo se puede hacer desde el PC"})
            if p == "/api/settings":
                b = {k: v for k, v in b.items() if k not in LAN_LOCKED and k not in LAN_HIDDEN}
            if p == "/api/fm/download":
                b.pop("dest", None)              # desde el móvil no se elige carpeta del PC
            if p == "/api/add":
                ls = add_lines(b.get("lines", ""))
                if any(not re.match(r"^((https?|ftp)://|magnet:\?)", x, re.I) for x in ls):
                    return self._send(400, {"ok": False, "error": "Desde el móvil solo se pueden añadir enlaces "
                                                                  "(http, https o ftp), no archivos del PC"})
        extra = extra_api(self, p, b)
        if extra is not None:
            return self._send(200, extra)
        if p == "/api/ext/setup":
            sync_extension()
            return self._send(200, {"ok": True, "browsers": [{"id": x["id"], "name": x["name"]} for x in ext_browsers()],
                                    "folder": EXT_DIR, "want": _ext_version(os.path.join(HERE, "extension")),
                                    "seen": EXT_SEEN.get("version"), "seen_ago": (time.time() - EXT_SEEN["t"]) if EXT_SEEN.get("t") else None})
        if p == "/api/ui/focus":
            return self._send(200, {"ok": ui_focus_here()})
        if p == "/api/ext/openpage":
            try:
                return self._send(200, {"ok": True, "name": ext_open_page(str(b.get("id") or ""))})
            except Exception as e:
                return self._send(200, {"ok": False, "error": str(e)})
        if p == "/api/diag/open":
            os.makedirs(E.DIAG_DIR, exist_ok=True)
            try:
                F.open_path(E.DIAG_DIR)
                return self._send(200, {"ok": True, "path": E.DIAG_DIR})
            except Exception as e:
                return self._send(200, {"ok": False, "path": E.DIAG_DIR, "error": str(e)})
        if p == "/api/open_ext_folder":
            sync_extension()
            folder = EXT_DIR if os.path.isdir(EXT_DIR) else os.path.join(HERE, "extension")
            try:
                F.open_path(folder)
                return self._send(200, {"ok": True, "path": folder})
            except Exception as e:
                return self._send(200, {"ok": False, "path": folder, "error": str(e)})
        if p == "/api/inbox/take":
            with LOCK:
                items = list(INBOX)
                INBOX[:] = []
            return self._send(200, {"ok": True, "items": items})
        if p == "/api/update/zip":
            import base64
            if b.get("_too_big"):
                return self._send(400, {"ok": False, "error": "El zip es demasiado grande (más de 150 MB)"})
            try:
                ver = install_zip(base64.b64decode(b.get("data") or ""))
            except Exception as e:
                return self._send(400, {"ok": False, "error": str(e)})
            restart_soon()
            return self._send(200, {"ok": True, "version": ver})
        if p == "/api/update/check":
            try:
                ver, url, notes = github_latest(update_repo())
            except E.PipeError as e:
                return self._send(200, {"ok": False, "error": str(e)})
            except Exception as e:
                return self._send(200, {"ok": False, "error": "No he podido consultar GitHub (%s)" % E.net_reason(e)})
            if _ver_tuple(ver) > _ver_tuple(VERSION):
                notify("info", "Hay una versión nueva: %s" % ver,
                       "Baja la app nueva desde el aviso de arriba e instálala encima." if PHONE else "Pulsa Actualizar arriba para instalarla.",
                       {"action": "update"}, key="update:" + ver)
            newer = _ver_tuple(ver) > _ver_tuple(VERSION)
            try:      # todas las versiones que te faltan, no solo la última
                nl = gh_notes(update_repo(), VERSION if newer else "")["items"]
            except Exception:
                nl = []
            return self._send(200, {"ok": True, "current": VERSION, "latest": ver, "notes": notes, "notes_list": nl,
                                    "newer": newer})
        if p == "/api/update/github":
            try:
                ver, url, _ = github_latest(update_repo())
                if not url:
                    raise E.PipeError("Esa release no tiene un .zip")
                data = UPD_PREP["data"] if UPD_PREP.get("ver") == ver and UPD_PREP.get("data") else None
                if not data:
                    data = _download_update(url)
                    verify_update(data, url, update_repo())
                ver = install_zip(data)
            except Exception as e:
                return self._send(400, {"ok": False, "error": str(e)})
            restart_soon()
            return self._send(200, {"ok": True, "version": ver})
        if p == "/api/update/prepare":
            update_prepare()
            return self._send(200, {"ok": True, "busy": UPD_PREP["busy"], "ready": UPD_PREP["ver"] if UPD_PREP["data"] else "",
                                    "error": UPD_PREP["error"], **UPD_DL})
        if p == "/api/update/progress":
            return self._send(200, {"ok": True, **UPD_DL})
        if p == "/api/whatsnew":
            return self._send(200, dict(ok=True, **whats_new("en" if b.get("lang") == "en" else "es", bool(b.get("all")))))
        if p == "/api/whatsnew/seen":
            with LOCK:
                SETTINGS["seen_version"] = VERSION
            save_settings()
            return self._send(200, {"ok": True})
        if p == "/api/settings":
            with LOCK:
                for k, v in b.items():
                    if k in ("shots_tg_token", "shots_dc_hook") and v == "••••":
                        continue
                    if k in DEFAULTS:
                        if isinstance(DEFAULTS[k], bool):
                            v = bool(v)
                        elif isinstance(DEFAULTS[k], int):
                            try:
                                v = int(v)
                            except (TypeError, ValueError):
                                continue
                        elif isinstance(DEFAULTS[k], list):
                            v = [x.strip() for x in (v or []) if str(x).strip()]
                        if k == "ps5_ip":
                            # "ftp://192.168.1.50:2121", con espacios o comas: dejar solo la IP
                            v, port = E.clean_host(v)
                            if port and port != int(b.get("bf_port") or SETTINGS.get("bf_port", 5905)):
                                SETTINGS["ftp_port"] = port
                                if "ftp_port" in b:
                                    b["ftp_port"] = port
                        if k == "dest":
                            try:
                                v = safe_dest(v)
                            except E.PipeError:
                                continue                    # un destino fuera de /data o de los discos no se guarda
                        SETTINGS[k] = v
            save_settings()
            if "low_prio" in b:
                F.priority_all(bool(SETTINGS.get("low_prio")))
            return self._send(200, {"ok": True})
        if p == "/api/locate":
            files = b.get("files") or []
            return self._send(200, {"ok": True, "found": locate_files(files)})
        if p == "/api/health":
            return self._send(200, {"ok": True, "checks": health_check()})
        if p == "/api/places":
            bf = E.BFpilot(cfg_snapshot())
            try:
                bases = game_bases(bf) if bf.alive() else ["/data/homebrew"]
            except Exception:
                bases = ["/data/homebrew"]
            return self._send(200, {"ok": True, "dests": [b for b in bases if b.endswith("homebrew")]})
        if p.startswith("/api/fm/") or p.startswith("/api/pcfs/") or p.startswith("/api/lib/") or p.startswith("/api/space/") or p.startswith("/api/notifs") or p.startswith("/api/gu/") or p.startswith("/api/bk/") or p.startswith("/api/col/") or p.startswith("/api/media/") or p.startswith("/api/residue/") or p.startswith("/api/grab/") or p.startswith("/api/ampr/") or p.startswith("/api/routines") or p in ("/api/discover", "/api/played", "/api/job/reveal", "/api/ps5/power", "/api/ps5/wakeinfo", "/api/links/scan", "/api/clip/push") or p.startswith("/api/trash/") or p.startswith("/api/archived/") or p.startswith("/api/report") or p in ("/api/pick", "/api/history", "/api/history/clear", "/api/history/redo"):
            try:
                return self._send(200, {"ok": True, **(fm_api(p, b) or {})})
            except E.PipeError as e:
                return self._send(200, {"ok": False, "error": str(e)})
            except Exception as e:
                if not isinstance(e, E.ConsoleDown):
                    traceback.print_exc()
                return self._send(200, {"ok": False, "error": conn_error_text(e)})
        if p == "/api/fixperms":
            try:
                return self._send(200, {"ok": True, "results": fix_all_perms()})
            except Exception as e:
                return self._send(500, {"ok": False, "error": conn_error_text(e)})
        if p == "/api/cleanup/scan":
            try:
                return self._send(200, {"ok": True, "items": cleanup_scan()})
            except Exception as e:
                return self._send(500, {"ok": False, "error": conn_error_text(e)})
        if p == "/api/cleanup/delete":
            try:
                return self._send(200, {"ok": True, "deleted": cleanup_delete(b.get("paths") or [])})
            except Exception as e:
                return self._send(500, {"ok": False, "error": conn_error_text(e)})
        if p == "/api/speedtest":
            if SPEEDTEST["running"]:
                return self._send(409, {"ok": False, "error": "Ya hay un test en marcha"})
            with LOCK:
                active = [j for j in JOBS if j["status"] in ("comprobando", "enviando")]
            if active:
                return self._send(409, {"ok": False, "error": "Pausa el envio antes del test (si no, se mezclan las medidas)"})
            url = (b.get("url") or "").strip()
            if url:
                url = E.resolve_url(url)
            SPEEDTEST.update(running=True, result=None)
            threading.Thread(target=_speedtest_thread, args=(url,), daemon=True).start()
            return self._send(200, {"ok": True})
        if p == "/api/speedtest/result":
            return self._send(200, {"ok": True, "running": SPEEDTEST["running"], "result": SPEEDTEST["result"]})
        if p == "/api/test":
            cfg = cfg_snapshot()
            r = dict(test_connection(cfg))
            if r.get("ftp") != "ok":
                warn = net_mismatch(cfg)
                if warn:
                    r["net_warn"] = warn
                    notify("warn", "El PC y la PS5 están en redes distintas", warn, key="net:" + warn[:60])
            if r.get("ftp") == "ok" or str(r.get("bf")).startswith("ok"):
                threading.Thread(target=fw_detect, daemon=True).start()
            return self._send(200, {"ok": True, **r})
        if p == "/api/add":
            lines = add_lines(b.get("lines", ""))
            if not lines:
                return self._send(400, {"ok": False, "error": "Pega al menos un enlace"})
            direct_pkg = b.get("direct_pkg") is True
            if direct_pkg:
                if len(lines) != 1 or not re.match(r"^https?://", lines[0], re.I) or is_torrent(lines[0]):
                    return self._send(400, {"ok": False, "error": "Pega un solo enlace HTTP o HTTPS directo a un PKG."})
                if not str(b.get("dest") or "").strip():
                    return self._send(400, {"ok": False, "error": "Indica la carpeta exacta de destino en la PS5."})
            try:
                dest = safe_dest(b.get("dest") or SETTINGS["dest"])
            except E.PipeError as e:
                return self._send(400, {"ok": False, "error": str(e)})
            pcdir = "" if self.lan else str(b.get("pcdir") or "").strip().strip('"')
            if pcdir and not os.path.isabs(pcdir):
                return self._send(400, {"ok": False, "error": "La carpeta del PC tiene que ser una ruta completa"})
            if (b.get("where") == "keep" and str(b.get("keep_steps") or "") != "convert" and not b.get("fmt")
                    and not self.lan and all(os.path.exists(x.strip('"')) and not is_torrent(x.strip('"'))
                                             and not x.strip('"').lower().endswith((".txt", ".dlc", ".nzb"))
                                             for x in lines)):
                # (un .torrent, o una lista de enlaces, está en el PC pero lo que trae hay que bajarlo)
                # «Solo a mi PC» con archivos que ya están en el PC: no hay nada que hacer (issue #12)
                return self._send(400, {"ok": False, "ask": "local_keep",
                                        "error": "Eso ya está en tu PC: «Solo a mi PC» no tiene nada que hacer con ello."})
            if direct_pkg:
                job = new_job(lines, "", dest, where="ps5", direct_pkg=True)
            else:
                job = new_job(lines, (b.get("password") or "").strip(), dest, where=b.get("where"),
                              raw=bool(b.get("raw")), fmt=b.get("fmt"), comp=b.get("comp"), pcdir=pcdir,
                              keep_steps=str(b.get("keep_steps") or ""))
            if b.get("title"):
                job["title"] = str(b["title"])[:200]
            if "fmt" in b:
                job["fmt_set"] = True
            if PHONE:
                # en el movil no hay 7-Zip ni Dump Forge: descomprime BFpilot y convierte Alembic, en la consola
                if job.get("where") == "keep":
                    return self._send(400, {"ok": False, "error": "En el móvil no se puede guardar en el propio móvil: elige «A la PS5»."})
                if job.get("where") == "pc":
                    job["where"] = "ps5"
                if job["fmt"] and job["fmt"] != "plain" and job["fmt"] not in ALEMBIC_TO:
                    return self._send(400, {"ok": False, "error": "Sin PC solo se convierte en la PS5 (Alembic): elige LZ4, zstd, .exfat, .ffpkg o .ffpfsc."})
                if job["fmt"] in ALEMBIC_TO:
                    b["conv_at"] = "ps5"
            if b.get("conv_at") == "ps5" and job["fmt"] in ALEMBIC_TO and job["where"] in ("ps5", "pc", ""):
                # se manda tal cual (descarga y envío a la vez) y luego lo convierte Alembic en la propia consola
                job["alembic"], job["fmt"] = job["fmt"], ""
            only = [str(x) for x in (b.get("only") or []) if str(x).strip()][:20000]
            if only and job.get("where") == "keep":
                job["only"] = only          # sacar del comprimido solo esto
            with WAKE:
                JOBS.append(job)
                WAKE.notify_all()
            save_jobs()
            return self._send(200, {"ok": True, "id": job["id"]})
        if p.startswith("/api/job/"):
            parts = p.split("/")
            if len(parts) != 5:
                return self._send(404, {"ok": False})
            job_id, action = parts[3], parts[4]
            with WAKE:
                job = find(job_id)
                if not job:
                    return self._send(404, {"ok": False, "error": "no existe"})
                if action == "pause":
                    if job["status"] == "pendiente":
                        job["status"] = "pausado"
                        job["phase"] = "En pausa (pulsa Reanudar para seguir)"
                    elif job["status"] in ("comprobando", "enviando", "convirtiendo"):
                        job["_pause"] = True
                        if SETTINGS.get("diag_mode"):
                            E.REC.mark(job_id, "Pausar")
                        CANCELS.setdefault(job_id, threading.Event()).set()
                elif action == "cancel":
                    if job.get("held"):
                        F.suspend_pids(F.CHILD_PROCS.get(job_id) or set(), False)
                        job["held"] = False
                    CANCELS.setdefault(job_id, threading.Event()).set()
                    if job["status"] in ("pendiente", "en cola para descomprimir"):
                        job["status"] = "cancelado"
                        job["phase"] = "Cancelado"
                elif action == "decide":
                    choice = b.get("choice")
                    at_place = (job.get("ask") or {}).get("at") == "place"
                    job.pop("ask", None)
                    if choice == "cancel":
                        job["status"] = "cancelado"
                        job["phase"] = "Cancelado"
                    elif choice in ("send", "replace") and job["status"] in ("pausado", "error"):
                        job["dup_choice"] = choice
                        job["error"] = ""
                        CANCELS.setdefault(job_id, threading.Event()).clear()
                        if at_place and job.get("info"):
                            job["status"] = "en cola para descomprimir"
                            job["phase"] = "Colocando"
                            EXTRACT_Q.append(job_id)
                        else:
                            job["status"] = "pendiente"
                            job["phase"] = "En cola"
                        WAKE.notify_all()
                elif action in ("hold", "unhold"):
                    pids = F.CHILD_PROCS.get(job_id) or set()
                    n = F.suspend_pids(pids, action == "hold")
                    if action == "hold" and n:
                        job["held"] = True
                        job["_phase_before_hold"] = job.get("phase") or ""
                        job["phase"] = "En pausa: no gasta procesador ni disco hasta que pulses Seguir"
                    elif action == "unhold":
                        job["held"] = False
                        job["phase"] = job.pop("_phase_before_hold", "") or job.get("phase")
                    elif action == "hold":
                        return self._send(200, {"ok": False, "error": "Ahora mismo no hay nada que pausar en este trabajo"})
                elif action == "retry":
                    if job["status"] in ("error", "cancelado", "pausado"):
                        if job["status"] == "pausado" and SETTINGS.get("diag_mode"):
                            E.REC.mark(job_id, "Reanudar")
                        if b.get("password"):
                            job["password"] = b["password"].strip()
                        CANCELS.setdefault(job_id, threading.Event()).clear()
                        job["error"] = ""
                        job.pop("need_bytes", None)
                        job.pop("ask", None)
                        if job.get("info") and job.get("phase") != "Cancelado" and \
                                job.get("sent", 0) >= max(0, job.get("total", 0)) and job.get("total", -1) > 0:
                            job["status"] = "en cola para descomprimir"
                            job["phase"] = "Reintentando la descompresion"
                            EXTRACT_Q.append(job_id)
                        else:
                            job["status"] = "pendiente"
                            job["phase"] = "En cola"
                        WAKE.notify_all()
                elif action == "remove":
                    if job["status"] in ("hecho", "error", "cancelado", "pausado"):
                        JOBS.remove(job)
                        torrent_forget(job)
                        dm_forget(job)
                        if job.get("emu_tmp"):
                            threading.Thread(target=emu_tmp_tidy, daemon=True).start()
                elif action == "restart":
                    # "Descargar de nuevo": como si se volviera a pegar el enlace (trabajo nuevo, desde cero)
                    if job["status"] in ("hecho", "error", "cancelado"):
                        torrent_forget(job)
                        dm_forget(job)
                        nj = new_job(list(job.get("orig_lines") or job.get("lines") or []), job.get("password") or "", job["dest"],
                                     where=job.get("where"), raw=job.get("raw"), fmt=job.get("fmt"),
                                     comp=job.get("comp"), pcdir=job.get("pcdir") or "",
                                     keep_steps=job.get("keep_steps") or "")
                        nj["direct_pkg"] = job.get("direct_pkg", False)
                        nj["fmt_set"] = job.get("fmt_set", False)
                        if job.get("alembic"):
                            nj["alembic"] = job["alembic"]
                        nj["title"] = job.get("title") or ""
                        emu_carry(nj, job)
                        JOBS[JOBS.index(job)] = nj
                        WAKE.notify_all()
                elif action in ("up", "down"):
                    # entre los que esperan (los terminados o en marcha no cuentan)
                    waiting = [x for x in JOBS if x["status"] in ("pendiente", "pausado")]
                    if job in waiting:
                        i = waiting.index(job)
                        k = i - 1 if action == "up" else i + 1
                        if 0 <= k < len(waiting):
                            a, c = JOBS.index(job), JOBS.index(waiting[k])
                            JOBS[a], JOBS[c] = JOBS[c], JOBS[a]
                elif action == "now":
                    if job["status"] in ("pendiente", "pausado"):
                        send_now(job)
            save_jobs()
            return self._send(200, {"ok": True})
        if p == "/api/clear":
            with LOCK:
                JOBS[:] = [j for j in JOBS if j["status"] not in ("hecho", "cancelado")]
            save_jobs()
            threading.Thread(target=emu_tmp_tidy, daemon=True).start()
            return self._send(200, {"ok": True})
        if p == "/api/quit":
            self._send(200, {"ok": True})
            threading.Thread(target=lambda: (time.sleep(0.5), cloud_stop_all(), os._exit(0)), daemon=True).start()
            return
        self._send(404, {"ok": False})



# ---------------------------------------------------------------------------
# Fallos del programa detectados solos: para proponer el informe ya rellenado (Mac y Linux, en pruebas, y Windows)
# Solo cuentan los fallos de programacion (no los de red, enlaces o consola apagada, que no son culpa del programa).
# ---------------------------------------------------------------------------

AUTOBUG = {"items": [], "n": 0}
AUTOBUG_LOCK = threading.Lock()
_BUG_TYPES = (TypeError, KeyError, AttributeError, IndexError, NameError, ZeroDivisionError, AssertionError,
              RecursionError, UnicodeError, NotImplementedError, ValueError)


def _scrub(t):
    t = str(t or "")
    home = os.path.expanduser("~")
    if home and len(home) > 3:
        t = t.replace(home, "~")
    t = re.sub(r"([#?&]t=|X-Token[\"': ]+)[\w-]{8,}", r"\1(oculto)", t)
    t = re.sub(r"(bot)\d+:[\w-]{20,}", r"\1(oculto)", t)
    t = re.sub(r"https://discord(?:app)?\.com/api/webhooks/\S+", "(webhook oculto)", t)
    return t


def _is_program_bug(exc, tb_text):
    if exc is None or isinstance(exc, (E.PipeError, E.Cancelled, KeyboardInterrupt, SystemExit)):
        return False
    if isinstance(exc, json.JSONDecodeError):
        return False
    if isinstance(exc, _BUG_TYPES):
        return True
    # Mac y Linux: un programa del sistema que no esta (osascript, xdg-open...) tambien es un fallo nuestro
    if os.name != "nt" and isinstance(exc, (FileNotFoundError, PermissionError)) and "subprocess" in tb_text:
        return True
    return False


def bug_record(where, exc=None, tb_text="", js=False):
    try:
        if not js and not _is_program_bug(exc, tb_text):
            return
        msg = _scrub(("%s: %s" % (type(exc).__name__, exc)) if exc is not None else where)[:400]
        key = re.sub(r"\d+", "#", msg)[:200] + "|" + where
        with AUTOBUG_LOCK:
            for it in AUTOBUG["items"]:
                if it["key"] == key:
                    it["count"] += 1
                    it["t"] = time.time()
                    return
            AUTOBUG["n"] += 1
            AUTOBUG["items"].insert(0, {"id": AUTOBUG["n"], "key": key, "t": time.time(), "where": where[:120],
                                        "msg": msg, "tb": _scrub(tb_text)[-6000:], "count": 1, "js": js,
                                        "seen": False})
            del AUTOBUG["items"][20:]
    except Exception:
        pass


_orig_print_exc = traceback.print_exc


def _print_exc_hook(*a, **k):
    et, ev, tb = sys.exc_info()
    try:
        txt = "".join(traceback.format_exception(et, ev, tb))
        where = traceback.extract_tb(tb)[-1].name if tb else "?"
        bug_record(where, ev, txt)
    except Exception:
        pass
    return _orig_print_exc(*a, **k)


traceback.print_exc = _print_exc_hook


def _thread_hook(args):
    try:
        txt = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        bug_record("hilo %s" % (args.thread.name if args.thread else "?"), args.exc_value, txt)
    except Exception:
        pass
    _orig_thread_hook(args)


_orig_thread_hook = threading.excepthook
threading.excepthook = _thread_hook


def bug_state():
    with AUTOBUG_LOCK:
        new = [x for x in AUTOBUG["items"] if not x["seen"]]
        return {"new": len(new), "last": ({"id": new[0]["id"], "msg": new[0]["msg"], "where": new[0]["where"]}
                                          if new else None)}


def bug_os_label():
    return "macOS" if sys.platform == "darwin" else "Linux" if sys.platform.startswith("linux") else "Windows"



# ---------------------------------------------------------------------------
# Actualizaciones de los payloads: lo que tienes en Payload Manager frente a la ultima version de su catalogo (su
# repositorio oficial y tus fuentes) y, para lo subido a mano con la version en el nombre, frente al GitHub de su
# autor. Avisa una vez por version nueva; «Actualizar» hace lo mismo que el boton de Payload Manager.
# ---------------------------------------------------------------------------

PLD = {"t": 0, "items": [], "error": "", "busy": False, "pm": None}
PLD_T = [0.0]
PLD_SEEN_FILE = os.path.join(DATA_DIR, "payloads_avisados.json")
# subidos a mano (sin datos del catalogo): nombre del archivo -> GitHub de su autor
PLD_GITHUB = [(re.compile(r"(?i)shadow ?mount"), "drakmor/ShadowMountPlus", "ShadowMountPlus"),
              (re.compile(r"(?i)^ftpsrv"), "ps5-payload-dev/ftpsrv", "ftpsrv"),
              (re.compile(r"(?i)^elfldr"), "ps5-payload-dev/elfldr", "elfldr"),
              (re.compile(r"(?i)bfpilot"), "ItsBlurf/BFpilot", "BFpilot"),
              (re.compile(r"(?i)zhttp|zftpd"), "seregonwar/zftpd", "zftpd")]
_FILE_VER = re.compile(r"(?i)[_\- ]v?(\d+(?:\.\d+)+(?:[-_.]?(?:alpha|beta|b|rc)\.?\d*)?)")


GH_TAGS = {}


def gh_newest_tag(repo, pre=False):
    """La versión más nueva de un proyecto en GitHub; con pre=True cuenta también las de prueba (beta, rc).
    Se guarda una hora para no gastar consultas."""
    k = (repo.lower(), pre)
    hit = GH_TAGS.get(k)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    req = urllib.request.Request(F.GH_API + "/repos/%s/releases?per_page=10" % repo, headers=F._ua())
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            lst = [x for x in json.load(r) if not x.get("draft") and (pre or not x.get("prerelease"))]
    except urllib.error.HTTPError as e:
        if e.code not in (403, 429):
            raise
        lst = [{"tag_name": F.github_release(repo)[0]}]   # límite de la API: la última, de la web de GitHub
    tag = ""
    for x in lst:
        t = (x.get("tag_name") or "").strip()
        if t and (not tag or F.pm_compare(t, tag) > 0):
            tag = t
    GH_TAGS[k] = (time.time(), tag)
    return tag


def pld_check(refresh=False):
    cfg = cfg_snapshot()
    if not cfg.get("ps5_ip"):
        raise E.PipeError("Falta la IP de la PS5: ponla en Ajustes")
    pm = F.PayloadManager(cfg["ps5_ip"])
    ver = pm.version()
    if not ver:
        with LOCK:
            PLD.update(t=time.time(), pm=None, error="Payload Manager no está abierto en la consola.")
        return pld_state()
    full = pm.list_full()
    try:
        repo = pm.repository(refresh=refresh)
    except Exception as e:
        repo, rerr = [], str(e)
    else:
        rerr = ""
    items = []
    for x in full.get("items") or []:
        it = {"slot": x.get("slot") or "", "file": x.get("filename") or "", "kind": x.get("kind") or "",
              "name": x.get("name") or x.get("filename") or "", "have": x.get("version") or "", "new": "",
              "source": x.get("source_name") or "", "source_url": x.get("source_url") or "", "id": x.get("id") or "",
              "repo": "", "how": ""}
        if it["kind"] == "repo" and it["id"]:
            cands = [r for r in repo if (r.get("id") or "") == it["id"] and
                     (not it["source_url"] or (r.get("source_url") or "").rstrip("/") == it["source_url"].rstrip("/"))]
            best = None
            for r in cands:
                if best is None or F.pm_compare(r.get("version"), best.get("version"), r.get("last_update"),
                                                best.get("last_update")) > 0:
                    best = r
            if best and F.pm_compare(best.get("version"), it["have"], best.get("last_update"),
                                     x.get("last_update")) > 0:
                it.update(new=best.get("version") or "?", how="pm", when=best.get("last_update") or "")
            # el catálogo de Payload Manager a veces va por detrás de GitHub (ShadowMountPlus, ftpsrv…): se mira allí
            gh = next((g for g in PLD_GITHUB if g[0].search(it["name"] + " " + it["file"])), None)
            if gh:
                it["repo"] = gh[1]
                if not it["new"]:
                    try:
                        pre = bool(re.search(r"(?i)alpha|beta|rc|test", it["have"] or ""))
                        tag = gh_newest_tag(gh[1], pre)
                        if tag and F.pm_compare(tag, it["have"]) > 0:
                            it.update(new=tag, how="github")
                    except Exception:
                        pass
        else:
            m = _FILE_VER.search(it["file"])
            gh = next((g for g in PLD_GITHUB if g[0].search(it["file"])), None)
            if gh:
                it["repo"] = gh[1]
                it["name"] = gh[2]
                if m:
                    it["have"] = m.group(1)
                    try:
                        tag, _ = F.github_release(gh[1])
                        if tag and F.pm_compare(tag, it["have"]) > 0:
                            it.update(new=tag, how="github")
                    except Exception:
                        pass
        items.append(it)
    # la versión nueva ya está puesta (por ejemplo con «Instalar en la consola», que la sube con su versión en el
    # nombre): el antiguo deja de pedir actualizar y se dice cuál es el nuevo
    for it in items:
        if it["how"] != "github" or not it["new"] or not it["repo"]:
            continue
        newer = [o for o in items if o is not it and o["repo"] == it["repo"] and o["have"] and
                 F.pm_compare(o["have"], it["new"]) >= 0]
        if newer:
            it.update(new="", how="", replaced=newer[0]["file"] or newer[0]["name"], replaced_ver=newer[0]["have"])
    sv = full.get("self") or {}
    if sv.get("pending_version") and F.pm_compare(sv.get("pending_version"), sv.get("running_version")) > 0:
        items.insert(0, {"slot": "pldmgr", "file": "", "kind": "self", "name": "Payload Manager",
                         "have": sv.get("running_version") or ver, "new": sv["pending_version"], "how": "restart",
                         "source": "", "source_url": "", "id": "pldmgr", "repo": "itsPLK/ps5-payload-manager"})
    try:
        procs = pm.processes()
    except Exception:
        procs = []
    combo = pld_combo(items, procs)
    with LOCK:
        PLD.update(t=time.time(), items=items, pm=ver, error=rerr, combo=combo)
    if any(c["level"] == "bad" for c in combo):
        notify("warn", "Tu mezcla de payloads puede dar problemas", combo[0]["text"], {"tab": "System"},
               key="combo:" + "|".join(sorted(c["text"][:40] for c in combo)))
    return pld_state()


def _vt(v):
    """«1.7beta12» -> (1, 7) ; «v1.11» -> (1, 11)."""
    m = re.search(r"(\d+)\.(\d+)", v or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def pld_combo(items, procs):
    """Revisa la mezcla de payloads (lo que hay guardado y lo que corre) con lo que piden sus autores ahora mismo.
    ShadowMountPlus 1.7 pide kstuff (lite 1.07 o más) y no usar etaHEN; los HEN no se mezclan entre ellos."""
    names = [(x.get("name") or "") + " " + (x.get("file") or "") for x in items]
    run = [(p.get("name") or "") for p in procs or []]
    alln = " ".join(names + run)
    out = []

    def ver(rx):
        for x in items:
            if re.search(rx, (x.get("name") or "") + " " + (x.get("file") or "")):
                return x.get("have") or ""
        return ""
    smp = ver(r"(?i)shadow.?mount")
    try:
        live = smp_info().get("ver") or ""
    except Exception:
        live = ""
    if live and (_vt(live) or (0, 0)) >= (_vt(smp) or (0, 0)):
        smp = live
    smp_v = _vt(smp)
    eta_run = any(re.search(r"(?i)etahen", n) for n in run)
    eta_have = eta_run or re.search(r"(?i)etahen", " ".join(names))
    hens = sorted({h for h in ("etaHEN", "onionHEN", "HyperHEN") if re.search(r"(?i)" + h, " ".join(run))})
    if smp_v and smp_v >= (1, 7) and eta_have:
        out.append({"level": "bad", "text": "Tienes ShadowMountPlus %s y etaHEN%s. Su autor pide no usar etaHEN con la 1.7: carga "
                    "kstuff (o kstuff-lite) en su lugar, o títulos que no arrancan y cierres raros vienen de ahí." %
                    (smp, " en marcha" if eta_run else "")})
    kl = ver(r"(?i)kstuff.?lite")
    if smp_v and smp_v >= (1, 7) and kl and _vt(kl) and _vt(kl) < (1, 7):
        out.append({"level": "bad", "text": "ShadowMountPlus %s necesita kstuff-lite 1.07 o más nuevo y tienes la %s." % (smp, kl)})
    if len(hens) > 1:
        out.append({"level": "bad", "text": "Hay varios HEN cargados a la vez (%s): usa solo uno." % ", ".join(hens)})
    if eta_run and re.search(r"(?i)kstuff", " ".join(run)):
        out.append({"level": "warn", "text": "etaHEN ya trae su propio kstuff y tienes otro cargado: sobra uno."})
    # Payload Manager da TODOS los procesos de la consola (los del sistema también) y marca los payloads con is_daemon
    n_run = len([p for p in procs or [] if p.get("is_daemon", str(p.get("name") or "").lower().endswith(".elf")) and
                 not re.search(r"(?i)payload.?manager|pldmgr|elfldr", p.get("name") or "")])
    if n_run >= 9:
        out.append({"level": "warn", "text": "Tienes %d payloads cargados. Cada uno ocupa memoria que los títulos necesitan: si alguno se "
                    "cierra, prueba quitando los que no uses." % n_run})
    if smp_v and smp_v < (1, 7) and not eta_have:
        pass
    return out


def pld_state():
    with LOCK:
        d = dict(PLD)
        d["updates"] = sum(1 for x in PLD["items"] if x.get("new"))
    try:
        d["smp"] = smp_info()
    except Exception:
        d["smp"] = None
    return d


def pld_tick():
    """Cada 6 horas con Payload Manager abierto: si sale una version nueva de algo que tienes, aviso una vez."""
    try:
        st = pld_check(refresh=True)
    except Exception as e:
        print("Actualizaciones de payloads:", e)
        return
    try:
        with open(PLD_SEEN_FILE, encoding="utf-8") as fh:
            seen = set(json.load(fh))
    except (OSError, ValueError):
        seen = set()
    new = [x for x in st["items"] if x.get("new") and "%s@%s" % (x["slot"] or x["name"], x["new"]) not in seen]
    if not new:
        return
    names = ", ".join("%s %s" % (x["name"], x["new"]) for x in new)
    notify("info", "Versión nueva de %s" % (new[0]["name"] if len(new) == 1 else "%d payloads" % len(new)),
           "%s. Pulsa para actualizar." % names, {"tab": "System", "card": "pldCard"},
           key="pld-" + names[:150])
    try:
        shots_text("🧩 PS5 Directo: hay versión nueva de %s. Actualízalo desde PS5 Directo › Sistema." % names)
    except Exception:
        pass
    seen |= {"%s@%s" % (x["slot"] or x["name"], x["new"]) for x in new}
    try:
        with open(PLD_SEEN_FILE, "w", encoding="utf-8") as fh:
            json.dump(sorted(seen)[-300:], fh)
    except OSError:
        pass


def pld_update(slot, confirm=False):
    """Actualiza un payload que vino del catalogo de Payload Manager (como su propio boton «Actualizar»). Payload
    Manager lo cambia en su sitio de forma atomica; antes se guarda copia de la version actual en el PC y despues se
    anota el SHA-256 de la nueva."""
    with LOCK:
        it = next((x for x in PLD["items"] if x["slot"] == slot), None)
    if it and it.get("how") == "github" and it.get("repo"):
        return pld_github_install(it, confirm=confirm)
    if not it or it.get("how") != "pm":
        raise E.PipeError("Ese payload no se puede actualizar desde aquí: mira su página de GitHub.")
    cfg = cfg_snapshot()
    pm = F.PayloadManager(cfg["ps5_ip"])
    c = PS.classify(it["name"], it["new"], it.get("file") or "", _pls_fw())
    if c["fw_ok"] is False:
        raise E.PipeError(c["notes"][0])
    if c["critical"] and pls_busy():
        raise E.PipeError("Espera a que termine lo que está en marcha (%s) antes de actualizar %s: es un payload "
                          "crítico." % (pls_busy(), it["name"]))
    try:
        auto = slot in [e["key"] for e in PS.parse_autoload(pm.config().get("AUTOLOAD_LIST") or "")]
    except Exception:
        auto = False
    if c["experimental"] and auto and not confirm:
        raise PS.NeedsConfirm(c)        # se cambia en su sitio: entraria sola en la carga automatica
    cur = next((x for x in pm.payloads() if x.get("slot") == slot), None) or {}
    old_sha = None
    if cur.get("path"):
        try:
            old = E.Ftp(cfg).call(lambda f: PS.ftp_read_all(f, cur["path"]))
            if old:
                old_sha = PLS.s.save_copy(old, slot=slot, name=it["name"], version=it["have"],
                                          filename=cur.get("filename"), note="antes de actualizar con Payload Manager")
        except Exception as e:
            PLS.s.log("actualizar_pm", aviso="no he podido copiar la versión actual: %s" % e, slot=slot)
    PLS.s.log("actualizar_pm_inicio", slot=slot, nombre=it["name"], version_antes=it["have"], version=it["new"],
              sha_anterior=old_sha, clase=c["level"], ruta=cur.get("path"))
    r = pm.repo_install(it["source_url"], it["id"], "replace")
    if r.get("ok") is False:
        PLS.s.log("actualizar_pm", resultado="error", slot=slot, error=str(r.get("message") or r.get("error")))
        raise E.PipeError("Payload Manager no lo ha actualizado: %s" % (r.get("message") or r.get("error") or "?"))
    new_sha = None
    try:
        now = next((x for x in pm.payloads() if x.get("slot") == slot), None) or {}
        if now.get("path"):
            got = E.Ftp(cfg).call(lambda f: PS.ftp_hash(f, now["path"]))
            new_sha = got and got[0]
            if got:
                data = E.Ftp(cfg).call(lambda f: PS.ftp_read_all(f, now["path"]))
                chk = PS.elf_check(data or b"")
                if not chk["ok"]:
                    PLS.s.log("actualizar_pm", resultado="elf_no_valido", slot=slot, errores=chk["errors"])
                    raise E.PipeError("Lo que ha dejado Payload Manager no es un .elf válido (%s). Usa «Restaurar» en "
                                      "Payloads seguros para volver al anterior." % "; ".join(chk["errors"]))
                PLS.s.save_copy(data, slot=slot, name=it["name"], version=it["new"], filename=now.get("filename"),
                                note="actualizado con Payload Manager")
    except E.PipeError:
        raise
    except Exception as e:
        PLS.s.log("actualizar_pm", aviso="no he podido leer la versión nueva: %s" % e, slot=slot)
    PLS.s.log("actualizar_pm", resultado="ok", slot=slot, version=it["new"], sha256=new_sha, anterior=old_sha)
    st = pld_check()
    return dict(st, done=it["name"], version=it["new"])


def _pld_pick_elf(elfs, stem):
    """El .elf de la release que toca en una PS5: nunca el de PS4 habiendo otro (ftpsrv publica ftpsrv-ps4.elf y
    ftpsrv-ps5.elf) ni el instalador del icono (ftpsrv-ps5-install.elf) habiendo el programa."""
    def key(a):
        n = a["name"].lower()
        return ("ps4" in n and "ps5" not in n, "install" in n, stem not in n, "ps5" not in n, len(n))
    return min(elfs, key=key)


def pld_github_install(it, confirm=False):
    """La versión nueva de GitHub, puesta en Payload Manager sin que tengas que bajar nada: se baja su .elf, se
    sube a Payload Manager con su versión en el nombre y, si el antiguo se cargaba solo al arrancar, el nuevo
    ocupa su sitio en esa lista (el antiguo se queda, por si quieres volver)."""
    cfg = cfg_snapshot()
    pm = F.PayloadManager(cfg["ps5_ip"])
    if not pm.version():
        raise E.PipeError("Abre Payload Manager en la consola para poder ponerlo")
    tag = it["new"]
    req = urllib.request.Request(F.GH_API + "/repos/%s/releases/tags/%s" % (it["repo"], urllib.parse.quote(tag)),
                                 headers=F._ua())
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            rel = json.load(r)
    except Exception as e:
        try:                                   # límite de la API de GitHub: la lista de archivos de su web
            if getattr(e, "code", None) not in (403, 429):
                raise
            rel = {"assets": F.github_assets_web(it["repo"], tag)}
        except Exception:
            raise E.PipeError("No he podido leer esa versión en GitHub (%s)" % E.net_reason(e))
    elfs = [a for a in rel.get("assets") or [] if a.get("name", "").lower().endswith(".elf")]
    if not elfs:
        raise E.PipeError("Esa versión no trae un .elf para cargar: mira su página de GitHub")
    stem = re.sub(r"(?i)[-_ ]?v?\d[\w.]*\.elf$|\.elf$", "", it.get("file") or it["name"]).lower()
    a = _pld_pick_elf(elfs, stem)
    with urllib.request.urlopen(urllib.request.Request(a["browser_download_url"], headers=F._ua()), timeout=120) as r:
        data = r.read(64 * 1024 * 1024)
    F.verify_asset(rel.get("assets") or [], a, data)
    chk = PS.elf_check(data)
    if not chk["ok"]:
        raise E.PipeError("Lo que se ha bajado no es un payload válido: %s" % "; ".join(chk["errors"]))
    name = "%s_%s.elf" % (re.sub(r"(?i)\.elf$", "", a["name"]), re.sub(r"[^\w.-]", "_", tag))
    meta = {"name": it["name"], "version": tag, "source": "github:%s@%s/%s" % (it["repo"], tag, a["name"])}
    # se instala con su version en el nombre (el antiguo se queda) y se comprueba en la consola con SHA-256
    r = PLS.pm_install(pm, name, data, meta, allow_experimental=True, fw=_pls_fw())
    c = PS.classify(it["name"], tag, name, _pls_fw())
    auto, skipped = False, ""
    if r.get("slot"):
        cur = PS.parse_autoload(pm.config().get("AUTOLOAD_LIST") or "")
        if any(e["key"] == it.get("slot") for e in cur):
            if c["experimental"] and not confirm:
                skipped = ("Es una versión de pruebas: la he dejado instalada pero no la he puesto en la carga "
                           "automática. Si quieres usarla, añádela tú desde «Payloads seguros».")
            else:
                new = [dict(e, key=r["slot"]) if e["key"] == it["slot"] else e for e in cur]
                PLS.pm_set_autoload(pm, PS.join_autoload(new), reason="nueva versión de %s (%s)" % (it["name"], tag),
                                    raw_reader=_pls_raw_text, allow_experimental=confirm, fw=_pls_fw())
                auto = True
    st = pld_check()
    return dict(st, done=it["name"], version=tag, auto=auto, auto_skipped=skipped, sha256=r.get("sha256"))


# ---------------------------------------------------------------------------
# Payloads seguros (pldsafe.py): instalar, cargar y poner en la carga automatica por separado, con copia de lo
# anterior, comprobacion SHA-256 en la consola, diario para terminar o deshacer lo que se corte y revision de la lista
# de carga automatica. Reduce riesgos; no evita que un payload defectuoso cuelgue la consola al ejecutarse.
# ---------------------------------------------------------------------------

PLS_DIR = os.path.join(DATA_DIR, "payloads_seguros")
PLS_STATE = {"offline": False, "recover_t": 0.0, "last": None}
PM_AUTOLOAD_FILE = "/data/pldmgr/autoload.txt"


def pls_busy():
    """Texto con lo que esta tocando la consola ahora mismo (o "" si nada): mientras tanto no se cambian ni se cargan
    payloads criticos."""
    parts = []
    with LOCK:
        act = [j for j in JOBS if j["status"] not in ("hecho", "error", "cancelado", "pausado")]
    if act:
        ext = sum(1 for j in act if j["status"] in ("extrayendo", "colocando", "en cola para descomprimir"))
        parts.append("%d transferencia%s%s" % (len(act), "s" if len(act) > 1 else "",
                                                " (%d descomprimiendo)" % ext if ext else ""))
    if FMOP.get("busy"):
        parts.append("una operación en Archivos de la consola")
    if BK.get("busy"):
        parts.append("una copia de seguridad o restauración")
    if CLOUD.get("busy"):
        parts.append("un envío desde tus almacenamientos")
    if any((v or {}).get("busy") for v in list(ARCH_STATE.values())):
        parts.append("un archivado en el PC")
    return ", ".join(parts)


def _pls_connect():
    return E.Ftp(cfg_snapshot()).connect()


PLS = PS.Safe(PS.Store(PLS_DIR), connect=_pls_connect, busy=pls_busy)
CONSOLE_BOOT = {"epoch": None, "t": 0}


def console_boot_epoch():
    """Cuándo se encendió la consola (reloj de este PC), con su tiempo encendida de ps5-exporter; None si no se sabe."""
    if CONSOLE_BOOT["epoch"] and time.time() - CONSOLE_BOOT["t"] < 120:
        return CONSOLE_BOOT["epoch"]
    ip = cfg_snapshot().get("ps5_ip") or ""
    if ip and _port_open(ip, F.EXPORTER_PORT, 1.2):
        try:
            up = F.exporter_summary(F.exporter_metrics(ip)).get("uptime_seconds")
            if up:
                CONSOLE_BOOT.update(epoch=time.time() - float(up), t=time.time())
                return CONSOLE_BOOT["epoch"]
        except Exception:
            pass
    return None


PLS.boot_epoch = console_boot_epoch


def _pls_fw():
    with LOCK:
        return (SETTINGS.get("console_fw") or "").strip()


def _pm_launch_fn(pm, slot):
    """Carga un payload con Payload Manager y distingue: «no se ejecuto» (se puede repetir) de «no se sabe»."""
    def go():
        try:
            pm.launch(slot)
        except E.PipeError:
            raise                                 # Payload Manager contesto con un error: no lo ejecuto
        except urllib.error.URLError as e:
            if isinstance(getattr(e, "reason", None), ConnectionRefusedError):
                err = E.PipeError("Payload Manager no responde (%s)" % e.reason)
                err.not_sent = True
                raise err
            err = E.PipeError("Payload Manager no ha contestado al cargarlo (%s): no se sabe si llegó a ejecutarse"
                              % E.net_reason(e))
            err.unknown = True
            raise err
        except OSError as e:                      # tiempo agotado o conexion cortada con la peticion ya enviada
            err = E.PipeError("Payload Manager no ha contestado al cargarlo (%s): no se sabe si llegó a ejecutarse" % e)
            err.unknown = True
            raise err
        return "ok"
    return go


def _pm_raw_autoload():
    try:
        return E.Ftp(cfg_snapshot()).call(lambda f: PS.ftp_read_all(f, PM_AUTOLOAD_FILE, 64 * 1024))
    except Exception:
        return None


def _pls_raw_text():
    raw = _pm_raw_autoload()
    return raw.decode("utf-8", "replace") if raw else None


def pls_pm():
    cfg = cfg_snapshot()
    if not cfg.get("ps5_ip"):
        raise E.PipeError("Falta la IP de la PS5: ponla en Ajustes")
    pm = F.PayloadManager(cfg["ps5_ip"])
    if not pm.version(timeout=3):
        raise E.PipeError("Abre Payload Manager en la consola para hacer esto")
    return pm


def pls_items(pm, items=None):
    out = {}
    for x in (items if items is not None else pm.payloads()):
        fn = x.get("filename") or ""
        out[x.get("slot") or fn] = {"filename": fn, "name": x.get("name") or fn, "path": x.get("path") or "",
                                    "version": x.get("version") or PS.version_of(fn), "kind": x.get("kind") or ""}
    return out


def pls_analysis(pm):
    """Revision de la carga automatica de Payload Manager y de lo que corre ahora."""
    fw = _pls_fw()
    items_l = pm.payloads()
    items = pls_items(pm, items_l)
    conf = pm.config()
    try:
        procs = pm.processes()
    except Exception:
        procs = []
    entries = PS.parse_autoload(conf.get("AUTOLOAD_LIST") or "")
    try:
        start = int(conf.get("AUTOLOAD_DELAY") or 0) * 1000
    except (TypeError, ValueError):
        start = 0
    an = PS.autoload_check(entries, items, fw, running=[p.get("name") or "" for p in procs], start_delay_ms=start)
    try:
        last = pm.autoload_status()
    except Exception:
        last = None
    if last and last.get("outcomes"):
        oc = list(last["outcomes"])
        for r in an["rows"]:
            if r.get("delay") is None and oc:
                r["outcome"] = oc.pop(0)
    run_issues = PS.running_check(procs, fw)
    installed = []
    for slot, it in items.items():
        c = PS.classify(it["name"], it["version"], it["filename"], fw)
        installed.append({"slot": slot, "file": it["filename"], "version": it["version"], "class": c,
                          "autoload": any(e["key"] == slot for e in entries)})
    return {"enabled": bool(conf.get("AUTOLOAD_ENABLED", True)), "list": conf.get("AUTOLOAD_LIST") or "",
            "rows": an["rows"], "issues": an["issues"], "fixed": PS.join_autoload(an["fixed"]) if an["fixed"] else "",
            "running": [p.get("name") for p in procs], "running_issues": run_issues, "installed": installed,
            "last": {k: last.get(k) for k in ("state", "successful", "failed", "skipped", "outcomes")} if last else None}


def pls_state(analyze=True):
    st = {"journal": list(PLS.s.journal().values()), "copies": PLS.s.index()[::-1][:60],
          "log": PLS.s.read_log(120)[::-1], "launches": PLS.s.launches(), "configs": PLS.s.configs()[:20],
          "busy": pls_busy(), "fw": _pls_fw(), "dir": PLS_DIR, "pm": None, "error": ""}
    if analyze:
        try:
            st["pm"] = pls_analysis(pls_pm())
        except Exception as e:
            st["error"] = str(e)
    return st


def pls_recover():
    pm = None
    try:
        pm = pls_pm()
    except Exception:
        pass
    res = PLS.recover(pm=pm)
    PLS_STATE.update(recover_t=time.time(), last=res)
    return res


def pls_autoload_fix():
    pm = pls_pm()
    an = pls_analysis(pm)
    if not an["fixed"]:
        raise E.PipeError("No hay pausas ni repetidos que corregir")
    return PLS.pm_set_autoload(pm, an["fixed"], reason="corregir pausas y repetidos", raw_reader=_pls_raw_text,
                               allow_experimental=True, fw=_pls_fw())


def pls_autoload_remove(slot):
    """Quita un payload de la carga automatica (y las pausas que quedan sueltas al principio o al final)."""
    pm = pls_pm()
    cur = PS.parse_autoload(pm.config().get("AUTOLOAD_LIST") or "")
    new = [e for e in cur if e["key"] != slot]
    while new and new[-1]["delay"] is not None:
        new.pop()
    return PLS.pm_set_autoload(pm, PS.join_autoload(new), reason="quitar %s" % slot, raw_reader=_pls_raw_text)


def pls_autoload_add(slot, confirm=False):
    """Añade un payload a la carga automatica con las pausas que recomienda su autor (si es de pruebas, solo si lo
    confirmas)."""
    pm = pls_pm()
    items = pls_items(pm)
    it = items.get(slot)
    if not it:
        raise E.PipeError("Ese payload no está en Payload Manager")
    cur = PS.parse_autoload(pm.config().get("AUTOLOAD_LIST") or "")
    if any(e["key"] == slot for e in cur):
        raise E.PipeError("Ya está en la carga automática")
    fam = PS.family_of(it["name"], it["filename"])
    new = list(cur)
    if fam and fam.get("delay_before") and new:
        new.append({"key": "!%d" % fam["delay_before"], "delay": fam["delay_before"]})
    new.append({"key": slot, "delay": None})
    if fam and fam.get("delay_after"):
        new.append({"key": "!%d" % fam["delay_after"], "delay": fam["delay_after"]})
    return PLS.pm_set_autoload(pm, PS.join_autoload(new), reason="añadir %s" % it["filename"],
                               raw_reader=_pls_raw_text, allow_experimental=confirm, fw=_pls_fw())


class AlreadyRunning(E.PipeError):
    pass


def pls_launch(slot, confirm=False, force=False):
    """Cargar ahora un payload guardado en Payload Manager (una vez; si no se sabe si se cargo, no se repite solo)."""
    pm = pls_pm()
    it = pls_items(pm).get(slot)
    if not it:
        raise E.PipeError("Ese payload no está en Payload Manager")
    c = PS.classify(it["name"], it["version"], it["filename"], _pls_fw())
    if c["experimental"] and not confirm:
        raise PS.NeedsConfirm(c)
    if not force and c["family"]:
        try:
            procs = [x.get("name") or "" for x in pm.processes()]
        except Exception:
            procs = []
        same = [n for n in procs if (PS.family_of(n) or {}).get("family") == c["family"]]
        if same:
            raise AlreadyRunning("%s ya está en marcha en la consola (%s)." % (c["label"], same[0]))
    r = PLS.launch(slot, _pm_launch_fn(pm, slot), {"name": it["filename"], "version": it["version"],
                                                    "filename": it["filename"], "fw": _pls_fw()}, force=force)
    return {"result": r, "name": it["filename"]}


def pls_restore(sha, slot="", target="", confirm=False):
    """Vuelve a poner una version guardada en el PC. En Payload Manager se sube como un payload mas (con su nombre) y,
    si el que sustituye estaba en la carga automatica, ocupa su sitio; en un destino fijo se cambia el archivo."""
    sha = re.sub(r"[^0-9a-f]", "", str(sha or "").lower())
    recs = [x for x in PLS.s.index() if x["sha256"] == sha]
    # la que mejor describe ese contenido: la que se guardo al instalarlo, antes que la «anterior» de otro cambio
    recs.sort(key=lambda x: (str(x.get("note") or "").startswith("anterior"), -(x.get("saved") or 0)))
    rec = recs[0] if recs else None
    if not rec:
        raise E.PipeError("No encuentro esa copia")
    data = PLS.s.load_copy(sha)
    meta = {"name": rec.get("name") or "", "version": rec.get("version") or "", "source": "copia del PC"}
    if target:
        return PLS.ftp_install(target, data, meta, allow_experimental=confirm, fw=_pls_fw())
    pm = pls_pm()
    fn = rec.get("filename") or ("%s.elf" % (re.sub(r"[^\w.-]", "_", rec.get("name") or "restaurado")[:60] or "restaurado"))
    if not fn.lower().endswith(".elf"):
        fn += ".elf"
    r = PLS.pm_install(pm, fn, data, meta, allow_experimental=confirm, fw=_pls_fw())
    out = dict(r, auto=False)
    if slot and r.get("slot") and r["slot"] != slot:
        cur = PS.parse_autoload(pm.config().get("AUTOLOAD_LIST") or "")
        if any(e["key"] == slot for e in cur):
            new = [dict(e, key=r["slot"]) if e["key"] == slot else e for e in cur]
            PLS.pm_set_autoload(pm, PS.join_autoload(new), reason="restaurar versión anterior",
                                raw_reader=_pls_raw_text, allow_experimental=confirm, fw=_pls_fw())
            out["auto"] = True
    return out


def pls_watch_tick(ftp_ok, cfg):
    """Desde la vigilancia de la consola: si la consola se apaga del todo (o se reinicia), lo que estaba cargado ya no
    existe y se pueden volver a cargar los payloads de resultado desconocido. Y termina lo que quedo a medias."""
    ip = cfg.get("ps5_ip")
    if not ip:
        return
    if not ftp_ok:
        if not PLS_STATE["offline"] and PLS.s.launches() and not _host_alive(ip):
            PLS_STATE["offline"] = True
        return
    if PLS_STATE["offline"]:
        PLS_STATE["offline"] = False
        PLS.clear_launch(None, "la consola dejó de responder y ha vuelto (apagado o reinicio)")
    if PLS.s.journal() and time.time() - PLS_STATE["recover_t"] > 60:
        PLS_STATE["recover_t"] = time.time()
        try:
            res = pls_recover()
        except Exception as e:
            print("Payloads a medias:", e)
            return
        done = {k: v for k, v in res.items() if not v.startswith("pendiente")}
        if done:
            notify("info", "Payloads: operación a medias resuelta", "; ".join(done.values())[:400],
                   {"tab": "System", "card": "plsCard"}, key="pls-rec-" + ",".join(sorted(done))[:120])


def _ok(d):
    return dict(d or {}, ok=True)


def pls_api(p, b):
    if not p.startswith("/api/pls/"):
        return None
    if p == "/api/pls/state":
        return _ok(pls_state(analyze=not b.get("quick")))
    if p == "/api/pls/recover":
        return {"ok": True, "results": pls_recover()}
    if p == "/api/pls/autoload/fix":
        return _ok(pls_autoload_fix())
    if p == "/api/pls/autoload/add":
        return _ok(pls_autoload_add(str(b.get("slot") or ""), bool(b.get("confirm"))))
    if p == "/api/pls/autoload/remove":
        return _ok(pls_autoload_remove(str(b.get("slot") or "")))
    if p == "/api/pls/autoload/restore":
        return _ok(PLS.pm_restore_config(pls_pm(), str(b.get("name") or "")))
    if p == "/api/pls/launch":
        return _ok(pls_launch(str(b.get("slot") or ""), bool(b.get("confirm")), bool(b.get("force"))))
    if p == "/api/pls/restore":
        return _ok(pls_restore(b.get("sha"), str(b.get("slot") or ""), str(b.get("target") or ""),
                                           bool(b.get("confirm"))))
    if p == "/api/pls/launch/clear":
        PLS.clear_launch(str(b.get("key") or "") or None, "lo confirmaste a mano")
        return {"ok": True}
    if p == "/api/pls/open":
        F.open_path(PLS_DIR)
        return {"ok": True}
    return None


# ---------------------------------------------------------------------------
# Preparar la consola (después de restaurarla o de un jailbreak nuevo): instala por la red, sin USB, lo de siempre
# (ftpsrv, BFpilot, nanoDNS, ShadowMountPlus y kstuff-lite), lo carga una vez en el orden que piden sus autores y,
# si quieres, lo deja en la carga automática de Payload Manager con sus pausas.
# ---------------------------------------------------------------------------
SETUP_ORDER = ("ftpsrv", "bfpilot", "nanodns", "shadowmountplus", "kstufflite")
SETUP_FAMILY = {"ftpsrv": "ftpsrv", "bfpilot": "bfpilot", "nanodns": "nanodns", "shadowmountplus": "shadowmountplus",
                "kstufflite": "kstuff-lite"}
SETUP = {"busy": False, "steps": [], "done": False, "error": "", "t": 0, "auto": False}


def _setup_payload(pid):
    return next((x for x in F.PAYLOADS + F.EXTRA_PAYLOADS if x["id"] == pid), None)


def _fw_ge(fw, v):
    try:
        return PS.fw_tuple(fw) >= PS.fw_tuple(v)
    except Exception:
        return False


def setup_plan():
    """Qué se recomienda para esta consola y qué tiene ya."""
    cfg = cfg_snapshot()
    fw = _pls_fw()
    ip = cfg.get("ps5_ip") or ""
    pm_up = bool(ip) and bool(F.PayloadManager(ip).version(timeout=3))
    elf_up = bool(ip) and _port_open(ip, int(cfg.get("elf_port") or 9021), 2)
    have, running = {}, []
    if pm_up:
        try:
            pm = F.PayloadManager(ip)
            for slot, it in pls_items(pm).items():
                fam = (PS.family_of(it["name"], it["filename"]) or {}).get("family")
                if fam:
                    have.setdefault(fam, it["filename"])
            running = [x.get("name") or "" for x in pm.processes()]
        except Exception:
            pass
    run_fam = {(PS.family_of(n) or {}).get("family") for n in running} - {None}
    if not pm_up and ip:
        # sin Payload Manager no se ve la lista de procesos, pero etaHEN (que ya trae su kstuff) se delata por su FTP
        if _port_open(ip, 1337, 1.2):
            run_fam.add("etahen")
        if E.BFpilot(cfg).alive():
            run_fam.add(SETUP_FAMILY["bfpilot"])
    other_k = sorted(f for f in run_fam if f in ("kstuff", "kstuff-dr", "kstuff-ng", "kstuff-14xx", "etahen", "titancore"))
    items = []
    for pid in SETUP_ORDER:
        p = _setup_payload(pid)
        fam = SETUP_FAMILY[pid]
        row = {"id": pid, "name": p["name"], "repo": p["repo"], "what": p.get("what", ""), "family": fam,
               "installed": have.get(fam, ""), "running": fam in run_fam, "on": True, "note": "", "risky": False}
        if pid == "ftpsrv" and ip and _port_open(ip, int(cfg.get("ftp_port") or 2121), 2):
            row["running"] = True
        if pid == "kstufflite":
            row["risky"] = True
            if fw and _fw_ge(fw, "13.61"):
                row.update(on=False, note="Tu firmware (%s) es más nuevo que el último que soporta (13.60). Para 14.00 a 14.42 "
                                          "está kstuff-ng, con su archivo kstuff-14xx.elf (guía en Descubrir › Mejorar tus "
                                          "títulos)." % fw)
            elif other_k:
                row.update(on=False, note="Ya hay otro parche del sistema en marcha (%s): no se mezclan. "
                                          "Reinicia la consola sin él si quieres este." % ", ".join(other_k))
            elif "krakenmount" in run_fam:
                row.update(on=False, note="Kraken Mount está en marcha y no convive con ShadowMountPlus.")
            elif not fw:
                row["note"] = "No sé tu firmware: ponlo en Ajustes para comprobar que le vale (hasta 13.60)."
        if pid == "shadowmountplus" and fw and _fw_ge(fw, "14.00"):
            row["note"] = "En 14.xx hace falta ShadowMountPlus 1.7 beta 13 o posterior."
        if pid == "shadowmountplus" and "krakenmount" in run_fam:
            row.update(on=False, note="Kraken Mount está en marcha y no convive con ShadowMountPlus.")
        items.append(row)
    return {"fw": fw, "ip": ip, "pm": pm_up, "elf": elf_up, "items": items, "run": dict(SETUP)}


def _setup_step(sid, state, msg=""):
    with LOCK:
        for st in SETUP["steps"]:
            if st["id"] == sid:
                st.update(state=state, msg=msg)


def setup_run(ids, auto=False):
    ids = [i for i in SETUP_ORDER if i in set(ids or [])]
    if not ids:
        raise E.PipeError("Marca al menos uno")
    with LOCK:
        if SETUP["busy"]:
            raise E.PipeError("Ya se está preparando la consola")
        SETUP.update(busy=True, done=False, error="", t=time.time(), auto=bool(auto),
                     steps=[{"id": i, "name": _setup_payload(i)["name"], "state": "pendiente", "msg": ""} for i in ids])
    threading.Thread(target=_setup_worker, args=(ids, bool(auto)), daemon=True).start()
    return dict(SETUP)


def _setup_worker(ids, auto):
    cfg = cfg_snapshot()
    ip, fw = cfg.get("ps5_ip") or "", _pls_fw()
    err = ""
    try:
        pm = F.PayloadManager(ip) if ip else None
        use_pm = bool(pm and pm.version(timeout=3))
        elf_port = int(cfg.get("elf_port") or 9021)
        if not use_pm and not _port_open(ip, elf_port, 2):
            raise E.PipeError("Abre Payload Manager en la consola (o un cargador de ELF en el puerto %d) y vuelve "
                              "a probar." % elf_port)
        try:
            running = [x.get("name") or "" for x in pm.processes()] if use_pm else []
        except Exception:
            running = []
        run_fam = {(PS.family_of(n) or {}).get("family") for n in running} - {None}
        if not use_pm and E.BFpilot(cfg).alive():
            run_fam.add(SETUP_FAMILY["bfpilot"])
        slots, prev_fam = {}, None
        for pid in ids:
            p = _setup_payload(pid)
            fam = SETUP_FAMILY[pid]
            _setup_step(pid, "descargando")
            try:
                path, tag = F.fetch_payload(pid, DATA_DIR, log=print)
                with open(path, "rb") as fh:
                    data = fh.read(64 * 1024 * 1024)
                meta = {"name": p["name"], "version": tag, "source": "github:" + p["repo"], "fw": fw}
                name = "%s_%s.elf" % (p["name"].replace(" ", "_"), re.sub(r"[^\w.-]", "_", tag or ""))
                same = False
                if use_pm:
                    _setup_step(pid, "instalando")
                    r = PLS.pm_install(pm, name, data, meta, allow_experimental=True, fw=fw, no_ftp_ok=True)
                    slots[pid], same = r.get("slot"), bool(r.get("same"))
                if fam in run_fam or (pid == "ftpsrv" and _port_open(ip, int(cfg.get("ftp_port") or 2121), 2)):
                    _setup_step(pid, "ok", "ya estaba instalado y en marcha" if same or not use_pm else
                                "ya estaba en marcha; ahora también está en Payload Manager")
                    prev_fam = fam
                    continue
                # pausas del autor: ShadowMountPlus -> 3 s -> kstuff-lite (y lo que pida cada uno)
                fd = PS.family_of(p["name"], name) or {}
                wait = max(fd.get("delay_before") or 0, (PS.family_of(prev_fam) or {}).get("delay_after") or 0) \
                    if prev_fam else 0
                if wait:
                    _setup_step(pid, "esperando", "%d s de pausa antes" % (wait // 1000))
                    time.sleep(wait / 1000.0)
                _setup_step(pid, "cargando")
                if use_pm and slots.get(pid):
                    PLS.launch(slots[pid], _pm_launch_fn(pm, slots[pid]), dict(meta, filename=name), force=False)
                else:
                    chk = PS.elf_check(data)
                    if not chk["ok"]:
                        raise E.PipeError("El .elf no es válido: " + "; ".join(chk["errors"]))
                    PLS.launch("elf:" + pid, lambda d=data: (F.send_elf(ip, elf_port, d), "ok")[1],
                               dict(meta, sha256=PS.sha256(data), filename=name), force=False)
                time.sleep(2)
                _setup_step(pid, "ok", "cargado (%s)" % (tag or "última versión"))
                prev_fam = fam
            except Exception as e:
                _setup_step(pid, "error", clean_err(str(e)))
                if pid == "shadowmountplus" and "kstufflite" in ids:
                    _setup_step("kstufflite", "saltado", "no cargo kstuff-lite sin ShadowMountPlus delante")
                    ids = [i for i in ids if i != "kstufflite"]
                if pid == "kstufflite":
                    break
        if auto:
            if not use_pm:
                err = "Para dejarlo en la carga automática hace falta Payload Manager."
            else:
                _setup_autoload(pm, ids, slots, fw)
    except Exception as e:
        err = clean_err(str(e))
    with LOCK:
        SETUP.update(busy=False, done=True, error=err)
    bad = [s["name"] for s in SETUP["steps"] if s["state"] == "error"]
    notify("info" if not (err or bad) else "warn", "Preparar la consola: " + ("listo" if not (err or bad) else "con avisos"),
           err or ("Falló: " + ", ".join(bad) if bad else "Todo cargado en el orden recomendado."),
           {"tab": "System", "card": "setupCard"}, key="setup-%d" % int(SETUP["t"]))


def _setup_autoload(pm, ids, slots, fw):
    """Pone lo instalado en la carga automática: quita las entradas de esas mismas familias y añade las nuevas en el
    orden y con las pausas de sus autores (luego lo revisa pldsafe)."""
    cur = PS.parse_autoload(pm.config().get("AUTOLOAD_LIST") or "")
    items = pls_items(pm)
    fams = {SETUP_FAMILY[i] for i in ids if slots.get(i)}
    # no se mezclan: con kstuff-lite fuera los otros kstuff; con ShadowMountPlus fuera Kraken Mount
    if "kstuff-lite" in fams:
        fams |= {"kstuff", "kstuff-dr", "kstuff-ng", "kstuff-14xx"}
    if "shadowmountplus" in fams:
        fams.add("krakenmount")
    keep = [e for e in cur if e["delay"] is not None or
            (PS.family_of(items.get(e["key"], {}).get("name", ""), items.get(e["key"], {}).get("filename", "")) or {}).get("family") not in fams]
    while keep and keep[-1]["delay"] is not None:
        keep.pop()
    new = list(keep)
    for pid in ids:
        slot = slots.get(pid)
        if not slot:
            continue
        fd = PS.family_of(SETUP_FAMILY[pid]) or {}
        if fd.get("delay_before") and new:
            if new[-1]["delay"] is None:
                new.append({"key": "!%d" % fd["delay_before"], "delay": fd["delay_before"]})
        new.append({"key": slot, "delay": None})
        if fd.get("delay_after"):
            new.append({"key": "!%d" % fd["delay_after"], "delay": fd["delay_after"]})
    while new and new[-1]["delay"] is not None:
        new.pop()
    an = PS.autoload_check(new, items, fw)
    final = an["fixed"] or new
    PLS.pm_set_autoload(pm, PS.join_autoload(final), reason="preparar la consola", raw_reader=_pls_raw_text,
                        allow_experimental=True, fw=fw)


def setup_api(p, b):
    if p == "/api/setup/plan":
        return _ok(setup_plan())
    if p == "/api/setup/run":
        return _ok({"run": setup_run(b.get("ids") or [], bool(b.get("auto")))})
    if p == "/api/setup/state":
        with LOCK:
            return _ok({"run": json.loads(json.dumps(SETUP))})
    return None


# ---------------------------------------------------------------------------
# nanoDNS: ver y cambiar su configuración (/data/nanodns/nanodns.ini) desde el PC. Se cambian solo las líneas que
# tocan; antes se guarda copia en el PC y en la consola (nanodns.ini.ps5d-anterior). Vale al volver a cargarlo.
# ---------------------------------------------------------------------------
def _nd_read(f, path, limit=512 * 1024):
    try:
        raw = PS.ftp_read_all(f, path, limit)            # None si no existe
        return raw.decode("utf-8", "replace") if raw is not None else None
    except Exception as e:
        if PS.is_missing(e):
            return None
        raise


def nanodns_state():
    cfg = cfg_snapshot()
    def go(f):
        text = _nd_read(f, ND.INI_PATH)
        log = None
        if text is not None:
            lp = ND.parse(text).get("log") or ND.LOG_PATH
            if lp.startswith("/data/"):
                raw = _nd_read(f, lp, 4 * 1024 * 1024)
                log = "\n".join((raw or "").splitlines()[-200:]) if raw is not None else None
        return text, log
    text, log = E.Ftp(cfg).call(go)
    running = None
    try:
        pm = F.PayloadManager(cfg["ps5_ip"])
        if pm.version(timeout=3):
            running = any((PS.family_of(p.get("name") or "") or {}).get("family") == "nanodns" for p in pm.processes())
    except Exception:
        pass
    return {"exists": text is not None, "text": text or "", "info": ND.parse(text or ""),
            "problems": ND.check(text) if text is not None else [], "log": log, "running": running}


def nanodns_save(text):
    text = str(text or "")
    if len(text) > 256 * 1024:
        raise E.PipeError("El archivo es demasiado grande")
    bad = [p for p in ND.check(text) if "servidor" in p and "Yandex" not in p]
    if bad:
        raise E.PipeError(bad[0])
    cfg = cfg_snapshot()
    d = os.path.join(DATA_DIR, "nanodns")
    os.makedirs(d, exist_ok=True)
    data = text.encode("utf-8")
    def go(f):
        old = _nd_read(f, ND.INI_PATH)
        if old is not None:                         # copia en el PC de lo que había
            with open(os.path.join(d, "nanodns-%s.ini" % time.strftime("%Y%m%d-%H%M%S")), "w", encoding="utf-8") as fo:
                fo.write(old)
        PS.ftp_mkdirs(f, "/data/nanodns")
        tmp = ND.INI_PATH + ".ps5d-nuevo"
        f.storbinary("STOR " + tmp, io.BytesIO(data))
        if f.size(tmp) != len(data):
            PS.ftp_try_delete(f, tmp)
            raise E.PipeError("La configuración no ha llegado entera a la consola: no he cambiado nada")
        if old is not None:
            prev = ND.INI_PATH + ".ps5d-anterior"
            PS.ftp_try_delete(f, prev)
            f.rename(ND.INI_PATH, prev)
        f.rename(tmp, ND.INI_PATH)
    E.Ftp(cfg).call(go)
    return nanodns_state()


def nanodns_reload():
    """Cierra nanoDNS y lo vuelve a cargar con Payload Manager (lee la configuración al arrancar)."""
    pm = pls_pm()
    procs = [p for p in pm.processes() if (PS.family_of(p.get("name") or "") or {}).get("family") == "nanodns"]
    items = [(slot, it) for slot, it in pls_items(pm).items()
             if (PS.family_of(it["name"], it["filename"]) or {}).get("family") == "nanodns"]
    if not items:
        raise E.PipeError("nanoDNS no está instalado en Payload Manager: instálalo desde «Preparar la consola»")
    for p in procs:
        pm.kill(p["pid"])
    time.sleep(1.5)
    slot, it = items[-1]
    PLS.launch(slot, _pm_launch_fn(pm, slot), {"name": it["filename"], "filename": it["filename"], "fw": _pls_fw()},
               force=True)
    return {"name": it["filename"], "restarted": bool(procs)}


def nanodns_api(p, b):
    if p == "/api/nanodns/state":
        return _ok(nanodns_state())
    if p == "/api/nanodns/save":
        return _ok(nanodns_save(b.get("text")))
    if p == "/api/nanodns/set":
        st = nanodns_state()
        if not st["exists"]:
            raise E.PipeError("Todavía no hay configuración: se crea la primera vez que se carga nanoDNS")
        t = st["text"]
        if b.get("fix_yandex"):
            t = ND.fix_yandex(t)
        if "quiet" in b:
            t = ND.set_general(t, "quiet", "1" if b.get("quiet") else "0")
        if "lan" in b:
            t = ND.set_general(t, "bind", "0.0.0.0" if b.get("lan") else "127.0.0.1")
        if "servers" in b:
            t = ND.set_servers(t, list(b.get("servers") or []))
        return _ok(nanodns_save(t))
    if p == "/api/nanodns/reload":
        return _ok(nanodns_reload())
    return None


# ---------------------------------------------------------------------------
# Guardian del firmware: que la consola no se actualice sola y pierdas el jailbreak (ideas de lvndry/ps5-firmware-pin)
# Solo borra la actualizacion que la consola ya bajo (/update/PS5UPDATE.PUP); nada de firmware ni de juegos.
# ---------------------------------------------------------------------------

GUARD = {"t": 0, "fw": "", "pending": None, "error": "", "hosts": None, "hosts_path": "", "busy": False, "deleted": 0}
GUARD_T = [0.0]
FW_VERSION_FILES = ("/system_ex/version.txt", "/system/version.txt", "/dev/nfs/system/version.txt", "/etc/version.txt",
                    "/system_data/settings/version.txt")
UPDATE_DIR = "/update"
UPDATE_HOSTS = ("update.playstation.com", "dl.playstation.com")
HOSTS_FILES = ("/dev/nfs/etc/hosts", "/etc/hosts")


def _ftp_text(f, path, n=64 * 1024):
    try:
        return F.ftp_read(f, path, 0, n).decode("utf-8", "replace")
    except Exception:
        return None


def _fw_of_ftp(f):
    for p in FW_VERSION_FILES:
        m = re.search(r"\d{1,2}\.\d{2}(?:\.\d+)?", _ftp_text(f, p, 4096) or "")
        if m:
            return m.group(0)
    return ""


FW_T = [0.0]


def fw_detect(force=False):
    """Si no has puesto tu firmware, se lo pregunta a la consola: sus archivos (FTP) o los programas que lo dicen
    (PS5 Download Manager, ps5-exporter). Nunca cambia el que hayas puesto tú."""
    cfg = cfg_snapshot()
    if (cfg.get("console_fw") or "").strip() or not cfg.get("ps5_ip") or (not force and time.time() - FW_T[0] < 60):
        return ""
    FW_T[0] = time.time()

    for ask in (lambda: E.Ftp(cfg).call(_fw_of_ftp), lambda: F.Ps5Dm(cfg["ps5_ip"], 3).state().get("firmware"),
                lambda: F.exporter_summary(F.exporter_metrics(cfg["ps5_ip"], 3)).get("firmware")):
        try:
            m = re.match(r"\s*(\d{1,2}\.\d{2})", str(ask() or ""))
        except Exception:
            continue
        if m and 1 <= float(m.group(1)) < 30:
            with LOCK:
                if (SETTINGS.get("console_fw") or "").strip():
                    return ""
                SETTINGS["console_fw"] = m.group(1)
            save_settings()
            notify("ok", "Firmware de tu PS5: %s" % m.group(1),
                   "Lo he leído de la consola para avisarte de lo que no arrancará. Si no es el tuyo, cámbialo en Ajustes.",
                   key="fw-auto")
            return m.group(1)
    return ""


def guard_check(remove=None):
    """Mira la version del sistema y si hay una actualizacion descargada esperando. remove=True la borra."""
    cfg = cfg_snapshot()
    out = {}

    def work(f):
        out["fw"] = _fw_of_ftp(f)
        pend = None
        try:
            for n, v in E.ftp_listdir(f, UPDATE_DIR):
                if v["type"] != "dir" and re.search(r"(?i)\.pup", n):
                    pend = {"name": n, "path": UPDATE_DIR + "/" + n, "size": v.get("size") or 0,
                            "mtime": v.get("mtime") or 0}
                    break
        except ftplib.all_errors:
            out["no_dir"] = True
        if pend and remove:
            try:
                f.delete(pend["path"])
            except ftplib.all_errors as e:
                raise E.PipeError("No pude borrar %s: %s" % (pend["path"], e))
            still = any(n == pend["name"] for n, _ in E.ftp_listdir(f, UPDATE_DIR))
            if still:
                raise E.PipeError("La consola no deja borrar %s ahora. Prueba otra vez desde la pantalla de inicio."
                                  % pend["path"])
            out["removed"] = pend["name"]
            pend = None
        out["pending"] = pend
        hp = ""
        state_hosts = None
        for p in HOSTS_FILES:
            t = _ftp_text(f, p)
            if t is not None:
                hp = p
                state_hosts = all(h in t for h in UPDATE_HOSTS)
                break
        out["hosts"], out["hosts_path"] = state_hosts, hp
    E.Ftp(cfg).call(work)
    with LOCK:
        GUARD.update(t=time.time(), fw=out.get("fw") or "", pending=out.get("pending"), error="",
                     hosts=out.get("hosts"), hosts_path=out.get("hosts_path") or "")
        if out.get("removed"):
            GUARD["deleted"] += 1
        real = re.match(r"\d+\.\d+", out["fw"]).group(0) if out.get("fw") else ""
        if real and real != (SETTINGS.get("console_fw") or "").strip():
            SETTINGS["console_fw"] = real   # el de verdad, leido de la consola (para «Comprobar arranque» y la Biblioteca)
            fw_new = True
        else:
            fw_new = False
    if fw_new:
        save_settings()
    if out.get("removed"):
        record_event = "Actualización del sistema quitada de la consola (%s)" % out["removed"]
        notify("ok", "Actualización quitada", record_event + ". Tu jailbreak sigue a salvo.", {"tab": "System"},
               key="guard-removed-%d" % int(time.time() // 60))
    return guard_state()


def guard_state():
    with LOCK:
        g = dict(GUARD)
        g.update(on=SETTINGS.get("fw_guard", True), auto=bool(SETTINGS.get("fw_guard_auto")))
    return g


def guard_tick():
    """Cada 10 minutos con la consola conectada: si ha bajado una actualizacion, aviso (o la quito si lo pediste)."""
    with LOCK:
        on, auto = SETTINGS.get("fw_guard", True), bool(SETTINGS.get("fw_guard_auto"))
    if not on:
        return
    try:
        st = guard_check(remove=False)
    except Exception as e:
        with LOCK:
            GUARD["error"] = str(e)
        return
    pend = st.get("pending")
    if not pend:
        return
    if auto:
        try:
            guard_check(remove=True)
            return
        except Exception as e:
            print("Guardián del firmware:", e)
    gb = (pend.get("size") or 0) / 1e9
    notify("err", "Tu PS5 ha descargado una actualización del sistema",
           "Si la instalas, pierdes el jailbreak. Pulsa aquí para quitarla (%s, %.1f GB). Y si la consola te la "
           "ofrece, pulsa ✕: nunca «Actualizar»." % (pend["name"], gb), {"tab": "System"},
           key="guard-%s-%s" % (pend["name"], pend.get("mtime")))
    try:
        shots_text("⚠️ PS5 Directo: tu PS5 ha descargado una actualización del sistema. Si la instalas pierdes el "
                   "jailbreak. Ábrela en PS5 Directo › Sistema › Guardián del firmware para quitarla.")
    except Exception:
        pass


def shots_text(text):
    """Avisos importantes tambien por tu bot de Telegram o webhook de Discord (si los tienes puestos en Capturas)."""
    cfg = cfg_snapshot()
    if not cfg.get("shots_send"):
        return
    tok, chat, hook = cfg.get("shots_tg_token") or "", cfg.get("shots_tg_chat") or "", cfg.get("shots_dc_hook") or ""
    if tok and chat:
        req = urllib.request.Request("%s/bot%s/sendMessage" % (TG_API, tok),
                                     data=json.dumps({"chat_id": chat, "text": text}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=20).read()
    if hook and re.match(DC_RX, hook):
        req = urllib.request.Request(hook, method="POST", data=json.dumps({"content": text}).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": "PS5Directo"})
        urllib.request.urlopen(req, timeout=20).read()


def guard_hosts(block):
    """block=True: apunta los servidores de actualizacion a 127.0.0.1 en el hosts de la consola (con copia).
    block=False: deja el hosts como estaba. Solo funciona si el hosts se puede escribir (kstuff o etaHEN)."""
    cfg = cfg_snapshot()
    res = {}

    def work(f):
        path = next((p for p in HOSTS_FILES if _ftp_text(f, p) is not None), None)
        if not path:
            raise E.PipeError("No encuentro el archivo hosts de la consola.")
        bak = path + ".ps5directo.bak"
        cur = _ftp_text(f, path, 4 * 1024 * 1024)
        if cur is None:
            raise E.PipeError("No he podido leer entero %s: no cambio nada. Prueba otra vez." % path)
        if block:
            if all(h in cur for h in UPDATE_HOSTS):
                res["already"] = True
                return
            if _ftp_text(f, bak, 4 * 1024 * 1024) is None:
                f.storbinary("STOR " + bak, io.BytesIO(cur.encode("utf-8")))
            add = "".join("127.0.0.1   %s\n" % h for h in UPDATE_HOSTS if h not in cur)
            new = cur + ("" if cur.endswith("\n") or not cur else "\n") + add
        else:
            old = _ftp_text(f, bak, 4 * 1024 * 1024)
            new = old if old is not None else "".join(ln + "\n" for ln in cur.splitlines()
                                                       if not any(h in ln for h in UPDATE_HOSTS))
        try:
            f.storbinary("STOR " + path, io.BytesIO(new.encode("utf-8")))
        except ftplib.all_errors as e:
            raise E.PipeError("La consola no deja escribir %s (%s). Hace falta kstuff o etaHEN con el sistema de "
                              "archivos completo; si no, usa la opción del DNS." % (path, e))
        now = _ftp_text(f, path, 4 * 1024 * 1024) or ""
        ok = all(h in now for h in UPDATE_HOSTS) if block else not any(h in now for h in UPDATE_HOSTS)
        if not ok:
            raise E.PipeError("El cambio en %s no se ha quedado guardado (la consola lo tiene en solo lectura). "
                              "Usa la opción del DNS." % path)
        res["path"] = path
    E.Ftp(cfg).call(work)
    guard_check(remove=False)
    return dict(res, **guard_state())


# --- YouTube (para quien entra con Y2JB): que la consola no actualice la app y se pierda el jailbreak.
# Lo mismo que hacen appinfo_editor.py de Gezine/Y2JB y la guia de SvenGDK: version 99.999.999 y la direccion
# de actualizaciones apuntando a 127.0.0.2, con copia de todo en el PC para deshacerlo.
YT_TIDS = ("PPSA01650", "PPSA01651", "PPSA01652")
YT_FAKE_VER, YT_FAKE_URI = "99.999.999", "http://127.0.0.2"
MMS = "/system_data/priv/mms"


_YT_KEY = "__system_data__priv__mms__appinfo.db"     # copia en el PC: la ruta de la consola con / cambiado por __


def yt_dir():
    return os.path.join(DATA_DIR, "youtube-copia")


def _yt_appmeta(tid):
    return ["/system_data/priv/appmeta/%s/param.json" % tid, "/user/appmeta/%s/param.json" % tid]


def yt_state():
    cfg = cfg_snapshot()
    out = {"installed": [], "blocked": None, "version": "", "backup": os.path.isfile(os.path.join(yt_dir(), "valores_originales.json"))}

    def work(f):
        for tid in YT_TIDS:
            for p in _yt_appmeta(tid):
                t = _ftp_text(f, p, 512 * 1024)
                if t:
                    try:
                        j = json.loads(t)
                    except ValueError:
                        j = {}
                    out["installed"].append(tid)
                    v = str(j.get("contentVersion") or "")
                    out["version"] = out["version"] or v
                    if out["blocked"] is None:
                        out["blocked"] = v == YT_FAKE_VER
                    break
    E.Ftp(cfg).call(work)
    return out


def yt_block(undo=False):
    """Bloquea (o deshace) las actualizaciones de YouTube.
    - Se baja appinfo.db, app.db y el param.json de YouTube, se cambian SOLO las filas de YouTube y se comprueba
      que la base de datos sigue sana antes de subirla.
    - Se sube con otro nombre y luego se renombra (si se corta a medias, la consola sigue con la buena).
    - Deshacer vuelve a poner los valores originales de YouTube en la base de datos de AHORA (no se pisa entera con
      una copia vieja: se perderia lo instalado despues). Las copias completas quedan en ~/.ps5directo/youtube-copia."""
    import sqlite3
    import shutil
    import tempfile
    cfg = cfg_snapshot()
    bdir = yt_dir()
    os.makedirs(bdir, exist_ok=True)
    orig_file = os.path.join(bdir, "valores_originales.json")
    tmp = tempfile.mkdtemp(prefix="ps5d-yt-")
    done = []

    def get(f, remote, local):
        with open(local, "wb") as fh:
            f.retrbinary("RETR " + remote, fh.write, 65536)

    def put(f, local, remote):
        part = remote + ".ps5d-nuevo"
        with open(local, "rb") as fh:
            f.storbinary("STOR " + part, fh, 65536)
        size = os.path.getsize(local)
        try:
            got = int(f.sendcmd("SIZE " + part).split()[-1])
        except (ftplib.all_errors, ValueError):
            got = size
        if got != size:
            try:
                f.delete(part)
            except ftplib.all_errors:
                pass
            raise E.PipeError("La copia de %s no ha llegado entera a la consola; no he cambiado nada." % remote)
        f.sendcmd("RNFR " + part)
        f.sendcmd("RNTO " + remote)

    def sane(db):
        con = sqlite3.connect(db)
        try:
            return con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            con.close()

    try:
        with open(orig_file, encoding="utf-8") as fh:
            orig = json.load(fh)
    except (OSError, ValueError):
        orig = {}

    def mms_files(f):
        try:
            return {n: v for n, v in E.ftp_listdir(f, MMS)}
        except ftplib.all_errors:
            return {}

    def work(f):
        installed = [t for t in YT_TIDS if any(_ftp_text(f, p, 1024) is not None for p in _yt_appmeta(t))]
        if not installed:
            raise E.PipeError("No encuentro YouTube instalado en la consola.")
        # SQLite: si la consola tiene cambios a medias (-wal / -journal con algo), la copia que bajamos no los lleva
        # y al cambiar el archivo principal se podría dañar la base de datos. Entonces no se toca nada.
        before = mms_files(f)
        pend = [n for n, v in before.items() if re.search(r"\.db-(wal|journal)$", n) and (v.get("size") or 0) > 0]
        if pend:
            raise E.PipeError("La consola tiene cambios a medias en su base de datos (%s): no toco nada. Reinicia la "
                              "consola, carga los payloads y prueba otra vez sin abrir nada antes." % ", ".join(sorted(pend)))
        if undo and not orig:
            raise E.PipeError("No hay valores originales guardados en este PC para deshacerlo.")
        files = [MMS + "/appinfo.db", MMS + "/app.db"] + [p for t in installed for p in _yt_appmeta(t)]
        local = {}
        for r in files:
            lp = os.path.join(tmp, r.replace("/", "__"))
            try:
                get(f, r, lp)
            except ftplib.all_errors:
                continue
            local[r] = lp
            keep = os.path.join(bdir, r.replace("/", "__"))
            if not os.path.isfile(keep):          # copia completa de antes de tocar nada, por si acaso
                shutil.copy2(lp, keep)
        adb = MMS + "/appinfo.db"
        if adb not in local:
            raise E.PipeError("No pude leer %s de la consola." % adb)
        if not sane(local[adb]):
            raise E.PipeError("appinfo.db de la consola ya viene dañada: no la toco. Reinicia la consola y prueba otra vez.")
        con = sqlite3.connect(local[adb])
        try:
            for t in installed:
                rows = dict(con.execute("SELECT key, val FROM tbl_appinfo WHERE titleId=? AND key IN "
                                        "('CONTENT_VERSION','VERSION_FILE_URI')", (t,)).fetchall())
                if len(rows) != 2:
                    continue
                if not undo:
                    if rows["CONTENT_VERSION"] != YT_FAKE_VER:
                        orig.setdefault(t, {}).update(ver=rows["CONTENT_VERSION"], uri=rows["VERSION_FILE_URI"])
                    ver, uri = YT_FAKE_VER, YT_FAKE_URI
                else:
                    o = orig.get(t)
                    if not o:
                        continue
                    ver, uri = o["ver"], o["uri"]
                con.execute("UPDATE tbl_appinfo SET val=? WHERE titleId=? AND key='CONTENT_VERSION'", (ver, t))
                con.execute("UPDATE tbl_appinfo SET val=? WHERE titleId=? AND key='VERSION_FILE_URI'", (uri, t))
            con.commit()
        finally:
            con.close()
        if not undo:
            with open(orig_file, "w", encoding="utf-8") as fh:
                json.dump(orig, fh, indent=1)
        if not sane(local[adb]):
            raise E.PipeError("Algo ha salido mal al preparar appinfo.db: no he cambiado nada en la consola.")
        # app.db (su copia en JSON), solo si se deja hacer limpio
        if MMS + "/app.db" in local:
            try:
                con = sqlite3.connect(local[MMS + "/app.db"])
                cols = [r[1] for r in con.execute("PRAGMA table_info(tbl_contentinfo)")]
                if "AppInfoJson" in cols:
                    for t in installed:
                        row = con.execute("SELECT AppInfoJson FROM tbl_contentinfo WHERE titleId=?", (t,)).fetchone()
                        o = orig.get(t) or {}
                        if row and row[0] and (not undo or o):
                            j = json.loads(row[0])
                            j["CONTENT_VERSION"] = o.get("ver") if undo else YT_FAKE_VER
                            j["VERSION_FILE_URI"] = o.get("uri") if undo else YT_FAKE_URI
                            con.execute("UPDATE tbl_contentinfo SET AppInfoJson=? WHERE titleId=?",
                                        (json.dumps(j, separators=(",", ":")), t))
                    con.commit()
                con.close()
                if not sane(local[MMS + "/app.db"]):
                    raise ValueError("integridad")
            except Exception as e:
                print("YouTube, app.db (no se toca):", e)
                local.pop(MMS + "/app.db", None)
        for r, lp in list(local.items()):
            if r.endswith("param.json"):
                tid = r.split("/")[-2]
                o = orig.get(tid) or {}
                if undo and not o:
                    local.pop(r)
                    continue
                with open(lp, encoding="utf-8-sig") as fh:
                    j = json.load(fh)
                j["contentVersion"] = o.get("ver") if undo else YT_FAKE_VER
                j["versionFileUri"] = o.get("uri") if undo else YT_FAKE_URI
                with open(lp, "w", encoding="utf-8") as fh:
                    json.dump(j, fh, ensure_ascii=False, indent=2)
        # justo antes de subir: si la consola ha cambiado la base de datos mientras tanto, no se pisa
        now = mms_files(f)
        for r in local:
            if r.startswith(MMS + "/"):
                n = r.rsplit("/", 1)[1]
                a, b2 = before.get(n) or {}, now.get(n) or {}
                if (a.get("size"), a.get("mtime")) != (b2.get("size"), b2.get("mtime")):
                    raise E.PipeError("La consola ha cambiado %s mientras lo preparaba: no he cambiado nada. "
                                      "Prueba otra vez sin usar la consola." % n)
        # primero lo pequeño; la base de datos la ultima
        for r in sorted(local, key=lambda x: x.endswith(".db")):
            put(f, local[r], r)
            done.append(r)
    try:
        E.Ftp(cfg).call(work)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"done": done, "backup": bdir}


# ---------------------------------------------------------------------------
# Cierres al arrancar detectados solos: cuando ShadowMountPlus apunta que algo se ha cerrado, se revisa ese
# titulo con «Comprobar arranque» y se avisa con la causa mas probable (sin tener que buscarla).
# ---------------------------------------------------------------------------

CRASH = {"seen": set(), "init": False, "last": []}
CRASH_T = [0.0]
CRASH_RX = re.compile(r"game error: ([A-Z]{4}\d{5})[^\n]*?: signal: (\d+) \((\w+)\)(?:\s*thread name: (\S+))?")


def _lib_path_for(tid):
    for x in ((LIB.get("items") or {}).get("items") or []):
        if (x.get("tid") or "").upper() == tid and x.get("path"):
            return x["path"], x.get("title") or tid
    return None, tid


def crash_explain(tid, sig="", after=None):
    """Revisa un titulo que se ha cerrado y avisa con lo mas probable. Si es algo que PS5 Directo sabe arreglar sin
    riesgo (la ampr-emu-ng vieja de lo empaquetado), lo arregla en el momento y lo dice. after: segundos que llevaba
    abierto (para distinguir «al arrancar» de «mientras lo usabas», p. ej. al cargar partida)."""
    path, title = _lib_path_for(tid)
    top, fixed = None, ""
    if path:
        try:
            r = launch_check(path, 15, quick=True)
            rank = {"bad": 3, "warn": 2}
            probs = sorted([c for c in r.get("checks") or [] if c["level"] in rank
                            and not c["text"].startswith("Falta la portada")], key=lambda c: -rank[c["level"]])
            top = probs[0] if probs else None
            title = r.get("title") or title
            amp = next((c for c in probs if c["text"].startswith("Lleva ampr-emu-ng")), None)
            if amp and SETTINGS.get("ampr_auto", True):
                try:
                    res = ampr_update(["%s/%s/libSceAmpr.sprx" % (path, fl) for fl in ("fakelib", "fakelib2")])
                    if res["done"]:
                        fixed = res["ver"]
                        top = amp
                except Exception as e:
                    print("Arreglar AMPR tras el cierre:", e)
        except Exception as e:
            print("Revisar cierre:", e)
    when = "al arrancar" if after is None or after < 75 else "a los %d min de abrirlo" % max(1, int(after // 60))
    if fixed:
        body = ("Llevaba una ampr-emu-ng vieja, que suele ser la causa. Ya le he puesto la %s (la de antes queda como "
                ".bak): ábrelo otra vez. Si vuelve a pasar, pulsa aquí para revisarlo." % fixed)
    elif top:
        body = "Lo más probable: %s %s" % (top["text"], top.get("fix") or "")
    elif sig:
        body = LAUNCH_CODES.get(sig) or "Se cerró con %s." % sig
    else:
        body = "No encuentro nada raro en la carpeta. Pulsa para ver el registro y las últimas capturas."
    notify("ok" if fixed else "err", "«%s» se ha cerrado %s%s" % (title, when, " (%s)" % sig if sig else ""), body,
           {"tab": "Library", "check": path, "title": title} if path else {"tab": "Library"},
           key="crash-%s-%d" % (tid, int(time.time() // 120)))
    with LOCK:
        CRASH["last"].insert(0, {"t": time.time(), "tid": tid, "title": title, "sig": sig, "body": body, "path": path,
                                 "fixed": fixed, "when": when})
        del CRASH["last"][10:]


def crash_tick(force=False):
    if not force and time.time() - CRASH_T[0] < 90:
        return
    CRASH_T[0] = time.time()
    cfg = cfg_snapshot()
    found = []

    def work(f):
        since = _console_now(f) - 20 * 60
        for lg in _recent_logs(f, ["/data/shadowmount", "/data/shadowmountplus"], since, limit=4):
            for m in CRASH_RX.finditer(lg.get("tail") or ""):
                found.append((m.group(0), m.group(1).upper(), m.group(3)))
    try:
        E.Ftp(cfg).call(work)
    except Exception:
        return
    fresh = [x for x in found if x[0] not in CRASH["seen"]]
    for x in found:
        CRASH["seen"].add(x[0])
    if not CRASH["init"]:          # lo que ya estaba al abrir el programa no se avisa
        CRASH["init"] = True
        return
    for _, tid, sig in fresh[-3:]:
        CRASH.setdefault("by", {})[tid] = time.time()
        crash_explain(tid, sig, _open_secs(tid))


def _open_secs(tid):
    """Cuánto llevaba abierto un título según el registro de aperturas (None si no se sabe)."""
    try:
        with PLAYED_LOCK:
            d = played_load()
        st = (d.get("open") or {}).get(tid) or (d.get("titles") or {}).get(tid, {}).get("last")
        return max(0, time.time() - float(st)) if st else None
    except Exception:
        return None


def after_launch(tid):
    """Tras «Abrir en la consola»: si a los 25 s no esta abierto (lo dice ps5-exporter), se revisa por que."""
    time.sleep(25)
    try:
        crash_tick(force=True)
    except Exception:
        pass
    now = dict(NOWPLAY)
    if now.get("src") == "exporter" and time.time() - now.get("t", 0) < 120 and now.get("tid") and now["tid"] != tid:
        crash_explain(tid)


# ---------------------------------------------------------------------------
# Novedades de la scene: lo que se publica en el catalogo de RecompStore (recompstore.com/catalog.json), solo para
# leerlo (nombre, autor, que es, version y su pagina). PS5 Directo no instala ni aloja nada de eso.
# ---------------------------------------------------------------------------

RECOMP_URL = os.environ.get("PS5D_RECOMP") or "https://recompstore.com/catalog.json"
RECOMP = {"t": 0, "items": [], "error": "", "updated": ""}
RECOMP_FILE = os.path.join(DATA_DIR, "novedades_scene.json")


# De qué consola es cada port. RecompStore 4.0 lo dice en «console»; si falta, se saca de lo que pide («Xbox 360 disc
# image», «Z64»…) o de su resumen. Solo si está claro: en la duda, nada.
CONSOLES = {"n64", "x360", "xbox", "xone", "xseries", "ps1", "ps2", "ps3", "ps4", "psp", "vita", "gc", "wii", "wiiu", "switch",
            "switch2", "3ds", "ds", "gba", "gb", "gbc", "snes", "nes", "vb", "genesis", "s32x", "saturn", "dc", "gg", "pce",
            "atari2600", "arcade", "amiga", "cdi", "pc", "mobile"}
CONSOLE_RX = [(k, re.compile(rx, re.I)) for k, rx in (
    ("x360", r"\bxbox ?360\b|\bx360\b"), ("xone", r"\bxbox one\b"), ("xseries", r"\bxbox series\b"),
    ("xbox", r"\bxbox\b(?! ?(?:360|one|series|live))"),
    ("n64", r"\bn64\b|\bnintendo 64\b|\.z64\b"), ("gc", r"\bgame ?cube\b"), ("wiiu", r"\bwii ?u\b"), ("wii", r"\bwii\b(?! ?u\b)"),
    ("switch2", r"\bswitch 2\b"), ("switch", r"\b(?:nintendo switch|your own switch)\b(?! ?2)"), ("3ds", r"\b3ds\b"),
    ("ds", r"\bnintendo ds\b|\bnds\b"), ("gba", r"\bgba\b|\bgame ?boy advance\b"), ("gbc", r"\bgbc\b|\bgame ?boy colou?r\b"),
    ("gb", r"\bgame ?boy\b(?! ?(?:advance|colou?r))"), ("snes", r"\bsnes\b|\bsuper nintendo\b"), ("nes", r"\bnes\b"),
    ("ps1", r"\bps1\b|\bpsx\b|\bplaystation 1\b"), ("ps2", r"\bps2\b|\bplaystation 2\b"), ("ps3", r"\bps3\b|\bplaystation 3\b"),
    ("psp", r"\bpsp\b"), ("vita", r"\b(?:ps ?)?vita\b"),
    ("genesis", r"\b(?:sega )?genesis\b|\bmega ?drive\b"), ("saturn", r"\bsega saturn\b"), ("dc", r"\bdreamcast\b"),
    ("arcade", r"\bmame\b"), ("mobile", r"\bapk\b"), ("pc", r"\bpc (?:install|version|copy)\b"))]


def _console_of(x):
    """El id de la consola original de un port (los de RecompStore), o «»."""
    if x.get("cat") != "games":
        return ""
    for k in ("needs", "blurb"):
        hit = sorted((m.start(), c) for c, rx in CONSOLE_RX for m in [rx.search(str(x.get(k) or ""))] if m)
        if hit:
            return hit[0][1]                         # la primera que nombra es la del port
    return ""


def _recomp_item(x, soon):
    src = x.get("source") if isinstance(x.get("source"), dict) else {}
    repo = str(src.get("repo") or x.get("repo") or "")   # catalogo de RecompStore: "repo" va suelto
    tags = x.get("tags") if isinstance(x.get("tags"), list) else []
    req = [r for r in (x.get("requires") or []) if isinstance(r, str)][:8]
    when = str(x.get("released") or x.get("date") or "")[:25]
    shots = []
    for k in ("screenshots", "images", "gallery", "media", "shots"):
        for v in (x.get(k) if isinstance(x.get(k), list) else []):
            u = v if isinstance(v, str) else (v.get("url") or v.get("src") or v.get("image") or "") if isinstance(v, dict) else ""
            if u and not re.search(r"\.(mp4|webm|m3u8)(\?|$)", str(u), re.I):
                shots.append(str(u))
    vid = ""
    for k in ("video", "trailer", "youtube"):
        v = x.get(k)
        v = v.get("url") if isinstance(v, dict) else v
        if isinstance(v, str) and re.match(r"^https://", v):
            vid = v[:300]
            break
    pop = 0
    for k, v in x.items():                         # downloads, downloadCount, installs, popularity, stars…
        if re.search(r"(?i)download|install|popular|views|stars|likes|plays", str(k)) and not isinstance(v, (dict, list, bool)):
            try:
                pop = max(pop, int(float(v or 0)))
            except (TypeError, ValueError):
                pass
        elif isinstance(v, dict) and re.search(r"(?i)stat|metric|count", str(k)):
            for k2, v2 in v.items():
                if re.search(r"(?i)download|install|popular|views", str(k2)) and isinstance(v2, (int, float)):
                    pop = max(pop, int(v2))
    def url(u):
        u = str(u or "")
        if u.startswith("/"):
            u = "https://recompstore.com" + u
        return u if re.match(r"^https://", u) else ""
    return {"id": str(x.get("id") or "")[:60], "name": str(x.get("name") or x.get("id") or "")[:120],
            "author": str(x.get("author") or "")[:80], "cat": str(x.get("category") or "games")[:20],
            "blurb": str(x.get("blurb") or "")[:300], "desc": str(x.get("description") or "")[:2500],
            "needs": str(x.get("needs") or "")[:600], "version": str(x.get("version") or "")[:30],
            "when": when, "repo": repo if re.match(r"^[\w.-]+/[\w.-]+$", repo) else "",
            "icon": url(x.get("icon")), "hero": url(x.get("hero") or x.get("banner")), "tags": [str(t)[:30] for t in tags][:8],
            "requires": req, "soon": soon, "news": str(x.get("news") or "")[:600],
            "shots": [u for u in (url(v) for v in shots) if u][:8], "video": vid, "pop": pop,
            "cover": url(x.get("cover")), "console": x["console"] if x.get("console") in CONSOLES else "",
            "added": str(x.get("added") or x.get("addedAt") or x.get("createdAt") or x.get("created") or x.get("dateAdded")
                         or x.get("firstReleased") or x.get("published") or "")[:25]}



# Correcciones de portadas (portadas.json en el GitHub de PS5 Directo): para los pocos casos en que la imagen del
# catálogo no representa bien un port. Solo cambia lo que está en la lista.
COVERS_URL = os.environ.get("PS5D_COVERS") or "https://raw.githubusercontent.com/jstrdev/ps5directo/main/portadas.json"
COVERS = {"t": 0, "d": {}}


def covers_fix():
    if time.time() - COVERS["t"] < 6 * 3600:
        return COVERS["d"]
    d = {}
    try:
        req = urllib.request.Request(COVERS_URL, headers={"User-Agent": "PS5Directo/" + VERSION})
        with urllib.request.urlopen(req, timeout=10) as r:
            j = json.loads(r.read(500000).decode("utf-8", "replace"))
        if isinstance(j, dict):
            d = {str(k).lower(): v for k, v in j.items() if isinstance(v, dict) and not str(k).startswith("_")}
    except Exception:
        try:
            with open(os.path.join(HERE, "portadas.json"), encoding="utf-8") as fh:
                j = json.load(fh)
            d = {str(k).lower(): v for k, v in j.items() if isinstance(v, dict) and not str(k).startswith("_")}
        except Exception:
            d = COVERS["d"]
    COVERS.update(t=time.time(), d=d)
    return d

FEAT_URL = os.environ.get("PS5D_FEAT") or "https://raw.githubusercontent.com/jstrdev/ps5directo/main/destacados.json"
FEAT = {"t": 0.0, "d": []}


def featured():
    """Los destacados del cartel de Descubrir: un destacados.json en GitHub que se cambia sin sacar versión nueva
    (lo que más se está jugando o lo nuevo de la emulación). Si GitHub no contesta, el que viene con la app."""
    if time.time() - FEAT["t"] < 3 * 3600:
        return FEAT["d"]
    j = None
    try:
        req = urllib.request.Request(FEAT_URL, headers={"User-Agent": "PS5Directo/" + VERSION})
        with urllib.request.urlopen(req, timeout=10) as r:
            j = json.loads(r.read(500000).decode("utf-8", "replace"))
    except Exception:
        try:
            with open(os.path.join(HERE, "destacados.json"), encoding="utf-8") as fh:
                j = json.load(fh)
        except Exception:
            j = None
    items = []
    today = time.strftime("%Y-%m-%d")
    for x in ((j or {}).get("items") if isinstance(j, dict) else j) or []:
        if not isinstance(x, dict) or not x.get("title"):
            continue
        until = str(x.get("until") or "")
        if not until and x.get("from"):          # sin fecha de fin: dos semanas desde que se puso
            try:
                until = time.strftime("%Y-%m-%d", time.localtime(time.mktime(time.strptime(str(x["from"]), "%Y-%m-%d"))
                                                                 + 14 * 86400))
            except ValueError:
                until = ""
        if until and until < today:
            continue                      # caducado
        items.append({k: x.get(k) for k in ("id", "title", "title_en", "text", "text_en", "img", "badge", "badge_en",
                                            "cat", "cat_en", "install", "url", "pro", "until", "note", "note_en", "from")})
    FEAT.update(t=time.time(), d=items[:10] if j is not None else FEAT["d"])
    return FEAT["d"]


CAT_URL = os.environ.get("PS5D_CATALOGO") or "https://raw.githubusercontent.com/jstrdev/ps5directo/main/catalogo.json"
CAT = {"t": 0.0, "tr": {}}


def _catalog_use(j):
    with LOCK:
        CAT["tr"] = F.remote_apply(j)
        _mine_apply(_mine_read())              # los añadidos van detrás (y no se pisan con los remotos)


def _catalog_fetch():
    try:
        req = urllib.request.Request(CAT_URL, headers={"User-Agent": "PS5Directo/" + VERSION})
        with urllib.request.urlopen(req, timeout=15) as r:
            _catalog_use(json.loads(r.read(500000).decode("utf-8", "replace")))
    except Exception as e:
        print("catalogo.json de GitHub: %s" % e)
    finally:
        CAT["busy"] = False


def catalog_remote():
    """Tarjetas extra de Descubrir desde catalogo.json en GitHub (cada 3 horas): se añaden sin sacar versión.
    Sin esperar: la primera vez se usa el que viene con la app y el de GitHub se lee por detrás.
    Devuelve las traducciones al inglés de sus textos."""
    if not CAT["t"]:
        try:
            with open(os.path.join(HERE, "catalogo.json"), encoding="utf-8") as fh:
                _catalog_use(json.load(fh))
        except Exception:
            pass
    if time.time() - CAT["t"] >= 3 * 3600 and not CAT.get("busy"):
        CAT["t"] = time.time()
        CAT["busy"] = True
        threading.Thread(target=_catalog_fetch, daemon=True).start()
    return CAT["tr"]


ESC_URL = os.environ.get("PS5D_ESCENA") or "https://raw.githubusercontent.com/jstrdev/ps5directo/main/escena.json"
ESC = {"t": 0.0, "d": [], "upd": "", "hot": [], "pop": {}, "rel": {}}


def escena(wait=0.0):
    """Lo de _escena_read, sin esperar a internet: la primera vez se usa el escena.json que trae la app (si lo trae)
    y el de GitHub se lee por detrás; después, si tiene más de una hora, se renueva también por detrás. Con wait se
    espera como mucho esos segundos a que llegue (si aún no hay nada que enseñar)."""
    if time.time() - ESC["t"] < 3600:
        return ESC["d"]
    if ESC.get("busy"):
        if wait and not ESC["d"] and ESC.get("ev"):
            ESC["ev"].wait(wait)
        return ESC["d"]
    if not ESC["t"] and not ESC["d"]:
        _escena_read(local=True)                 # al momento, del archivo que trae la app
        ESC["t"] = 0.0
    ESC["busy"] = True
    ev = ESC["ev"] = threading.Event()

    def bg():
        try:
            _escena_read()
        finally:
            ESC["busy"] = False
            ev.set()
    threading.Thread(target=bg, daemon=True).start()
    if wait and not ESC["d"]:
        ev.wait(wait)
    return ESC["d"]


def _escena_read(local=False):
    """Novedades de la scene que se generan solas: una GitHub Action del repo de PS5 Directo (tools/escena.py) mira
    cada 3 horas las versiones nuevas de todo lo de Descubrir y los proyectos nuevos de PS5 en GitHub y deja la
    lista en escena.json. La app solo la lee (1 petición por hora, sin gastar el límite de GitHub de cada uno)."""
    j = None
    try:
        if local:
            raise OSError("solo el archivo local")
        req = urllib.request.Request(ESC_URL, headers={"User-Agent": "PS5Directo/" + VERSION})
        with urllib.request.urlopen(req, timeout=10) as r:
            j = json.loads(r.read(2000000).decode("utf-8", "replace"))
    except Exception:
        try:
            with open(os.path.join(HERE, "escena.json"), encoding="utf-8") as fh:
                j = json.load(fh)
        except Exception:
            j = None
    out = []
    for x in ((j or {}).get("items") or []) if isinstance(j, dict) else []:
        if not isinstance(x, dict) or not re.match(r"^[\w.-]+/[\w.-]+$", str(x.get("repo") or "")):
            continue
        u = str(x.get("url") or "")
        out.append({"id": str(x.get("id") or "")[:120], "kind": "new" if x.get("kind") == "new" else "update",
                    "repo": x["repo"], "cid": str(x.get("cid") or "")[:40], "name": str(x.get("name") or x["repo"])[:80],
                    "tag": str(x.get("tag") or "")[:40], "pre": bool(x.get("pre")), "date": str(x.get("date") or "")[:25],
                    "notes": str(x.get("notes") or "")[:400], "desc": str(x.get("desc") or "")[:300],
                    "stars": int(x.get("stars") or 0) if str(x.get("stars") or "0").isdigit() else 0,
                    "url": u if u.startswith("https://github.com/") else "https://github.com/" + x["repo"],
                    # src = solo da el código (se construye con tu copia); first = cuándo lo vio el robot; img = su portada
                    "src": bool(x.get("src")), "first": str(x.get("first") or "")[:25],
                    "img": str(x.get("img") or "")[:400] if str(x.get("img") or "").startswith("https://") else "",
                    "ico": str(x.get("ico") or "")[:400] if str(x.get("ico") or "").startswith("https://") else ""})
    hot = []
    for h in ((j or {}).get("hot") or []) if isinstance(j, dict) else []:
        if isinstance(h, dict) and re.match(r"^[\w.-]+/[\w.-]+$", str(h.get("repo") or "")) and not F.scene_skip(
                str(h.get("repo")) + " " + str(h.get("name") or "")):
            u = str(h.get("url") or "")
            hot.append({"repo": h["repo"], "cid": str(h.get("cid") or "")[:40], "kind": "new" if h.get("kind") == "new" else "update",
                        "name": str(h.get("name") or h["repo"])[:80], "tag": str(h.get("tag") or "")[:40],
                        "text": str(h.get("text") or "")[:400], "from": str(h.get("from") or "")[:10],
                        "big": str(h.get("big") or "")[:8], "stars": int(h.get("stars") or 0) if str(h.get("stars") or "0").isdigit() else 0,
                        "url": u if u.startswith("https://github.com/") else "https://github.com/" + h["repo"]})
    pop, rel = {}, {}
    if isinstance(j, dict):                    # descargas de la última semana y fecha de la última versión de cada repo
        for k, v in (j.get("pop") or {}).items() if isinstance(j.get("pop"), dict) else []:
            if isinstance(k, str) and isinstance(v, int) and v > 0:
                pop[k.lower()[:120]] = v
        for k, v in (j.get("rel") or {}).items() if isinstance(j.get("rel"), dict) else []:
            if isinstance(k, str) and isinstance(v, list) and len(v) == 2:
                rel[k.lower()[:120]] = [str(v[0])[:40], str(v[1])[:25]]
    if j is not None:
        ESC.update(t=time.time(), d=out[:120], upd=str((j or {}).get("updated") or "")[:30], hot=hot[:3], pop=pop, rel=rel)
    else:
        ESC["t"] = time.time() - 3000           # sin red: se reintenta en 10 minutos
    return ESC["d"]


def recomp_fetch(force=False):
    """Catálogo de RecompStore. Para que «Novedades de la scene» abra al momento: se enseña lo último guardado
    (también tras reiniciar la app) y, si tiene más de una hora, se renueva por detrás."""
    with LOCK:
        if not RECOMP["items"] and not RECOMP.get("disk"):
            RECOMP["disk"] = True
            try:
                with open(RECOMP_FILE, encoding="utf-8") as fh:
                    d = json.load(fh)
                if isinstance(d.get("items"), list) and d["items"]:
                    RECOMP.update(items=d["items"], updated=str(d.get("updated") or ""), t=float(d.get("t") or 0) if d.get("v") == VERSION else 1,
                                  ok_t=float(d.get("t") or 0))
                    for it in RECOMP["items"]:
                        it["new"] = it.get("id") in set(d.get("unseen") or [])
            except Exception:
                pass
        fresh = time.time() - RECOMP["t"] < 3600 and RECOMP["items"]
        have = bool(RECOMP["items"])
        busy = RECOMP.get("busy")
    if fresh and not force:
        return
    if have and not force:
        if not busy:
            with LOCK:
                RECOMP["busy"] = True
            threading.Thread(target=_recomp_bg, daemon=True).start()
        return
    _recomp_fetch_now()


def _recomp_bg():
    try:
        _recomp_fetch_now()
    finally:
        with LOCK:
            RECOMP["busy"] = False


def _recomp_items_now():
    """Lo de PS5 del catálogo de RecompStore: (fichas, json entero)."""
    req = urllib.request.Request(RECOMP_URL, headers={"User-Agent": "PS5Directo/%s" % VERSION, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=12) as r:
        j = json.loads(r.read(8 * 1024 * 1024).decode("utf-8", "replace"))
    if True:
        items, seen = [], set()
        known = ["apps", "newerStoreApps", "v2Apps", "comingSoon", "comingSoonV2"]
        keys = known + [k for k, v in j.items() if k not in known and isinstance(v, list) and v and isinstance(v[0], dict)]
        for key in keys:                              # todas las listas del catálogo, también las que añadan más adelante
            soon = "soon" in key.lower()
            for x in j.get(key) or []:
                if not isinstance(x, dict) or x.get("beta") or x.get("testing") or not (x.get("name") or x.get("id")):
                    continue
                if key not in known and not any(x.get(k) for k in ("source", "repo", "version", "category")):
                    continue                          # colecciones, desarrolladores, destacados…: no son programas
                plat = x.get("platform") or x.get("platforms") or ""
                plat = " ".join(plat) if isinstance(plat, list) else str(plat)
                if plat and "ps5" not in plat.lower():
                    continue                          # solo lo de PS5 (el catálogo también puede traer cosas de PC)
                it = _recomp_item(x, soon)
                if it["id"] and it["id"] not in seen:
                    seen.add(it["id"])
                    it["pos"] = len(items)            # orden del catálogo (las tiendas añaden lo nuevo al final)
                    it["src"] = key
                    items.append(it)
    return items, j


def _recomp_fetch_now():
    try:
        rerr = ""
        try:
            items, j = _recomp_items_now()
        except Exception as e:
            # RecompStore no contesta: se sigue con lo suyo de la última vez y, si contesta, con prosperostore.net
            rerr = str(e) if isinstance(e, E.PipeError) else "recompstore.com: %s" % e
            try:
                with open(RECOMP_FILE, encoding="utf-8") as fh:
                    old = json.load(fh).get("items") or []
            except Exception:
                old = []
            items, j = [dict(x) for x in old if x.get("src") != "prospero"], {}
            for x in items:
                x.pop("pro", None)
        try:
            pro = PRO.fetch()
        except Exception as e:
            print("Catálogo de prosperostore.net: %s" % e)
            pro = None
        if rerr and not pro:
            raise E.PipeError(rerr)
        if pro:
            items = pro_merge(items, pro)
        items.sort(key=lambda x: (not x["soon"], x["when"]), reverse=True)
        rank = []                                     # listas de «populares» del catálogo (ids o fichas, en orden)
        for k, v in j.items():
            if isinstance(v, list) and re.search(r"(?i)popular|trending|top|featured|mostused", k):
                for e in v:
                    i = e if isinstance(e, str) else (e.get("id") if isinstance(e, dict) else None)
                    if i and i not in rank:
                        rank.append(str(i))
        for it in items:
            if it["id"] in rank:
                it["prank"] = rank.index(it["id"]) + 1
        prev = {}
        try:
            with open(RECOMP_FILE, encoding="utf-8") as fh:
                prev = json.load(fh)
        except Exception:
            pass
        known = set(prev.get("known") or [])
        seen_at = dict(prev.get("seen_at2") or {})     # cuándo vio PS5 Directo cada cosa por primera vez
        now = int(time.time())
        for it in items:                              # lo que ya conocía antes de guardar fechas cuenta como «de siempre»
            seen_at.setdefault(it["id"], 0 if (not known or it["id"] in known or not prev.get("seen_at2")) else now)
            it["seen"] = seen_at[it["id"]]
        first = not known
        for it in items:
            it["new"] = (not first) and it["id"] not in known
            it["new"] = it["new"] or it["id"] in set(prev.get("unseen") or [])
        unseen = [it["id"] for it in items if it["new"]]
        try:
            with open(RECOMP_FILE, "w", encoding="utf-8") as fh:
                # «known» no olvida: si un día falla una de las dos fuentes, lo suyo no vuelve luego como nuevo
                json.dump({"known": sorted(known | {it["id"] for it in items}), "unseen": unseen, "seen_at2": seen_at,
                           "items": items, "updated": str(j.get("updated") or "")[:30], "t": time.time(), "v": VERSION}, fh)
        except OSError:
            pass
        with LOCK:
            RECOMP.update(t=time.time(), ok_t=time.time(), items=items, error="", updated=str(j.get("updated") or "")[:30],
                          recomp_error=rerr, pro_n=len(pro or {}))
        if unseen and not first:
            notify("info", "Novedades de la scene: %d nuevas" % len(unseen),
                   ", ".join(it["name"] for it in items if it["new"])[:300], {"tab": "Library", "view": "news"},
                   key="recomp-%s" % ",".join(sorted(unseen))[:120])
    except Exception as e:
        # si falla, se vuelve a probar a los 5 minutos (antes, a la hora; con los bloqueos del fútbol a Cloudflare
        # el catálogo se quedaba días sin renovar sin que se notara)
        with LOCK:
            RECOMP.update(error=str(e) if isinstance(e, E.PipeError) else
                          "recompstore.com: %s" % e, t=time.time() - 3600 + 300)


# ---------------------------------------------------------------------------
# Segunda fuente de Descubrir: el catálogo de homebrew de prosperostore.net (darkxex/ps5-homebrew-catalog). Solo apps
# nativas de PS5, cada una con el archivo exacto de la versión de su autor en GitHub, su SHA-256, tamaño y versión
# (contentVersion). Va firmado (Ed25519): se usa solo si la firma es buena y cada archivo coincide con su huella.
# Se junta con RecompStore sin repetir y, si RecompStore no contesta, Descubrir sigue al día con este.
# ---------------------------------------------------------------------------
PRO_API = (os.environ.get("PS5D_PROSPERO") or "https://prosperostore.net/api/v1/").rstrip("/") + "/"
PRO_KEYS = [bytes.fromhex("87391bf1698ecef101bf5e29dc8585ee5947d571e19470de7411c5d3b137b5cf"),
            bytes.fromhex("509bcfab7edfb4e5ed23639488517c6ef2657c13b6b7f2bf699c8989d9b0dd7b")]
if os.environ.get("PS5D_PROSPERO_KEYS"):              # solo para las pruebas (un catálogo firmado con otra clave)
    PRO_KEYS = [bytes.fromhex(k) for k in os.environ["PS5D_PROSPERO_KEYS"].split(",") if k]
PRO_CAT = {"console-ports": "games", "pc-ports": "games", "homebrew-games": "games", "showcases": "games",
           "emulators": "emulators", "utilities": "tools", "tools": "tools", "ai": "apps", "video": "apps",
           "music": "apps", "streaming": "apps"}
PRO_CV_RX = re.compile(r"^\d{2}\.\d{3}\.\d{3}$")


class Prospero:
    """Baja y comprueba el catálogo. Guarda en el PC lo ya comprobado: cada vez solo se pide lo que ha cambiado."""
    def __init__(self, folder):
        self.dir = folder
        self.state_path = os.path.join(folder, "estado.json")
        self.lock = threading.Lock()
        self.t = 0
        self.apps = {}

    def _get(self, path, limit=4 * 1024 * 1024):
        req = urllib.request.Request(PRO_API + path, headers={"User-Agent": "PS5Directo/%s" % VERSION,
                                                              "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read(limit)

    def _state(self):
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return {"seq": 0, "hash": {}, "apps": {}}

    def fetch(self, max_age=3 * 3600):
        """{id: ficha completa} de lo que se puede instalar, comprobado. Lanza si no se puede comprobar."""
        with self.lock:
            if self.apps and time.time() - self.t < max_age:
                return self.apps
            st = self._state()
            man_raw, sig = self._get("manifest.json", 2 * 1024 * 1024), self._get("manifest.sig", 1024)
            if not any(F.ed25519_verify(k, man_raw, sig) for k in PRO_KEYS):
                raise E.PipeError("la firma del catálogo de prosperostore.net no es buena: no lo uso")
            man = json.loads(man_raw.decode("utf-8"))
            seq = int(man.get("sequence") or 0)
            if seq < int(st.get("seq") or 0):
                raise E.PipeError("el catálogo de prosperostore.net es más viejo que el que ya tenía: no lo uso")
            files = man.get("files") or {}
            idx_raw = self._get("index.json")
            if hashlib.sha256(idx_raw).hexdigest() != files.get("index.json"):
                raise E.PipeError("index.json de prosperostore.net no coincide con su firma")
            idx = json.loads(idx_raw.decode("utf-8"))
            want = {}
            for a in idx.get("apps") or []:
                aid = str(a.get("id") or a.get("titleid") or "")
                path = "apps/%s.json" % aid
                if a.get("status") == "available" and re.match(r"^[A-Z]{4}\d{5}(-[\w.-]+)?$", aid) and path in files:
                    want[aid] = (path, files[path], a)
            old_apps, old_hash = st.get("apps") or {}, st.get("hash") or {}
            todo = [aid for aid, (path, h, _) in want.items() if old_hash.get(path) != h or aid not in old_apps]
            got = {}

            def one(aid):
                path, h, _ = want[aid]
                raw = self._get(path, 512 * 1024)
                if hashlib.sha256(raw).hexdigest() == h:
                    got[aid] = json.loads(raw.decode("utf-8"))
            ths = []
            for i in range(0, len(todo), 6):          # de 6 en 6: es un sitio de la comunidad
                ths = [threading.Thread(target=one, args=(aid,), daemon=True) for aid in todo[i:i + 6]]
                for t in ths:
                    t.start()
                for t in ths:
                    t.join(20)
            apps, hashes = {}, {}
            for aid, (path, h, idx_entry) in want.items():
                rec = got.get(aid) or (old_apps.get(aid) if old_hash.get(path) == h else None)
                if rec:
                    rec = dict(rec)
                    for k in ("downloads", "added", "owner", "icon_small"):   # lo que solo trae la lista
                        if idx_entry.get(k) is not None:
                            rec[k] = idx_entry[k]
                    apps[aid], hashes[path] = rec, h
            try:
                os.makedirs(self.dir, exist_ok=True)
                tmp = self.state_path + ".nuevo"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump({"seq": seq, "hash": hashes, "apps": apps, "t": time.time()}, fh)
                os.replace(tmp, self.state_path)
            except OSError:
                pass
            self.apps, self.t = apps, time.time()
            return apps


PRO = Prospero(os.path.join(DATA_DIR, "prospero"))


def _pro_repo(rec):
    m = re.match(r"^https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?/?$", str(rec.get("source_repo") or ""))
    return m.group(1) if m else ""


def _pro_meta(rec):
    """Lo que añade prosperostore.net a una ficha (para instalar comprobando y avisar de versiones)."""
    sf = rec.get("safety") if isinstance(rec.get("safety"), dict) else None
    cv = str(rec.get("content_version") or "")
    return {"aid": str(rec.get("id") or rec.get("titleid") or ""), "artifact": str(rec.get("artifact_url") or ""),
            "name": str(rec.get("artifact_name") or ""), "sha256": str(rec.get("sha256") or "").lower(),
            "size": rec.get("size") if isinstance(rec.get("size"), int) else None,
            "cv": cv if PRO_CV_RX.match(cv) else "", "format": str(rec.get("format") or ""),
            "notes": str(rec.get("release_notes") or "")[:4000], "notes_cut": bool(rec.get("release_notes_truncated")),
            "release_url": str(rec.get("release_url") or ""), "page": str(rec.get("page") or ""),
            "pcat": str(rec.get("category") or ""), "license": str(rec.get("license") or "")[:40],
            "downloads": rec.get("downloads") if isinstance(rec.get("downloads"), int) else None,
            "internal": bool(rec.get("internalOnly")),
            "safety": {"sandbox": sf.get("sandbox"), "network": sf.get("network"), "build": sf.get("build"),
                       "unapproved": sf.get("helpers_unapproved") or 0} if sf else None}


def _pro_item(rec):
    """Ficha de Descubrir (como las de RecompStore) para algo que solo está en prosperostore.net."""
    tid = str(rec.get("titleid") or "")
    desc = str(rec.get("description") or "")
    url = lambda u: u if re.match(r"^https://", str(u or "")) else ""
    return {"id": tid, "name": str(rec.get("name") or tid)[:120], "author": str(rec.get("author") or "")[:80],
            "cat": PRO_CAT.get(str(rec.get("category") or ""), "apps" if rec.get("kind") == "app" else "games"),
            "blurb": desc[:300], "desc": desc[:2500] if len(desc) > 300 else "", "needs": "",
            "version": str(rec.get("version") or "")[:30], "when": str(rec.get("released") or "")[:25],
            "repo": _pro_repo(rec), "icon": url(rec.get("icon") or rec.get("icon_small") or rec.get("icon_url")),
            "hero": "", "tags": [t for t in (str(rec.get("category") or ""),) if t], "requires": [], "soon": False,
            "news": "", "shots": [], "video": "", "pop": rec.get("downloads") if isinstance(rec.get("downloads"), int) else 0,
            "added": str(rec.get("added") or "")[:25], "src": "prospero"}


def pro_merge(items, pro):
    """Junta las fichas de RecompStore con prosperostore.net: lo que está en los dos se queda con la de RecompStore
    (sus imágenes y textos) y gana la huella y la versión exacta; lo que solo está en prosperostore.net se añade si
    pasa los mismos filtros que el resto (código publicado en GitHub, nada de la lista de descartes)."""
    by_tid, by_repo = {}, {}
    for x in items:
        if re.match(r"^[A-Z]{4}\d{5}$", x.get("id") or ""):
            by_tid.setdefault(x["id"], x)
        if x.get("repo"):
            by_repo.setdefault(x["repo"].lower(), x)
    out = list(items)
    for aid, rec in sorted(pro.items()):
        repo = _pro_repo(rec)
        tid = str(rec.get("titleid") or "")
        mine = (by_repo.get(repo.lower()) if repo else None) or by_tid.get(tid)
        if mine is not None:
            if mine.get("pro"):
                continue                            # dos apps con el mismo Title ID: se queda la primera
            if repo and mine.get("repo") and mine["repo"].lower() != repo.lower():
                continue                            # mismo Title ID pero otro proyecto: no se mezcla
            mine["pro"] = _pro_meta(rec)
            if not mine.get("repo") and repo:
                mine["repo"] = repo
            rel = str(rec.get("released") or "")[:25]
            if mine.get("soon") and mine["pro"].get("artifact"):
                mine["soon"] = False            # RecompStore lo sigue anunciando, pero ya está publicado y se puede bajar
                mine["when"] = mine.get("when") or rel
            if rel and rel[:10] > str(mine.get("when") or "")[:10]:
                # prosperostore.net tiene una versión más nueva (o RecompStore no dice cuál): se enseña esa
                mine["when"] = rel
                if rec.get("version"):
                    mine["version"] = str(rec["version"])[:30]
            continue
        if not repo or F.scene_skip("%s %s" % (rec.get("name") or "", repo), rec.get("description")):
            continue
        it = _pro_item(rec)
        it["pro"] = _pro_meta(rec)
        it["pos"] = len(out)
        out.append(it)
        by_tid.setdefault(tid, it)
        by_repo.setdefault(repo.lower(), it)
    return out


def _cv_tuple(v):
    try:
        return tuple(int(p) for p in str(v).split(".")) if PRO_CV_RX.match(str(v)) else None
    except ValueError:
        return None


def recomp_decorate(items):
    """Con la Biblioteca: qué versión tienes de cada cosa y si hay una más nueva (por contentVersion, lo exacto).
    Y la consola de cada port, si el catálogo no la dice (también lo guardado de versiones anteriores)."""
    items = [dict(x, console=x.get("console") or _console_of(x)) for x in items]
    try:
        have = upd_items()
    except Exception:
        have = {}
    if not have:
        return items
    out = []
    for x in items:
        h = have.get((x.get("id") or "").upper())
        p = x.get("pro") or {}
        if h:
            x = dict(x, have=h.get("have") or "")
            a, b = _cv_tuple(p.get("cv")), _cv_tuple(h.get("have"))
            x["upd"] = bool(a and b and a > b)
        out.append(x)
    return out


LIB_MEDIA_RX = re.compile(r"(?i)\b(video|vídeo|music|música|media|player|reproductor|stream|iptv|tv\b|movie|film|"
                          r"youtube|kodi|plex|jellyfin|emby|vlc|spotify|twitch|netflix|radio|podcast|karaoke|"
                          r"moonlight|remote play|airplay|mirroring|photo|foto|anime|manga|comic|reader|lector)")
LIB_TOOL_RX = re.compile(r"(?i)\b(tool|herramienta|utility|utilit|manager|gestor|ftp|file|archivo|explorer|browser|"
                         r"navegador|terminal|shell|backup|monitor|launcher|lanzador|installer|instalador|store|tienda|"
                         r"editor|dumper|server|servidor|downloader|ai\b|chat|assistant)")


def lib_kind_of(x):
    """emu / media / tool para el filtro de la Biblioteca, por su categoría en Novedades y, en las apps, por lo que
    dice de sí misma. None = es un título (juego o port)."""
    cat, pcat = x.get("cat") or "", ((x.get("pro") or {}).get("pcat") or "")
    if cat == "emulators" or pcat == "emulators":
        return "emu"
    if pcat in ("video", "music", "streaming"):
        return "media"
    if pcat in ("utilities", "tools", "ai"):
        return "tool"
    if cat in ("apps", "tools"):
        text = " ".join(str(x.get(k) or "") for k in ("name", "blurb", "tags"))
        if LIB_MEDIA_RX.search(text):
            return "media"
        return "tool"
    return None


def recomp_seen():
    try:
        with open(RECOMP_FILE, encoding="utf-8") as fh:
            d = json.load(fh)
        d["unseen"] = []
        with open(RECOMP_FILE, "w", encoding="utf-8") as fh:
            json.dump(d, fh)
    except Exception:
        pass
    with LOCK:
        for it in RECOMP["items"]:
            it["new"] = False


# ---------------------------------------------------------------------------
# «Descubrir» en la ficha de cada titulo: resumen de Wikipedia (sin cuentas ni claves) y enlaces de busqueda
# ---------------------------------------------------------------------------

WIKI = {}
WIKI_API = os.environ.get("PS5D_WIKI") or "https://%s.wikipedia.org"


def wiki_summary(title, lang):
    title = re.sub(r"[™®©]", "", str(title or "")).strip()[:120]
    lang = "en" if lang == "en" else "es"
    if not title:
        return {}
    k = (title.lower(), lang)
    if k in WIKI and time.time() - WIKI[k]["t"] < 7 * 86400:
        return WIKI[k]["v"]
    base = WIKI_API % lang if "%s" in WIKI_API else WIKI_API
    out = {}
    try:
        q = urllib.parse.urlencode({"action": "query", "list": "search", "srsearch": title + " videojuego"
                                    if lang == "es" else title + " video game", "srlimit": 3, "format": "json"})
        req = urllib.request.Request(base + "/w/api.php?" + q, headers={"User-Agent": "PS5Directo/%s (desktop app)" % VERSION})
        with urllib.request.urlopen(req, timeout=10) as r:
            hits = (json.load(r).get("query") or {}).get("search") or []
        words = set(re.findall(r"\w{3,}", title.lower()))
        hit = next((h for h in hits if words and len(words & set(re.findall(r"\w{3,}", h["title"].lower()))) >= max(1, len(words) // 2)), None)
        if hit:
            req = urllib.request.Request(base + "/api/rest_v1/page/summary/" + urllib.parse.quote(hit["title"].replace(" ", "_")),
                                         headers={"User-Agent": "PS5Directo/%s (desktop app)" % VERSION})
            with urllib.request.urlopen(req, timeout=10) as r:
                j = json.load(r)
            out = {"title": j.get("title") or hit["title"], "text": (j.get("extract") or "")[:1200],
                   "url": ((j.get("content_urls") or {}).get("desktop") or {}).get("page") or "",
                   "img": ((j.get("thumbnail") or {}).get("source") or ""), "lang": lang}
    except Exception as e:
        out = {"error": conn_error_text(e)}
    WIKI[k] = {"t": time.time(), "v": out}
    return out


CREDITS_CORE = [
    ("Lucide", "lucide-icons/lucide", "Los iconos de la interfaz (licencia ISC, © Lucide Contributors)"),
    ("ftpsrv", "ps5-payload-dev/ftpsrv", "Servidor FTP de la consola"),
    ("elfldr", "ps5-payload-dev/elfldr", "Cargador de payloads (puerto 9021)"),
    ("Payload Manager", "itsPLK/ps5-payload-manager", "Carga automática de payloads"),
    ("ShadowMountPlus", "drakmor/ShadowMountPlus", "Monta las imágenes .exfat y .ffpkg"),
    ("PS5 Payload SDK", "ps5-payload-dev/sdk", "Herramientas con las que se hacen los payloads"),
    ("rclone", "rclone/rclone", "Mis almacenamientos (nubes)"),
    ("Bazzite (press kit)", "ublue-os/bazzite", "Logo e imagen de la tarjeta de Bazzite Deck en Descubrir"),
    ("7-Zip", "ip7z/7zip", "Descomprimir en el PC"),
    ("aria2", "aria2/aria2", "Torrents"),
    ("FFmpeg", "FFmpeg/FFmpeg", "Convertir vídeos de las capturas"),
    ("python-build-standalone", "astral-sh/python-build-standalone", "El Python que va dentro de la app"),
    ("Game Library Renamer", "pristmc-code/game-library-renamer", "La idea de «Ordenar nombres»"),
]


def credits_list():
    """Proyectos libres que usa o recomienda PS5 Directo, con su autor (para la ventana «Créditos»)."""
    seen, out = set(), []
    def add(name, repo, what, kind):
        if repo and repo.lower() not in seen:
            seen.add(repo.lower())
            out.append({"name": name, "repo": repo, "author": repo.split("/")[0], "what": what, "kind": kind})
    for n, r, w in CREDITS_CORE:
        add(n, r, w, "core")
    for x in F.EXTRA_PAYLOADS:
        add(x["name"], x.get("repo"), x.get("what", ""), "payload")
    add("BFpilot", "ItsBlurf/BFpilot", "Explorador rápido, descomprimir en la consola", "payload")
    add("PS5 Dump Forge", F.FORGE_REPO, "Convertir a .exfat y .ffpkg", "core")
    for x in F.CATALOG:
        add(x["name"], x.get("repo"), x.get("what", ""), x.get("group", "app"))
    return out


def extra_api(h, p, b):
    """Rutas de la 1.20. Devuelve el dict de respuesta o None si no es suya."""
    try:
        if p == "/api/credits":
            return {"ok": True, "items": credits_list()}
        if p == "/api/bug/list":
            with AUTOBUG_LOCK:
                items = [dict(x) for x in AUTOBUG["items"]]
                if b.get("seen"):
                    for x in AUTOBUG["items"]:
                        x["seen"] = True
            return {"ok": True, "items": items, "os": bug_os_label(), "platform": sys.platform,
                    "testing": sys.platform != "nt" and os.name != "nt"}
        if p == "/api/bug/js":
            bug_record("interfaz: %s" % str(b.get("src") or "")[-80:], None,
                       "%s\n%s" % (str(b.get("msg") or "")[:500], str(b.get("stack") or "")[:3000]), js=True)
            with AUTOBUG_LOCK:
                if AUTOBUG["items"] and AUTOBUG["items"][0]["js"]:
                    AUTOBUG["items"][0]["msg"] = _scrub(str(b.get("msg") or "Error en la interfaz"))[:400]
            return {"ok": True}
        if p == "/api/guard":
            if "on" in b or "auto" in b:
                with LOCK:
                    if "on" in b:
                        SETTINGS["fw_guard"] = bool(b.get("on"))
                    if "auto" in b:
                        SETTINGS["fw_guard_auto"] = bool(b.get("auto"))
                save_settings()
            if b.get("hosts") in ("block", "unblock"):
                return dict(ok=True, **guard_hosts(b["hosts"] == "block"))
            if b.get("check") or b.get("remove"):
                return dict(ok=True, **guard_check(remove=bool(b.get("remove"))))
            return dict(ok=True, **guard_state())
        if p == "/api/youtube":
            if b.get("block") or b.get("undo"):
                return dict(ok=True, **yt_block(undo=bool(b.get("undo"))))
            return dict(ok=True, **yt_state())
        if p == "/api/alembic":
            cfg = cfg_snapshot()
            run = False
            try:
                _alembic("GET", "/api/info", timeout=3)
                run = True
            except Exception:
                pass
            ip = cfg.get("ps5_ip") or ""
            pm = bool(ip) and not run and _port_open(ip, F.PLDMGR_PORT, 1.2)
            elf = bool(ip) and not run and _port_open(ip, cfg.get("elf_port") or 9021, 1.2)
            return {"ok": True, "running": run, "can_load": run or pm or elf}
        if p == "/api/recomp":
            if b.get("seen"):
                recomp_seen()
                return {"ok": True}
            # las cuatro fuentes a la vez (antes una detrás de otra: si una tardaba, la pestaña esperaba la suma)
            ths = [threading.Thread(target=f, daemon=True) for f in (covers_fix, featured, escena)]
            for t in ths:
                t.start()
            recomp_fetch(force=bool(b.get("refresh")))
            # si ya hay algo que enseñar, no se hace esperar a la pestaña: lo nuevo se usa la próxima vez
            end = time.time() + (1.5 if COVERS.get("d") and FEAT.get("d") and not b.get("refresh") else 12)
            for t in ths:
                t.join(max(0.0, end - time.time()))
            slow = [t.is_alive() for t in ths]          # la que siga tardando: lo que ya había, y se usa en la próxima
            fix = COVERS["d"] if slow[0] else covers_fix()
            with LOCK:
                its, err, upd = RECOMP["items"], RECOMP["error"], RECOMP["updated"]
                ok_t = RECOMP.get("ok_t") or 0
                rerr, pro_n = RECOMP.get("recomp_error") or "", RECOMP.get("pro_n") or 0
            its = recomp_decorate(its)
            pro_n = pro_n or sum(1 for x in its if x.get("pro"))
            return {"ok": True, "items": its, "recomp_error": rerr, "pro_n": pro_n, "covers": fix, "error": err, "updated": upd, "ok_t": ok_t,
                    "source": "recompstore.com", "feat": FEAT["d"] if slow[1] else featured(),
                    "scene": ESC["d"] if slow[2] else escena(), "hot": ESC["hot"], "pop": ESC["pop"],
                    "rel": {k: v[1] for k, v in ESC["rel"].items()}, "scene_more": bool(ESC.get("busy"))}
        if p == "/api/wiki":
            return dict(ok=True, **wiki_summary(b.get("title"), b.get("lang")))
        if p == "/api/pld/updates":
            if b.get("update"):
                return dict(ok=True, **pld_update(str(b.get("update")), bool(b.get("confirm"))))
            if b.get("check") or b.get("refresh"):
                return dict(ok=True, **pld_check(refresh=bool(b.get("refresh"))))
            return dict(ok=True, **pld_state())
        if p == "/api/crash/last":
            with LOCK:
                return {"ok": True, "items": list(CRASH["last"])}
        if p == "/api/payload/list":
            with LOCK:
                port = SETTINGS.get("elf_port") or 9021
            return {"ok": True, "items": payload_list(), "elf_port": port}
        if p == "/api/payload/send":
            return dict(ok=True, **payload_send(pid=str(b.get("id") or ""), force=bool(b.get("force"))))
        if p == "/api/payload/file":
            return dict(ok=True, **payload_send(path=str(b.get("path") or ""), force=bool(b.get("force")),
                                                confirm=bool(b.get("confirm")),
                                                mode=b.get("mode") if b.get("mode") in ("run", "keep", "auto") else "run"))
        if p == "/api/payload/data":
            # el .elf elegido en el navegador (sin la ventana de Windows, que a veces sale detrás y no se ve)
            import base64
            name = os.path.basename(str(b.get("name") or "payload.elf")) or "payload.elf"
            if not name.lower().endswith((".elf", ".bin")):
                raise E.PipeError("Tiene que ser un .elf o un .bin")
            data = base64.b64decode(str(b.get("b64") or ""))
            if not data:
                raise E.PipeError("El archivo está vacío")
            d = os.path.join(DATA_DIR, "payload_tmp")
            os.makedirs(d, exist_ok=True)
            fp = os.path.join(d, name)
            with open(fp, "wb") as fh:
                fh.write(data)
            mode = b.get("mode") if b.get("mode") in ("run", "keep", "auto") else "run"
            return dict(ok=True, sha256=hashlib.sha256(data).hexdigest(),
                        **payload_send(path=fp, force=bool(b.get("force")), confirm=bool(b.get("confirm")), mode=mode))
        if p == "/api/console/status":
            return dict(ok=True, **console_status())
        if p == "/api/console/fix":
            return dict(ok=True, **console_fix(str(b.get("id") or ""), str(b.get("action") or "start"),
                                               force=bool(b.get("force"))))
        if p == "/api/library/scan":
            library_start(bool(b.get("refresh")))
            return {"ok": True}
        if p == "/api/library/state":
            with LOCK:
                return {"ok": True, "lib": dict(LIB)}
        if p == "/api/library/cancel":
            LIB_CANCEL.set()
            return {"ok": True}
        if p == "/api/diag":
            cfg = cfg_snapshot()
            with LOCK:
                active = sum(1 for j in JOBS if j["status"] in ("comprobando", "enviando", "convirtiendo"))
            return {"ok": True, "items": F.diagnose(cfg.get("ps5_ip"), cfg, SPEEDTEST.get("result"), active)}
        if p == "/api/schedule":
            return dict(ok=True, **sched_set(b))
        if p == "/api/lan":
            if "enable" in b:
                with LOCK:
                    SETTINGS["lan_access"] = bool(b.get("enable"))
                    if b.get("regen"):
                        SETTINGS["lan_token"] = secrets.token_urlsafe(16)
                        LAN_DEVICES.clear()      # los que tenian el codigo viejo ya no entran
                save_settings()
                if b.get("enable"):
                    if b.get("regen"):
                        lan_stop()
                    lan_start()
                else:
                    lan_stop()
            return dict(ok=True, **lan_info())
        if p == "/api/title/launch":
            return dict(ok=True, **title_launch(str(b.get("tid") or "")))
        if p == "/api/title/uninstall/check":
            return dict(ok=True, **title_uninstall_check())
        if p == "/api/title/uninstall":
            return dict(ok=True, **title_uninstall(str(b.get("tid") or "")))
        if p == "/api/pkg/install":
            return dict(ok=True, **pkg_install(str(b.get("path") or ""), bool(b.get("overwrite"))))
        if p == "/api/pkg/state":
            return dict(ok=True, **pkg_state())
        if p == "/api/emu/info":
            return dict(ok=True, **emu_info(str(b.get("id") or "")))
        if p == "/api/console/webs":
            return dict(ok=True, **console_webs())
        if p == "/api/emu/check":
            return dict(ok=True, **emu_check(str(b.get("id") or ""), str(b.get("what") or ""),
                                             [str(x) for x in (b.get("paths") or [])][:500]))
        if p == "/api/emu/guess":
            return dict(ok=True, **emu_guess([str(x) for x in (b.get("paths") or [])][:500]))
        if p == "/api/emu/mine":
            return dict(ok=True, **emu_mine(bool(b.get("force"))))
        if p == "/api/inst/check":
            return dict(ok=True, **inst_check(str(b.get("id") or "")))
        if p == "/api/inst/state":
            return dict(ok=True, **inst_state(str(b.get("id") or ""), str(b.get("job") or "")))
        if p == "/api/emu/read":
            return dict(ok=True, **emu_read(str(b.get("id") or ""), str(b.get("path") or "")))
        if p == "/api/emu/write":
            return dict(ok=True, **emu_write(str(b.get("id") or ""), str(b.get("path") or ""), b.get("text") or ""))
        if p == "/api/emu/put":
            return dict(ok=True, **emu_put(str(b.get("id") or ""), str(b.get("what") or ""),
                                           [str(x) for x in (b.get("paths") or [])][:500]))
        if p == "/api/cloud/state":
            return dict(ok=True, **cloud_state())
        if p == "/api/cloud/install":
            cloud_install()
            return {"ok": True}
        if p == "/api/cloud/add":
            cloud_add(str(b.get("name") or ""), str(b.get("type") or ""), b.get("fields") or {})
            return {"ok": True}
        if p == "/api/cloud/manual":
            exe = cloud_exe()
            if not exe:
                raise E.PipeError("Primero instala rclone")
            if not F.open_terminal([exe, "config"]):
                raise E.PipeError("No pude abrir una terminal. Abre una y escribe: %s config" % exe)
            return {"ok": True}
        if p == "/api/cloud/remove":
            F.rclone_run(cloud_exe(), ["config", "delete", _remote_ok(str(b.get("name") or ""))], 30)
            return {"ok": True}
        if p == "/api/cloud/ls":
            return dict(ok=True, **cloud_ls(str(b.get("remote") or ""), str(b.get("path") or "")))
        if p == "/api/cloud/send":
            items = [x for x in (b.get("items") or []) if isinstance(x, dict) and x.get("path")][:500]
            return dict(ok=True, **cloud_send(str(b.get("remote") or ""), items, "pc" if b.get("to") == "pc" else "ps5"))
        if p == "/api/upd/state":
            if b.get("check"):
                upd_check(bool(b.get("force")))
            if b.get("cancel"):
                UPD_CANCEL.set()
            return dict(ok=True, **upd_state())
        if p == "/api/sys/state":
            return dict(ok=True, **sys_state())
        if p == "/api/shots/send":
            if "cfg" in b:
                c = b.get("cfg") or {}
                with LOCK:
                    for k in ("shots_send", "shots_tg_chat"):
                        if k in c:
                            SETTINGS[k] = str(c[k] or "").strip()
                    for k in ("shots_tg_token", "shots_dc_hook"):
                        if c.get(k) and c[k] != "••••":
                            SETTINGS[k] = str(c[k]).strip()
                        elif k in c and not c[k]:
                            SETTINGS[k] = ""
                    if isinstance(c.get("route"), dict):
                        SETTINGS["shots_route"] = {str(t).upper(): str(v) for t, v in c["route"].items()
                                                   if re.match(r"^[A-Za-z]{4}\d{5}$", str(t)) and v in ("tg", "dc", "both", "none")}
                save_settings()
            if b.get("test"):
                d = str(b.get("test"))
                cfg = cfg_snapshot()
                try:
                    if d == "tg":
                        tok, chat = cfg.get("shots_tg_token") or "", cfg.get("shots_tg_chat") or ""
                        req = urllib.request.Request("%s/bot%s/sendMessage" % (TG_API, tok),
                                                     data=json.dumps({"chat_id": chat, "text": "PS5 Directo: prueba ✔"}).encode(),
                                                     headers={"Content-Type": "application/json"}, method="POST")
                        urllib.request.urlopen(req, timeout=20).read()
                    else:
                        req = urllib.request.Request(cfg.get("shots_dc_hook") or "", method="POST",
                                                     data=json.dumps({"content": "PS5 Directo: prueba ✔"}).encode(),
                                                     headers={"Content-Type": "application/json", "User-Agent": "PS5Directo"})
                        urllib.request.urlopen(req, timeout=20).read()
                except urllib.error.HTTPError as e:
                    raise E.PipeError("No ha funcionado (HTTP %s). Revisa el bot, el chat o el webhook." % e.code)
                except Exception as e:
                    raise E.PipeError("No ha funcionado: %s" % e)
            if b.get("retry"):
                with SENT_LOCK:
                    try:
                        lst = json.load(open(SENT_FILE, encoding="utf-8"))
                    except Exception:
                        lst = []
                it = next((x for x in lst if x["file"] == b["retry"].get("file") and x["dest"] == b["retry"].get("dest")), None)
                if it and os.path.isfile(it["file"]):
                    def again(it=it):
                        e2 = dict(it, t=time.time(), ok=False, err="")
                        try:
                            send_capture(it["file"], it["dest"], it.get("title") or "", it.get("when") or "")
                            e2["ok"] = True
                        except Exception as e:
                            e2["err"] = str(e)[:300]
                        _sent_log(e2)
                    threading.Thread(target=again, daemon=True).start()
                    time.sleep(0.3)
            if b.get("paths"):
                items = {x["path"]: x for x in media_list()}
                dests = [b.get("dest")] if b.get("dest") in ("tg", "dc") else ["tg"]

                def manual(paths=list(b["paths"])[:50], dests=dests):
                    for rp in paths:
                        it = items.get(rp)
                        if not it:
                            continue
                        local, _ = media_cached(rp)
                        for d in dests:
                            e2 = {"t": time.time(), "file": local, "dest": d, "title": it.get("app") or it.get("tid") or "",
                                  "when": it.get("when") or "", "ok": False, "err": ""}
                            try:
                                send_capture(local, d, e2["title"], e2["when"])
                                e2["ok"] = True
                            except Exception as e:
                                e2["err"] = str(e)[:300]
                            _sent_log(e2)
                threading.Thread(target=manual, daemon=True).start()
            cfg = cfg_snapshot()
            try:
                hist = json.load(open(SENT_FILE, encoding="utf-8"))
            except Exception:
                hist = []
            return {"ok": True, "send": cfg.get("shots_send") or "", "tg_chat": cfg.get("shots_tg_chat") or "",
                    "tg_token": bool(cfg.get("shots_tg_token")), "dc_hook": bool(cfg.get("shots_dc_hook")),
                    "route": cfg.get("shots_route") or {},
                    "history": [dict(x, name=os.path.basename(x["file"])) for x in reversed(hist[-40:])]}
        if p == "/api/shots/auto":
            if "on" in b:
                with LOCK:
                    SETTINGS["shots_auto"] = bool(b.get("on"))
                save_settings()
                if b.get("on"):
                    threading.Thread(target=shots_sync, kwargs={"baseline": not b.get("old")}, daemon=True).start()
            if b.get("now"):
                threading.Thread(target=shots_sync, kwargs={"all_old": bool(b.get("old"))}, daemon=True).start()
                time.sleep(0.2)
            with LOCK:
                on = bool(SETTINGS.get("shots_auto"))
            return dict(ok=True, on=on, dir="" if h.lan else MEDIA_CONV_DIR(), **SHOTS)
        if p == "/api/lan/hits":
            with LOCK:
                devs = sorted(LAN_DEVICES.values(), key=lambda d: d["last"], reverse=True)
                return {"ok": True, "hits": list(LAN_HITS[-12:]),
                        "devices": [dict(d, ago=int(time.time() - d["last"])) for d in devs[:12]]}
        if p == "/api/lan/firewall":
            with LOCK:
                port = int(SETTINGS.get("lan_port") or 8780)
            if b.get("allow"):
                F.firewall_allow(port, unblock=bool(b.get("unblock")))
            elif b.get("remove"):
                F.firewall_remove()
            return dict(ok=True, **F.firewall_status(port))
        if p == "/api/pcspace":
            import shutil
            path = pc_temp_root(cfg_snapshot())
            probe = path
            while probe and not os.path.isdir(probe):
                parent = os.path.dirname(probe)
                if parent == probe:
                    break
                probe = parent
            try:
                free = shutil.disk_usage(probe or path).free
            except OSError:
                free = None
            return {"ok": True, "path": "" if h.lan else path, "free": free}
        if p == "/api/forge/status":
            exe = F.find_forge(cfg_snapshot().get("forge_path"), DATA_DIR)
            return {"ok": True, "path": exe or "", "found": bool(exe)}
        if p == "/api/forge/download":
            with LOCK:
                SETTINGS["forge_consent"] = True        # lo ha pedido a mano: eso es el permiso
            save_settings()
            exe, tag = F.download_forge(DATA_DIR, log=print)
            return {"ok": True, "path": exe, "tag": tag}
        if p == "/api/archive/list":
            path = str(b.get("path") or "").strip().strip('"')
            if not os.path.isfile(path):
                raise E.PipeError("No encuentro ese archivo en tu PC")
            exe = E.find_7z(cfg_snapshot().get("sevenzip_path"))
            if not exe:
                raise E.PipeError("Para ver qué hay dentro hace falta 7-Zip (7-zip.org)")
            pw = str(b.get("password") or "") or None
            try:
                entries, _ = E.list_7z(exe, path, pw)
            except E.PipeError as e:
                if E._pw_error(str(e)) and not pw:
                    return {"ok": True, "need_password": True, "entries": []}
                raise
            if E.needs_password(entries) and not pw:
                return {"ok": True, "need_password": True, "entries": [x for x in entries][:5000]}
            return {"ok": True, "entries": entries[:20000]}
        if p == "/api/calibrate":
            url = str(b.get("url") or "").strip()
            if not re.match(r"^https?://", url):
                raise E.PipeError("Hace falta un enlace de descarga (http o https) para medir")
            with LOCK:
                if CAL["running"]:
                    return {"ok": True}
                CAL["running"] = True
            threading.Thread(target=calibrate, args=(url,), daemon=True).start()
            return {"ok": True}
        if p == "/api/calibrate/state":
            with LOCK:
                return dict(ok=True, **CAL)
        if p == "/api/pcinfo":
            ip = (h.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            if not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", ip) or ip.startswith("127."):
                ip = (_local_ipv4s() or [""])[0]
            mac = F.mac_for_ip(ip) if ip else ""
            return {"ok": True, "ip": ip, "mac": mac, "bcast": ip.rsplit(".", 1)[0] + ".255" if ip else ""}
        if p == "/api/rec/list":
            preview = b.get("preview") is True
            cfg = cfg_snapshot()
            r = _shared(("rec", preview, cfg.get("ps5_ip"), cfg.get("ftp_port")), rec_list, preview)
            if not preview:
                art_warm(r)
            return dict(ok=True, **r)
        if p == "/api/md/tr":
            to = b.get("to") if b.get("to") in ("es", "en") else "es"
            return dict(ok=True, items=[_md_translate(str(x or "")[:8000], to) for x in (b.get("texts") or [])[:8]])
        if p == "/api/gh/notes":
            return dict(ok=True, **gh_notes(str(b.get("repo") or ""), str(b.get("have") or ""),
                                            str(b.get("to") or "") if b.get("to") in ("es", "en") else ""))
        if p == "/api/rp/state":
            return dict(ok=True, **rp_state())
        if p == "/api/rp/play":
            if b.get("nick") is not None:
                with LOCK:
                    SETTINGS["rp_nick"] = str(b.get("nick") or "").strip()[:80]
                save_settings()
            return dict(ok=True, **rp_play(bool(b.get("open")), bool(b.get("full")), bool(b.get("ds"))))
        if p == "/api/rp/path":
            pth = pick_paths("files", "Dónde está chiaki-ng (chiaki.exe, la .app o la AppImage)")
            if pth:
                f = pth[0]
                if f.endswith(".app") and os.path.isdir(f):
                    import glob
                    f = (glob.glob(os.path.join(f, "Contents", "MacOS", "*")) or [f])[0]
                with LOCK:
                    SETTINGS["chiaki_path"] = f
                save_settings()
            return dict(ok=True, **rp_state())
        if p == "/api/tr":
            return {"ok": True, "out": tr_texts([str(x) for x in (b.get("texts") or [])][:80], str(b.get("to") or "es"))}
        if p == "/api/recomp/install":
            return dict(ok=True, **recomp_install(str(b.get("id") or ""), str(b.get("elf") or "")))
        if p == "/api/patches/index":
            return {"ok": True, "idx": patches_index()}
        if p == "/api/patches/sync":
            return dict(ok=True, **patches_sync())
        if p == "/api/os/check":
            return dict(ok=True, **os_check())
        if p == "/api/os/image":
            return dict(ok=True, **os_image(str(b.get("id") or "")))
        if p == "/api/rec/source":
            return dict(ok=True, **rec_source(str(b.get("id") or ""), str(b.get("repo") or "")))
        if p == "/api/rec/kinds":
            # Title ID -> categoria de «Descubrir», sin red: para el filtro de tipo de la biblioteca
            kinds, art, names = {}, {}, {}
            # 1) los catálogos de Novedades (RecompStore y prosperostore.net), que traen el Title ID y su categoría
            try:
                recomp_fetch()
            except Exception:
                pass
            with LOCK:
                news = list(RECOMP["items"])
            for x in news:
                tid = (x.get("id") or "").upper()
                if re.match(r"^[A-Z]{4}\d{5}$", tid):
                    k = lib_kind_of(x)
                    names[tid] = x.get("name") or ""
                    if k:
                        kinds[tid] = k
            # 2) el catálogo de Descubrir, que manda (está revisado a mano)
            for c in F.CATALOG:
                if c["kind"] == "app":
                    ic = (F.CATALOG_ART.get(c["id"]) or {}).get("icon") or ""
                    g = {"rp": "media", "os": "tool"}.get(c.get("group"), c.get("group") or "tool")
                    if c["id"] in ("doom",):        # en Descubrir va con lo multimedia, pero es un juego
                        g = "title"
                    for t in [c["tid"]] + list(c.get("also") or []):
                        names[t.upper()] = c.get("name") or ""
                        if g in ("emu", "media", "tool"):
                            kinds[t.upper()] = g
                        else:
                            kinds.pop(t.upper(), None)
                        if ic:
                            art[t.upper()] = ic
            return {"ok": True, "kinds": kinds, "art": art, "names": names}
        if p == "/api/rec/mine/add":
            return dict(ok=True, **mine_add(str(b.get("repo") or ""), b.get("show") if "show" in b else None,
                                            bool(b.get("force"))))
        if p == "/api/rec/mine/show":
            return dict(ok=True, **mine_show(str(b.get("id") or ""), str(b.get("show") or "")))
        if p == "/api/rec/mine/search":
            return dict(ok=True, **mine_search(str(b.get("q") or "")))
        if p == "/api/rec/mine/del":
            return dict(ok=True, **mine_del(str(b.get("id") or "")))
        if p == "/api/rec/install":
            return dict(ok=True, **rec_install(str(b.get("id") or ""), bool(b.get("update"))))
        if p == "/api/col/reveal":
            path = str(b.get("path") or "")
            with LOCK:
                known = {x.get("path") for x in (COL.get("items") or [])}
            if path not in known or not os.path.exists(path):
                raise E.PipeError("Ya no está en tu PC (¿lo has movido o borrado?)")
            F.reveal_path(path)
            return {"ok": True}
        if p == "/api/extra_payload":
            if b.get("mode") in ("keep", "auto", "noauto"):
                return dict(ok=True, **extra_payload_keep(str(b.get("id") or ""), b["mode"], confirm=bool(b.get("confirm"))))
            return dict(ok=True, **extra_payload(str(b.get("id") or ""), "send" if b.get("send") else "status"))
        if p == "/api/forge/info":
            if b.get("check"):
                forge_news(force=True)
            return forge_info()
        if p == "/api/forge/update":
            with LOCK:
                if FORGE_UPD["busy"]:
                    return {"ok": True, "busy": True}
                FORGE_UPD["busy"] = True
            threading.Thread(target=forge_update_run, daemon=True).start()
            return {"ok": True}
        r = pls_api(p, b) or (setup_api(p, b) if p.startswith("/api/setup/") else None) or \
            (nanodns_api(p, b) if p.startswith("/api/nanodns/") else None)
        if r is not None:
            return r
    except PS.NeedsConfirm as e:
        return {"ok": False, "error": str(e), "needs_confirm": True, "cls": e.c}
    except PS.UnknownLaunch as e:
        return {"ok": False, "error": str(e), "unknown_launch": True}
    except PS.SameBoot as e:
        return {"ok": False, "error": str(e), "already_running": True, "same_boot": True}
    except AlreadyRunning as e:
        return {"ok": False, "error": str(e), "already_running": True}
    except PS.SafeError as e:
        return {"ok": False, "error": str(e)}
    except E.PipeError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:
        if not isinstance(e, (OSError, EOFError) + ftplib.all_errors):
            traceback.print_exc()
        return {"ok": False, "error": conn_error_text(e)}     # nunca «[Errno 10064]» ni «[WinError 10054]» en bruto
    return None


SKIP_DIRS = {"windows", "program files", "program files (x86)", "programdata", "appdata",
             "$recycle.bin", "system volume information", "node_modules", ".git",
             "msocache", "recovery", "$windows.~bt", "$windows.~ws", "perflogs"}


def _search_roots():
    home = os.path.expanduser("~")
    roots = []
    for sub in ("Downloads", "Descargas", "Desktop", "Escritorio", "Documents",
                "Documentos", "Videos", "Vídeos", ""):
        d = os.path.join(home, sub) if sub else home
        if os.path.isdir(d) and d not in roots:
            roots.append(d)
    if os.name == "nt":
        import string
        for letter in string.ascii_uppercase:
            d = letter + ":\\"
            if os.path.isdir(d):
                roots.append(d)
    else:
        roots.append("/")
    return roots


def locate_files(files, budget=12.0, max_depth=6):
    """Busca en el PC archivos por nombre y tamano (los que se sueltan en el navegador)."""
    want = {}
    for f in files:
        try:
            want.setdefault(str(f["name"]).lower(), []).append(int(f["size"]))
        except Exception:
            pass
    found = {}
    t0 = time.time()
    seen = set()
    for root in _search_roots():
        stack = [(root, 0)]
        while stack and len(found) < len(want):
            if time.time() - t0 > budget:
                return found
            path, depth = stack.pop()
            key = os.path.normcase(path)
            if key in seen:
                continue
            seen.add(key)
            try:
                with os.scandir(path) as it:
                    entries = list(it)
            except OSError:
                continue
            if True:
                for e in entries:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            n = e.name.lower()
                            if depth < max_depth and n not in SKIP_DIRS and not n.startswith("."):
                                stack.append((e.path, depth + 1))
                        elif e.name.lower() in want and e.name not in found:
                            if e.stat().st_size in want[e.name.lower()]:
                                found[e.name] = e.path
                    except OSError:
                        pass
        if len(found) >= len(want):
            break
    return found


PRUEBA_HTML = """<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>
<title>PS5 Directo - prueba</title>
<body style='font:18px system-ui,sans-serif;background:#0e1116;color:#e6edf3;padding:24px;margin:0'>
<h2 style='color:#4ade80;margin-top:0'>&#10004; El móvil llega a PS5 Directo</h2>
<p>La red y el firewall están bien.</p>
<p id=r style='color:#8b97a5'>Probando a descargar la página completa…</p>
<p style='color:#8b97a5;font-size:15px'>Your phone can reach PS5 Directo.</p>
<script>
var t=Date.now(),r=document.getElementById('r');
fetch('/?prueba='+t,{cache:'no-store'}).then(function(x){return x.text()}).then(function(s){
 var ok=s.indexOf('</html>')>0;
 r.innerHTML=ok?'&#10004; Página completa recibida ('+Math.round(s.length/1024)+' KB en '+((Date.now()-t)/1000).toFixed(1)+' s). Vuelve al PC y escanea el código grande.'
  :'&#10008; La página llegó cortada ('+Math.round(s.length/1024)+' KB). Mira en el PC: Abrir en el móvil → Prueba de conexión.';
 r.style.color=ok?'#4ade80':'#f87171';
}).catch(function(e){r.innerHTML='&#10008; No se pudo descargar la página completa: '+e;r.style.color='#f87171'});
setTimeout(function(){if(r.style.color!=='rgb(74, 222, 128)'&&r.textContent.indexOf('Probando')==0){r.innerHTML='&#9888; Lleva más de 15 s descargando la página: algo la está frenando o cortando entre el PC y el móvil.';r.style.color='#fbbf24'}},15000);
</script>"""


class LanHandler(Handler):
    lan = True
    timeout = 60         # una conexion del movil que se queda colgada no bloquea nada


_GZ = {}


def gzip_cached(body):
    """index.html pesa ~270 KB: comprimido son ~60 KB (el movil por Wi-Fi lo nota)."""
    import gzip
    import hashlib
    k = hashlib.sha1(body).digest()
    if k not in _GZ:
        if len(_GZ) > 8:
            _GZ.clear()
        _GZ[k] = gzip.compress(body, 6)
    return _GZ[k]


def _ua_name(ua):
    u = ua or ""
    if "Shortcuts" in u or "ShortcutRunner" in u or "WorkflowKit" in u:
        return "iPhone · Atajos"
    dev = ("iPhone" if "iPhone" in u else "iPad" if "iPad" in u else "Android" if "Android" in u else
           "Windows" if "Windows" in u else "Mac" if "Macintosh" in u else "Linux" if "Linux" in u else "Dispositivo")
    app = "app PS5 Directo" if "PS5Directo" in u else ("Chrome" if "Chrome/" in u and "Edg" not in u else "Edge" if "Edg" in u
                                                       else "Firefox" if "Firefox" in u else "Safari" if "Safari" in u else "")
    return dev + (" · " + app if app else "")


def lan_hit(h, code, raw, sent, err=""):
    path = urllib.parse.urlparse(h.path).path
    ip = h.client_address[0]
    if code < 400:
        with LOCK:
            d = LAN_DEVICES.setdefault(ip, {"ip": ip, "first": time.time()})
            d.update(last=time.time(), name=_ua_name(h.headers.get("User-Agent") or ""), n=d.get("n", 0) + 1)
    if path.startswith("/api/") and path not in ("/api/state",) and not err and code < 400:
        return                          # solo lo que sirve para diagnosticar
    with LOCK:
        if path == "/api/state" and LAN_HITS and LAN_HITS[-1]["path"] == path and not err:
            LAN_HITS[-1].update(t=time.strftime("%H:%M:%S"), n=LAN_HITS[-1].get("n", 1) + 1, code=code)
            return
        LAN_HITS.append({"t": time.strftime("%H:%M:%S"), "ip": h.client_address[0], "path": path, "code": code,
                         "bytes": raw, "sent": sent, "ms": int((time.time() - getattr(h, "_t0", time.time())) * 1000),
                         "err": err, "ua": (h.headers.get("User-Agent") or "")[:160]})
        del LAN_HITS[:-30]


class Server(ThreadingHTTPServer):
    """En Windows, SO_REUSEADDR deja que DOS programas escuchen en el mismo puerto y las
    peticiones se reparten al azar entre los dos ("Failed to fetch", la cola que aparece y
    desaparece). Aqui el puerto es exclusivo."""
    allow_reuse_address = os.name != "nt"
    daemon_threads = True

    def handle_error(self, request, client_address):
        """Cerrar la ventana o pasar de página corta conexiones a medias: no es un fallo y llenaba el registro."""
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


LOCK_PORT = 8776
_instance_lock = []


def take_instance_lock(wait=0.0):
    """Solo un PS5 Directo a la vez: se queda con un puerto fijo mientras funciona.
    Devuelve False si otro ya lo tiene (tras esperar hasta `wait` segundos)."""
    end = time.time() + wait
    while True:
        s = socket.socket()
        try:
            if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            s.bind(("127.0.0.1", LOCK_PORT))
            _instance_lock.append(s)
            return True
        except OSError:
            s.close()
            if time.time() >= end:
                return False
            time.sleep(0.25)


def pick_port():
    for port in (8777, 8778, 8779, 0):
        s = socket.socket()
        try:
            if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            s.bind(("127.0.0.1", port))
            p = s.getsockname()[1]
            s.close()
            return p
        except OSError:
            s.close()
    return 0


SESSION_FILE = os.path.join(DATA_DIR, "session.json")


def dropped_paths():
    """Rutas de archivos arrastrados sobre el .bat o enviados con 'Enviar a'."""
    out = []
    for a in sys.argv[1:]:
        if a.startswith("--"):
            continue
        a = a.strip().strip('"')
        if os.path.isfile(a) or os.path.isdir(a):
            out.append(os.path.abspath(a))
    return out


def running_session(full=False):
    """Devuelve (url_base, token) si ya hay un PS5 Directo funcionando
    (con full=True, (url_base, token, estado))."""
    try:
        with open(SESSION_FILE, encoding="utf-8") as f:
            ses = json.load(f)
        base = "http://127.0.0.1:%d" % int(ses["port"])
        req = urllib.request.Request(base + "/api/state", headers={"X-Token": ses["token"]})
        with urllib.request.urlopen(req, timeout=3) as r:
            st = json.load(r)
        return (base, ses["token"], st) if full else (base, ses["token"])
    except Exception:
        return None


def replace_other_version(ses):
    """Si lo que ya esta abierto es OTRA version (o la de otra carpeta, por ejemplo una copia
    vieja del escritorio) y no tiene nada en marcha, la cierra para abrir esta.
    Devuelve True si se cerro."""
    base, token, st = ses
    if st.get("version") == VERSION and st.get("home", HERE) == HERE:
        return False
    for j in st.get("jobs") or []:
        if j.get("status") not in ("hecho", "error", "cancelado", "pausado"):
            return False                      # esta trabajando: no se le corta
    try:
        req = urllib.request.Request(base + "/api/quit", data=b"{}",
                                     headers={"X-Token": token, "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()
    except Exception:
        pass
    for _ in range(40):
        time.sleep(0.25)
        if not running_session():
            print("Cerrada la version %s que seguia abierta" % st.get("version", "antigua"))
            return True
    return False


def forward_to_running(ses, paths):
    base, token = ses
    try:
        req = urllib.request.Request(base + "/api/add",
                                     data=json.dumps({"lines": "\n".join(paths)}).encode(),
                                     headers={"X-Token": token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.load(r).get("ok", False)
    except Exception:
        return False


def _find_app_browser():
    """Edge o Chrome (o Chromium/Brave), para abrir la app en su propia ventana sin pestañas."""
    import shutil
    cands = []
    if os.name == "nt":
        for env in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
            root = os.environ.get(env)
            if root:
                cands.append(os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe"))
                cands.append(os.path.join(root, "Google", "Chrome", "Application", "chrome.exe"))
    elif sys.platform == "darwin":
        for base in ("/Applications", os.path.expanduser("~/Applications")):
            for app, exe in (("Google Chrome", "Google Chrome"), ("Microsoft Edge", "Microsoft Edge"),
                             ("Brave Browser", "Brave Browser"), ("Chromium", "Chromium")):
                cands.append(os.path.join(base, app + ".app", "Contents", "MacOS", exe))
    else:
        for n in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge",
                  "microsoft-edge-stable", "brave-browser", "brave"):
            w = shutil.which(n)
            if w:
                cands.append(w)
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def ext_browsers():
    """Navegadores instalados donde se puede cargar la extension: [{id, name, exe, page}]."""
    import shutil
    out, seen = [], set()
    defs = [("chrome", "Chrome", "chrome://extensions"), ("edge", "Edge", "edge://extensions"),
            ("brave", "Brave", "brave://extensions"), ("chromium", "Chromium", "chrome://extensions")]
    for bid, name, page in defs:
        cands = []
        if os.name == "nt":
            sub = {"chrome": ("Google", "Chrome", "Application", "chrome.exe"),
                   "edge": ("Microsoft", "Edge", "Application", "msedge.exe"),
                   "brave": ("BraveSoftware", "Brave-Browser", "Application", "brave.exe")}.get(bid)
            for env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
                if sub and os.environ.get(env):
                    cands.append(os.path.join(os.environ[env], *sub))
        elif sys.platform == "darwin":
            app = {"chrome": "Google Chrome", "edge": "Microsoft Edge", "brave": "Brave Browser", "chromium": "Chromium"}[bid]
            for base in ("/Applications", os.path.expanduser("~/Applications")):
                cands.append(os.path.join(base, app + ".app", "Contents", "MacOS", app))
        else:
            names = {"chrome": ("google-chrome", "google-chrome-stable"), "edge": ("microsoft-edge", "microsoft-edge-stable"),
                     "brave": ("brave-browser", "brave"), "chromium": ("chromium", "chromium-browser")}[bid]
            cands += [shutil.which(n) for n in names if shutil.which(n)]
        exe = next((c for c in cands if c and os.path.isfile(c)), None)
        if exe and exe not in seen:
            seen.add(exe)
            out.append({"id": bid, "name": name, "exe": exe, "page": page})
    return out


def ext_open_page(bid):
    """Abre la pagina de extensiones de ese navegador (una pagina web no puede abrir chrome://, el programa si)."""
    import subprocess
    b = next((x for x in ext_browsers() if x["id"] == bid), None)
    if not b:
        raise E.PipeError("No encuentro ese navegador")
    subprocess.Popen([b["exe"], b["page"]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     **({"creationflags": 0x08000000} if os.name == "nt" else {}))
    return b["name"]


APP_USER_MODEL_ID = "PS5Directo.App"
_TITLE_RX = re.compile(r"^PS5 Directo( v[\d.]+)?$")


def _app_windows():
    """Ventanas de la interfaz (modo aplicacion de Edge/Chrome). En una pestaña normal del
    navegador el titulo lleva " - Microsoft Edge" detras, asi que no se confunden."""
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.windll.user32
    found = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        try:
            if not u32.IsWindowVisible(hwnd):
                return True
            cls = ctypes.create_unicode_buffer(64)
            u32.GetClassNameW(hwnd, cls, 64)
            if cls.value != "Chrome_WidgetWin_1":
                return True
            buf = ctypes.create_unicode_buffer(256)
            u32.GetWindowTextW(hwnd, buf, 256)
            if _TITLE_RX.match(buf.value.strip()):
                found.append(hwnd)
        except Exception:
            pass
        return True
    u32.EnumWindows(proto(cb), 0)
    return found


def _set_window_identity(hwnd):
    """Le dice a Windows que esa ventana es "PS5 Directo" y no Edge: icono propio en la
    barra de tareas, y al anclarla se ancla PS5 Directo (con su icono y su acceso)."""
    import ctypes
    import uuid
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort), ("d3", ctypes.c_ushort),
                    ("d4", ctypes.c_ubyte * 8)]

    def guid(s):
        b = uuid.UUID(s).bytes_le
        g = GUID()
        ctypes.memmove(ctypes.byref(g), b, 16)
        return g

    class PROPERTYKEY(ctypes.Structure):
        _fields_ = [("fmtid", GUID), ("pid", ctypes.c_ulong)]

    class PROPVARIANT(ctypes.Structure):
        _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort),
                    ("r3", ctypes.c_ushort), ("p", ctypes.c_void_p), ("p2", ctypes.c_void_p)]

    fmt = "9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"   # PKEY_AppUserModel_*
    vbs = os.path.join(HERE, "PS5 Directo.vbs")
    wscript = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32", "wscript.exe")
    props = []
    if os.path.isfile(vbs):
        props += [(2, '"%s" "%s"' % (wscript, vbs)),                       # RelaunchCommand
                  (3, os.path.join(HERE, "web", "ps5directo.ico")),           # RelaunchIconResource
                  (4, "PS5 Directo")]                                         # RelaunchDisplayName
    props.append((5, APP_USER_MODEL_ID))                                      # ID (el ultimo)

    shell32 = ctypes.windll.shell32
    shell32.SHGetPropertyStoreForWindow.argtypes = [wintypes.HWND, ctypes.POINTER(GUID),
                                                    ctypes.POINTER(ctypes.c_void_p)]
    store = ctypes.c_void_p()
    iid = guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")   # IPropertyStore
    if shell32.SHGetPropertyStoreForWindow(hwnd, ctypes.byref(iid), ctypes.byref(store)) != 0 or not store:
        return False
    vtbl = ctypes.cast(store, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    set_value = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(PROPERTYKEY),
                                   ctypes.POINTER(PROPVARIANT))(vtbl[6])
    commit = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtbl[7])
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
    ok = True
    try:
        for pid, text in props:
            key = PROPERTYKEY(guid(fmt), pid)
            s = ctypes.create_unicode_buffer(text)
            pv = PROPVARIANT()
            pv.vt = 31   # VT_LPWSTR (SetValue hace su propia copia)
            pv.p = ctypes.cast(s, ctypes.c_void_p).value
            ok = set_value(store, ctypes.byref(key), ctypes.byref(pv)) == 0 and ok
        commit(store)
    finally:
        release(store)
    return ok


def taskbar_watch():
    """Pone la identidad de PS5 Directo a cada ventana nueva de la interfaz."""
    done = set()
    while True:
        try:
            for h in _app_windows():
                if h not in done:
                    if _set_window_identity(h):
                        done.add(h)
        except Exception as e:
            print("Barra de tareas:", e)
            return
        time.sleep(2)


WIN_PROC = [None]   # la ventana que abrio este programa (Mac: para traerla al frente)


def ui_focus_here():
    """En el programa que ya estaba abierto: trae su ventana al frente si sigue abierta."""
    p = WIN_PROC[0]
    if p is None or p.poll() is not None:
        return False
    return F.mac_activate(p.pid)


def focus_window(ses=None):
    """Si la ventana ya esta abierta, la trae al frente (en vez de abrir otra). True si habia."""
    if os.name != "nt":
        import shutil
        import subprocess
        if sys.platform == "darwin" and ses:
            try:   # se lo pido al programa que ya estaba abierto: el sabe cual es su ventana
                req = urllib.request.Request(ses[0] + "/api/ui/focus", data=b"{}",
                                             headers={"X-Token": ses[1], "Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=5) as r:
                    return bool(json.load(r).get("ok"))
            except Exception:
                return False
        if sys.platform.startswith("linux"):
            for cmd in (["wmctrl", "-x", "-a", "PS5Directo"],
                        ["xdotool", "search", "--class", "PS5Directo", "windowactivate"]):
                if shutil.which(cmd[0]):
                    try:
                        if subprocess.run(cmd, capture_output=True, timeout=5).returncode == 0:
                            return True
                    except Exception:
                        pass
        return False
    try:
        import ctypes
        u32 = ctypes.windll.user32
        wins = _app_windows()
        if not wins:
            return False
        h = wins[0]
        if u32.IsIconic(h):
            u32.ShowWindow(h, 9)   # SW_RESTORE
        u32.SetForegroundWindow(h)
        return True
    except Exception:
        return False


def open_window(url):
    """Abre la interfaz como ventana de aplicacion. Devuelve el proceso o None."""
    exe = _find_app_browser()
    if exe and "--browser" not in sys.argv:
        import subprocess
        profile = os.path.join(DATA_DIR, "ventana")
        try:
            args = [exe, "--app=" + url, "--user-data-dir=" + profile, "--window-size=1150,900",
                    "--no-first-run", "--no-default-browser-check"]
            if os.name != "nt" and sys.platform != "darwin":
                args.append("--class=PS5Directo")   # en Linux agrupa la ventana con su icono del menu
            return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, start_new_session=os.name != "nt")
        except Exception:
            pass
    webbrowser.open(url)
    return None


def _powershell(script, timeout=30):
    import subprocess
    return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                          capture_output=True, text=True, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def ensure_linux_menu():
    """Linux: entrada "PS5 Directo" en el menu de aplicaciones (con su icono). Se rehace si el
    programa cambia de carpeta. Tambien acepta archivos soltados encima (Exec ... %F)."""
    launcher = os.path.join(HERE, "ps5directo.sh")
    if not os.path.isfile(launcher):
        return
    try:
        if not os.access(launcher, os.X_OK):
            os.chmod(launcher, 0o755)
        apps = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "applications")
        fp = os.path.join(apps, "ps5directo.desktop")
        q = lambda t: '"' + t.replace("\\", "\\\\").replace('"', '\\"') + '"'
        body = ("[Desktop Entry]\nType=Application\nName=PS5 Directo\n"
                "Comment=Descarga, convierte y envía a tu PS5\nComment[en]=Download, convert and send to your PS5\n"
                "Exec=%s %%F\nIcon=%s\nTerminal=false\nCategories=Network;FileTransfer;\n"
                "StartupWMClass=PS5Directo\n" % (q(launcher), os.path.join(HERE, "web", "icon-256.png")))
        try:
            with open(fp, encoding="utf-8") as f:
                if f.read() == body:
                    return
        except OSError:
            pass
        os.makedirs(apps, exist_ok=True)
        with open(fp, "w", encoding="utf-8") as f:
            f.write(body)
        print("Entrada en el menu de aplicaciones:", fp)
    except Exception as e:
        print("No se pudo crear la entrada del menu:", e)


def ensure_shortcuts():
    """Acceso directo "PS5 Directo" en el escritorio y en "Enviar a", con el icono del programa.
    Se crea la primera vez; despues solo se corrige si apunta a otra carpeta (una copia vieja)."""
    if sys.platform.startswith("linux"):
        return ensure_linux_menu()
    if os.name != "nt":
        return
    try:
        vbs = os.path.join(HERE, "PS5 Directo.vbs")
        ico = os.path.join(HERE, "web", "ps5directo.ico")
        if not os.path.isfile(vbs):
            return
        with LOCK:
            first = not SETTINGS.get("shortcut_done")
        q = lambda t: "'" + t.replace("'", "''") + "'"
        script = (
            "$w=New-Object -ComObject WScript.Shell; $first=$%s;"
            "foreach($f in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('SendTo'))){"
            " $p=Join-Path $f 'PS5 Directo.lnk'; $ex=Test-Path -LiteralPath $p;"
            " $l=$w.CreateShortcut($p);"
            " $want='\"'+%s+'\"';"
            " if($ex -and $l.Arguments -eq $want -and $l.IconLocation -like ('*'+%s+'*')){continue}"
            " if(-not $ex -and -not $first){continue}"
            " if($ex -and $l.Arguments -notlike '*PS5 Directo.vbs*'){continue}"
            " $l.TargetPath=(Join-Path $env:WINDIR 'System32\\wscript.exe'); $l.Arguments=$want;"
            " $l.WorkingDirectory=%s; $l.IconLocation=%s+',0'; $l.Description='PS5 Directo'; $l.Save();"
            " 'ok '+$p }"
        ) % ("true" if first else "false", q(vbs), q(ico), q(HERE), q(ico))
        r = _powershell(script)
        if r.stdout.strip():
            print("Acceso directo:", r.stdout.strip().replace("\n", " | "))
        if r.returncode == 0 and first:
            with LOCK:
                SETTINGS["shortcut_done"] = True
            save_settings()
    except Exception as e:
        print("No se pudo crear el acceso directo:", e)


def refresh_window_icon():
    """La ventana guarda el icono en su cache: tras actualizar se borra para que la barra
    de tareas enseñe el icono actual y no el de una version vieja."""
    with LOCK:
        if SETTINGS.get("icon_ver") == VERSION:
            return
        SETTINGS["icon_ver"] = VERSION
    save_settings()
    prof = os.path.join(DATA_DIR, "ventana")
    for sub in ("Default", ""):
        for name in ("Favicons", "Favicons-journal"):
            try:
                os.remove(os.path.join(prof, sub, name))
            except OSError:
                pass
    import shutil
    for d in ("Web Applications", os.path.join("Default", "Web Applications")):
        shutil.rmtree(os.path.join(prof, d), ignore_errors=True)


def busy():
    with LOCK:
        return any(j["status"] not in ("hecho", "error", "cancelado", "pausado") for j in JOBS)


def console_in_use():
    """¿Hay algo usando la consola? Mientras, no se reinicia ningún payload aunque tarde en contestar."""
    return busy_any() or bool(LIB.get("busy") or SPACE.get("busy") or MEDIA_GET or PLS.op_lock.locked())


def busy_any():
    """¿Hay algo en marcha que se estropearía al cerrar el programa o apagar el PC? La cola y además copiar, bajar o
    borrar desde Archivos, la copia de seguridad, los vídeos que se convierten y las capturas que se bajan."""
    return busy() or bool(FMOP.get("busy") or BK.get("busy") or CONV.get("busy") or SHOTS.get("busy") or
                          CLOUD.get("busy"))


UI_SEEN = {"t": 0.0, "bye": 0.0}


def watch_ui(grace=30, silent=6 * 3600):
    """Se cierra el programa cuando cierras la ventana (la ventana avisa al cerrarse) y no hay
    nada en marcha. Si la ventana solo esta minimizada, el navegador la "duerme" y deja de
    preguntar: eso NO cuenta como cerrada (antes el programa se apagaba y al volver salia
    "Failed to fetch"). Por si el navegador se cuelga sin avisar, tras `silent` segundos
    sin noticias tambien se cierra."""
    while True:
        time.sleep(10)
        seen, bye = UI_SEEN["t"], UI_SEEN["bye"]
        if busy_any() or not seen or LAN["srv"]:
            continue
        now = time.time()
        if bye and bye >= seen - 1 and now - bye > grace:
            os._exit(0)
        if now - seen > silent:
            os._exit(0)


def main():
    if sys.stdout is None:  # abierto sin consola (pythonw): registro a archivo
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            sys.stdout = sys.stderr = open(os.path.join(DATA_DIR, "ps5directo.log"), "a",
                                           encoding="utf-8", buffering=1)
        except Exception:
            pass
    paths = dropped_paths()
    if "--after-update" in sys.argv:
        for _ in range(60):
            if not running_session():
                break
            time.sleep(0.5)
    ses = running_session(full=True)
    if ses and replace_other_version(ses):
        ses = None
    if not ses and not take_instance_lock(wait=30 if "--after-update" in sys.argv else 4):
        # otro PS5 Directo esta arrancando ahora mismo (doble clic, por ejemplo): uso ese
        for _ in range(40):
            ses = running_session(full=True)
            if ses:
                break
            time.sleep(0.25)
        if not ses:
            print("Ya hay otro PS5 Directo abierto")
            sys.exit(3)
    if ses:
        ses = ses[:2]
        if paths:
            forward_to_running(ses, paths)
            print("Anadido a la cola de PS5 Directo (ya estaba abierto)")
        elif "--browser" in sys.argv or not focus_window(ses):
            open_window(ses[0] + "/#t=" + ses[1])   # ya funcionaba: solo enseno la ventana
        sys.exit(3)
    load_state()
    F.LOW_PRIO[0] = bool(SETTINGS.get("low_prio"))
    if paths:
        job = new_job(paths, "", SETTINGS["dest"])
        with WAKE:
            JOBS.append(job)
        save_jobs()
    for target in (transfer_worker, extract_worker, monitor, speed_watch):
        threading.Thread(target=target, daemon=True).start()
    port = pick_port()
    srv = Server(("127.0.0.1", port), Handler)
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(SESSION_FILE, "w", encoding="utf-8") as f:
            json.dump({"port": srv.server_address[1], "token": TOKEN}, f)
    except Exception:
        pass
    threading.Thread(target=ensure_shortcuts, daemon=True).start()
    threading.Thread(target=sent_tidy, daemon=True).start()
    threading.Thread(target=console_auto, daemon=True).start()   # payloads que falten, con Payload Manager
    threading.Thread(target=console_watch, daemon=True).start()
    threading.Thread(target=rt_loop, daemon=True).start()
    threading.Thread(target=clip_watch, daemon=True).start()
    threading.Thread(target=sync_extension, daemon=True).start()  # y si luego se abre Payload Manager, igual
    refresh_window_icon()
    if SETTINGS.get("lan_access"):
        try:
            lan_start()
        except Exception as e:
            print("Acceso desde el movil:", e)
    url = "http://127.0.0.1:%d/#t=%s" % (srv.server_address[1], TOKEN)
    print("PS5 Directo %s" % VERSION)
    print("Abre en el navegador: %s" % url)
    if "--no-browser" not in sys.argv:
        threading.Timer(0.5, lambda: WIN_PROC.__setitem__(0, open_window(url))).start()
        threading.Thread(target=watch_ui, daemon=True).start()
    if os.name == "nt":
        threading.Thread(target=taskbar_watch, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


def phone_start():
    """Arranque dentro de la app de Android (modo «Usar sin PC»): el mismo PS5 Directo, sin ventana ni accesos
    directos ni nada del escritorio. Devuelve la direccion (con su codigo) que abre la app."""
    load_state()
    for target in (transfer_worker, extract_worker, monitor, speed_watch, console_auto, console_watch, rt_loop):
        threading.Thread(target=target, daemon=True).start()
    srv = Server(("127.0.0.1", pick_port()), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("PS5 Directo %s (Android, sin PC)" % VERSION)
    return "http://127.0.0.1:%d/#t=%s" % (srv.server_address[1], TOKEN)


if __name__ == "__main__":
    main()
