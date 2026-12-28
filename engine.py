"""Motor de PS5 Directo.

- Descarga enlaces HTTP/HTTPS en paralelo (por rangos) y los envia EN ORDEN al
  FTP de la PS5, sin escribir nada en el disco del PC.
- Une archivos troceados (.001, .002 ...) en uno solo mientras los envia.
- Habla con BFpilot (puerto 5905) para extraer RAR/7z/ZIP dentro de la consola,
  listar, mover y borrar.

Solo usa la biblioteca estandar de Python 3.9+.
"""

import ftplib
import hashlib
import http.client
import json
import math
import os
import posixpath
import shutil
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
MiB = 1024 * 1024

# ---- Guardia de la consola -------------------------------------------------------------
# Con la PS5 apagada, cada conexión a su IP espera hasta agotar su tiempo (5-20 s) y, como
# muchas partes de la app preguntan a la vez, todo se queda «pensando». Aquí, para la IP de la
# consola: cada intento espera como mucho GATE_CONNECT s, y si no contesta se da por apagada
# durante GATE_HOLD s (lo que pregunte mientras recibe la respuesta al momento). En cuanto
# contesta, todo sigue igual que siempre.
import errno as _errno
GATE_HOST = None            # función que devuelve la IP de la consola (la pone app.py)
GATE_CONNECT = 3.0
GATE_HOLD = 8.0
_GATE = {}                  # IP -> cuándo volver a mirar si ya contesta (mientras no contesta)
_GATE_PROBE = {}
_GATE_LOCK = threading.Lock()
_CONN_ORIG = socket.create_connection
DOWN_TEXT = "La PS5 no contesta: ¿está apagada o en otra red?"


class ConsoleDown(ConnectionError):
    def __str__(self):                      # sin el «[Errno 10064]» que pone Python delante
        return DOWN_TEXT


def console_down():
    """True si la consola no contestó hace poco (para no esperar a que se agote el tiempo): algún puerto suyo no
    contesta y ninguno ha contestado en los últimos GATE_HOLD s."""
    try:
        h = GATE_HOST() if GATE_HOST else None
    except Exception:
        h = None
    if not h:
        return False
    with _GATE_LOCK:
        dead = any(k[0] == h for k in _GATE)
        return dead and time.monotonic() - _GATE_OK.get(h, -1e9) > GATE_HOLD


# Cada PUERTO va por separado: una PS5 recién restaurada (o sin todos los payloads) deja sin contestar muchos puertos
# (el de BFpilot, el del cargador de ELF…) y eso no quiere decir que esté apagada: Payload Manager en el 8084 puede
# estar contestando perfectamente. Antes un solo puerto mudo daba por apagada la consola entera.
_GATE_OK = {}               # IP -> último momento en que algún puerto suyo contestó


def _gated_connection(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, *a, **kw):
    try:
        h = GATE_HOST() if GATE_HOST else None
    except Exception:
        h = None
    host = address[0] if isinstance(address, tuple) and address else None
    if not h or host != h or host in ("127.0.0.1", "localhost", "::1"):
        return _CONN_ORIG(address, timeout, source_address, *a, **kw)
    key = (host, address[1])
    with _GATE_LOCK:
        if _GATE.get(key, 0):
            # ese puerto no contestaba: se responde al momento y, de vez en cuando, se mira por detrás si ya contesta
            if time.monotonic() >= _GATE[key] and not _GATE_PROBE.get(key):
                _GATE[key] = time.monotonic() + GATE_HOLD / 2
                _GATE_PROBE[key] = True
                threading.Thread(target=_gate_probe, args=key, daemon=True).start()
            raise ConsoleDown(_errno.EHOSTDOWN, DOWN_TEXT)
    dflt = timeout is socket._GLOBAL_DEFAULT_TIMEOUT
    ct = GATE_CONNECT if (dflt or timeout is None) else min(float(timeout), GATE_CONNECT)
    try:
        sk = _CONN_ORIG(address, ct, source_address, *a, **kw)
    except (socket.timeout, TimeoutError):
        with _GATE_LOCK:
            _GATE[key] = time.monotonic() + GATE_HOLD
        raise
    except ConnectionRefusedError:
        with _GATE_LOCK:                           # la consola está (ese puerto, cerrado)
            _GATE_OK[host] = time.monotonic()
            _GATE.pop(key, None)
        raise
    except OSError as e:
        if e.errno in (_errno.EHOSTUNREACH, _errno.ENETUNREACH, _errno.EHOSTDOWN, 10065, 10064, 10060):
            with _GATE_LOCK:
                _GATE[key] = time.monotonic() + GATE_HOLD
        raise
    with _GATE_LOCK:
        _GATE.pop(key, None)
        _GATE_OK[host] = time.monotonic()
    sk.settimeout(socket.getdefaulttimeout() if dflt else timeout)
    return sk


def _gate_probe(host, port):
    key = (host, port)
    try:
        _CONN_ORIG(key, GATE_CONNECT).close()
        ok = True
    except ConnectionRefusedError:
        ok = True                                  # contesta (ese puerto está cerrado, pero la consola está)
    except OSError:
        ok = False
    with _GATE_LOCK:
        _GATE_PROBE.pop(key, None)
        if ok:
            _GATE.pop(key, None)
            _GATE_OK[host] = time.monotonic()


socket.create_connection = _gated_connection


# Si Windows tiene un proxy puesto (lo ponen algunas VPN, antivirus o programas de bloqueo), Python manda por él
# también lo que va a la consola y la PS5 «no contesta» aunque esté bien. Lo que va a la red de casa va directo.
import ipaddress as _ip
import urllib.request as _ur


class _LanDirect(_ur.ProxyHandler):
    def proxy_open(self, req, proxy, type):
        host = (req.host or "").rsplit(":", 1)[0].strip("[]")
        try:
            a = _ip.ip_address(host)
            if a.is_private or a.is_loopback or a.is_link_local:
                return None                         # sin proxy: lo atiende el siguiente (conexión directa)
        except ValueError:
            pass
        return super().proxy_open(req, proxy, type)


try:
    _ur.install_opener(_ur.build_opener(_LanDirect()))
except Exception:
    pass



class Cancelled(Exception):
    pass



NET_HTTP = {401: "pide usuario y contraseña, 401", 403: "el servidor no deja descargarlo, 403", 404: "no existe en el servidor, 404",
            410: "ya no existe en el servidor, 410", 429: "el servidor pide esperar un rato, 429"}


def net_reason(e):
    """Explica un fallo de red con palabras normales (en vez de «<urlopen error [Errno -2]…>»)."""
    code = getattr(e, "code", None)
    if isinstance(e, str):
        m = re.match(r"HTTP (\d+)$", e.strip())
        code = int(m.group(1)) if m else None
    if code:
        if code in NET_HTTP:
            return NET_HTTP[code]
        if 500 <= code < 600:
            return "el servidor tiene un problema ahora mismo, %d" % code
        return "el servidor contesta %d" % code
    t = str(getattr(e, "reason", "") or e)
    tl = t.lower()
    if any(k in tl for k in ("name or service not known", "getaddrinfo", "nodename nor servname", "11001", "temporary failure in name")):
        return "no encuentro ese servidor: revisa el enlace y que haya internet"
    if "tunnel connection failed" in tl or "proxy" in tl:
        return "el proxy de tu red no deja pasar"
    if "timed out" in tl or "timeout" in tl:
        return "el servidor tarda demasiado en contestar"
    if "refused" in tl or "10061" in tl:
        return "el servidor no acepta la conexión"
    if "reset" in tl or "10054" in tl or "remote end closed" in tl:
        return "se cortó la conexión"
    if "expired" in tl or "not yet valid" in tl:
        return ("el certificado seguro no cuadra con la fecha: revisa que la fecha y la hora de tu equipo estén bien "
                "(y la zona horaria)")
    if "self signed certificate in certificate chain" in tl or "self-signed certificate in certificate chain" in tl \
            or "unable to get local issuer" in tl:
        return ("algo en tu equipo o tu red está interceptando las conexiones seguras: suele ser el antivirus con el "
                "«análisis HTTPS/SSL» (o «escaneo web») activado, un proxy o el control parental. Desactiva esa opción "
                "o añade PS5 Directo como excepción")
    if "certificate" in tl or "ssl" in tl:
        return "problema con el certificado seguro del servidor"
    if "network is unreachable" in tl or "no route" in tl or "10051" in tl:
        return "no hay conexión a internet"
    return t[:160]

class PipeError(Exception):
    pass


# ---------------------------------------------------------------------------
# Nombres de archivo
# ---------------------------------------------------------------------------

ARCHIVE_RE = re.compile(
    r"\.(part\d+\.rar|rar|r\d{2,3}|7z|7z\.\d{3}|zip|z\d{2}|tar|tar\.gz|tgz|tar\.bz2|tbz2?|tar\.xz|txz)$", re.I)
TAR_RE = re.compile(r"\.(tar|tar\.gz|tgz|tar\.bz2|tbz2?|tar\.xz|txz)$", re.I)


def is_tar(name):
    return bool(TAR_RE.search(name or ""))
SPLIT_RAW_RE = re.compile(r"^(?P<base>.+)\.(?P<num>\d{3})$")
IMAGE_EXTS = (".exfat", ".ffpkg", ".ffpfs", ".ffpfsc", ".ufs")


def display_name(name):
    """Nombre sin la parte de volumen (conserva mayusculas)."""
    for pat in (r"\.part\d+\.rar$", r"\.7z\.\d{3}$", r"\.r\d{2,3}$", r"\.z\d{2}$",
                r"\.tar\.(gz|bz2|xz)$", r"\.(tgz|tbz2?|txz|tar)$",
                r"\.rar$", r"\.7z$", r"\.zip$", r"\.\d{3}$"):
        new = re.sub(pat, "", name, flags=re.I)
        if new != name:
            return new
    return name


def is_archive(name):
    return bool(ARCHIVE_RE.search(name))


def set_key(name):
    """Nombre comun de un conjunto de volumenes (para agruparlos)."""
    n = name
    for pat in (r"\.part\d+\.rar$", r"\.7z\.\d{3}$", r"\.r\d{2,3}$",
                r"\.z\d{2}$", r"\.tar\.(gz|bz2|xz)$", r"\.(tgz|tbz2?|txz|tar)$",
                r"\.rar$", r"\.7z$", r"\.zip$"):
        new = re.sub(pat, "", n, flags=re.I)
        if new != n:
            return new.lower()
    m = SPLIT_RAW_RE.match(n)
    if m:
        return m.group("base").lower()
    return n.lower()


def volume_order(name):
    """Orden natural de volumenes: part1 < part2 ..., .rar < .r00 < .r01, .001 < .002."""
    m = re.search(r"\.part(\d+)\.rar$", name, re.I)
    if m:
        return int(m.group(1))
    if re.search(r"\.rar$", name, re.I):
        return 0
    m = re.search(r"\.r(\d{2,3})$", name, re.I)
    if m:
        return int(m.group(1)) + 1
    if re.search(r"\.zip$", name, re.I):
        return 10 ** 6
    m = re.search(r"\.z(\d{2})$", name, re.I)
    if m:
        return int(m.group(1))
    m = re.search(r"\.(\d{3})$", name)
    if m:
        return int(m.group(1))
    return 0


def first_volume(names):
    """El volumen que hay que pasar al extractor."""
    names = list(names)
    for n in names:
        if re.search(r"\.part0*1\.rar$", n, re.I):
            return n
    for n in names:
        if re.search(r"\.rar$", n, re.I) and not re.search(r"\.part\d+\.rar$", n, re.I):
            return n
    for n in names:
        if re.search(r"\.7z\.0*1$", n, re.I) or re.search(r"\.7z$", n, re.I):
            return n
    for n in names:
        if re.search(r"\.zip$", n, re.I):
            return n
    return sorted(names, key=volume_order)[0]


def password_guesses(names):
    """Contrasenas tipicas sacadas del nombre: [WEB.COM] -> WEB.COM, web.com, www.web.com ..."""
    out = []
    for n in names:
        for tag in re.findall(r"[\[\(\{]([^\]\)\}]{3,60})[\]\)\}]", n):
            tag = tag.strip()
            for c in (tag, tag.lower(), tag.upper(), "www." + tag.lower()):
                if c and c not in out:
                    out.append(c)
    return out


def title_id(text):
    # sin \b: en "...-PPSA19733_(02.004.000)" el "_" pegado impedia encontrarlo
    m = re.search(r"(?<![A-Za-z0-9])(PPSA|CUSA)\d{5}(?!\d)", text or "", re.I)
    return m.group(0).upper() if m else None


def safe_name(name):
    name = name.replace("\\", "_").replace("/", "_").strip()
    name = re.sub(r"[\x00-\x1f\x7f]", "", name)
    return name or "archivo"


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def _ssl_context():
    """Las conexiones seguras confían en lo mismo que el sistema MÁS la lista de Mozilla que trae PS5 Directo
    (certs/cacert.pem). Así funcionan aunque el Windows tenga su lista de certificados sin actualizar (pasa en
    equipos recién instalados: Windows las baja cuando las pide Edge, pero Python no se entera) o el Python del
    sistema no traiga ninguna (Mac). En Mac se suman también las del Llavero, donde ponen las suyas los antivirus
    y las redes de empresa."""
    ctx = ssl.create_default_context()
    here = os.path.dirname(os.path.abspath(__file__))
    for pem in (os.path.join(here, "certs", "cacert.pem"),):
        if os.path.isfile(pem):
            try:
                ctx.load_verify_locations(cafile=pem)
            except Exception:
                pass
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["/usr/bin/security", "find-certificate", "-a", "-p",
                                  "/Library/Keychains/System.keychain",
                                  "/System/Library/Keychains/SystemRootCertificates.keychain"],
                                 capture_output=True, text=True, timeout=15).stdout
            if "BEGIN CERTIFICATE" in out:
                ctx.load_verify_locations(cadata=out)
        except Exception:
            pass
    return ctx


_SSL = _ssl_context()
# lo demás (urlopen sin «context», http.client) usa la misma
ssl._create_default_https_context = lambda *a, **k: _SSL


# Cabeceras alternativas por servidor. Algunos (Cloudflare) rechazan con 403 un
# programa que dice ser Chrome sin serlo; a esos les decimos la verdad: somos un
# gestor de descargas.
HONEST_UA = "PS5Directo/1.0 (download manager)"
_HOST_MODE = {}


# Lo que la extension del navegador nos cuenta de cada alojamiento: sus cookies (sesion,
# cuenta premium), el navegador y la pagina de origen. Asi el servidor nos trata igual que
# al navegador, como hacen los gestores de descargas. Solo en memoria, nunca en disco.
_BROWSER = {}
_BROWSER_LOCK = threading.Lock()


def set_browser_headers(url, cookie="", ua="", referer=""):
    host = urllib.parse.urlparse(url).netloc.lower()
    if not host:
        return
    info = {}
    if cookie:
        info["Cookie"] = cookie[:8000]
    if ua:
        info["User-Agent"] = ua[:500]
    if referer and re.match(r"^https?://", referer, re.I):
        info["Referer"] = referer[:2000]
    with _BROWSER_LOCK:
        if info:
            _BROWSER[host] = info
        else:
            _BROWSER.pop(host, None)


def _headers(url, extra=None):
    pu = urllib.parse.urlparse(url)
    host = pu.netloc.lower()
    with _BROWSER_LOCK:
        browser = dict(_BROWSER.get(host) or {})
    if _HOST_MODE.get(pu.netloc) == "honest" and not browser:
        h = {"User-Agent": HONEST_UA, "Accept": "*/*"}
    else:
        h = {"User-Agent": UA, "Accept": "*/*", "Accept-Language": "es-ES,es;q=0.9,en;q=0.8"}
        if pu.scheme in ("http", "https") and pu.netloc:
            h["Referer"] = "%s://%s/" % (pu.scheme, pu.netloc)
        h.update(browser)
    if extra:
        h.update(extra)
    return h


def _open(url, headers=None, timeout=30):
    req = urllib.request.Request(url, headers=_headers(url, headers))
    return urllib.request.urlopen(req, timeout=timeout, context=_SSL)


class _KeepAlive:
    """Una conexion HTTP que se reutiliza para muchos trozos seguidos (como los gestores
    de descargas): sin repetir el saludo TCP/TLS ni el arranque lento de TCP en cada trozo.
    Si hay proxy o el servidor redirige, se usa la via normal."""

    def __init__(self):
        self.conn = None
        self.key = None
        self.used = False
        self.best_rate = 0.0
        self.slow_ranges = 0
        self.off = False

    @staticmethod
    def usable(url):
        scheme = urllib.parse.urlparse(url).scheme.lower()
        if scheme not in ("http", "https"):
            return False
        try:
            return not urllib.request.getproxies().get(scheme)
        except Exception:
            return False

    def open(self, url, headers, timeout):
        if self.off:
            return None
        pu = urllib.parse.urlparse(url)
        key = (pu.scheme.lower(), pu.netloc)
        if self.conn is None or self.key != key:
            self.close()
            if key[0] == "https":
                self.conn = http.client.HTTPSConnection(pu.netloc, timeout=timeout, context=_SSL)
            else:
                self.conn = http.client.HTTPConnection(pu.netloc, timeout=timeout)
            self.key = key
        path = pu.path or "/"
        if pu.query:
            path += "?" + pu.query
        h = _headers(url, headers)
        h["Connection"] = "keep-alive"
        try:
            self.conn.request("GET", path, headers=h)
            r = self.conn.getresponse()
        except Exception:
            stale = self.used          # el servidor cerro la conexion mientras esperaba:
            self.close()               # es normal, se abre otra sin contarlo como fallo
            if not stale:
                raise
            return self.open(url, headers, timeout)
        self.used = True
        if r.status >= 300:
            hdrs = r.headers
            try:
                r.read(64 * 1024)
            except Exception:
                pass
            self.close()
            if r.status < 400:
                self.off = True       # redirige en cada trozo: que lo lleve urllib
                return None
            raise urllib.error.HTTPError(url, r.status, r.reason, hdrs, None)
        return r

    def range_degraded(self, count, elapsed):
        """Detecta una caída sostenida en esta sesión, aunque todas las demás caigan a la vez."""
        if count < MiB or not self.used:
            return False
        rate = count / max(.001, elapsed)
        if self.best_rate and rate < .45 * self.best_rate:
            self.slow_ranges += 1
        else:
            self.best_rate = max(rate, self.best_rate)
            self.slow_ranges = 0
        if self.slow_ranges < 2:
            return False
        self.close()
        return True

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
        self.conn = None
        self.key = None
        self.used = False
        self.best_rate = 0.0
        self.slow_ranges = 0


def resolve_url(url):
    """Convierte paginas de algunos alojamientos en el enlace directo (lo que se pueda)."""
    url = url.strip()
    m = re.search(r"pixeldrain\.com/u/([A-Za-z0-9]+)", url)
    if m:
        return "https://pixeldrain.com/api/file/%s?download" % m.group(1)
    if "dropbox.com" in url:
        return re.sub(r"([?&])dl=0", r"\1dl=1", url) if "dl=0" in url else (
            url + ("&" if "?" in url else "?") + "dl=1")
    m = re.search(r"drive\.google\.com/(?:file/d/|open\?id=|uc\?(?:.*&)?id=)([A-Za-z0-9_-]+)", url)
    if m:
        return ("https://drive.usercontent.google.com/download?id=%s"
                "&export=download&confirm=t" % m.group(1))
    if "mediafire.com/file" in url:
        try:
            with _open(url, timeout=30) as r:
                page = r.read(2 * MiB).decode("utf-8", "replace")
            m = re.search(r'href="(https://download\d*\.mediafire\.com/[^"]+)"', page)
            if m:
                return m.group(1)
        except Exception:
            pass
    return url


def _filename_from_headers(headers, url):
    cd = headers.get("Content-Disposition") or ""
    m = re.search(r"filename\*\s*=\s*[^']*''([^;]+)", cd, re.I)
    if m:
        return urllib.parse.unquote(m.group(1).strip().strip('"'))
    m = re.search(r'filename\s*=\s*"([^"]+)"', cd, re.I) or \
        re.search(r"filename\s*=\s*([^;]+)", cd, re.I)
    if m:
        return m.group(1).strip()
    path = urllib.parse.urlparse(url).path
    return urllib.parse.unquote(path.rsplit("/", 1)[-1]) or "descarga"


class UrlSource:
    kind = "url"

    def __init__(self, url):
        self.original = url.strip()
        self.url = self.original
        self.name = None
        self.size = -1
        self.ranges = False
        self.etag = ""
        self.lastmod = ""

    def stamp(self):
        """Huella del archivo remoto (ETag, fecha de cambio y tamano): si cambia entre una vez y otra, lo
        bajado a medias es de otro archivo y no se puede continuar."""
        return {"etag": self.etag, "lastmod": self.lastmod, "size": self.size}

    def probe(self):
        self.url = resolve_url(self.original)
        last = None
        for attempt in range(3):
            try:
                with _open(self.url, {"Range": "bytes=0-0"}, timeout=30) as r:
                    final = r.geturl()
                    cr = r.headers.get("Content-Range") or ""
                    ctype = (r.headers.get("Content-Type") or "").lower()
                    if r.status == 206 and "/" in cr and cr.split("/")[-1].strip().isdigit():
                        self.size = int(cr.split("/")[-1])
                        self.ranges = True
                    else:
                        cl = r.headers.get("Content-Length")
                        self.size = int(cl) if cl and cl.isdigit() else -1
                        self.ranges = False
                    self.name = safe_name(_filename_from_headers(r.headers, final))
                    self.url = final
                    et = (r.headers.get("ETag") or "").strip()
                    self.etag = "" if et.startswith("W/") else et      # las debiles no sirven para comparar bytes
                    self.lastmod = (r.headers.get("Last-Modified") or "").strip()
                if "text/html" in ctype and (self.size < 0 or self.size < 2 * MiB):
                    raise PipeError("El enlace devuelve una pagina web, no un archivo. "
                                    "Usa el enlace de descarga directa.")
                return self
            except PipeError:
                raise
            except urllib.error.HTTPError as e:
                last = "HTTP %s" % e.code
                host = urllib.parse.urlparse(self.url).netloc
                if e.code == 403 and _HOST_MODE.get(host) != "honest":
                    _HOST_MODE[host] = "honest"   # probar identificandonos tal cual
                    continue
                if e.code in (401, 403, 404, 410):
                    break
            except Exception as e:  # red
                last = net_reason(e)
            time.sleep(2 * (attempt + 1))
        hint = ""
        if last == "HTTP 403" and "akirabox.com/download/" in self.original:
            hint = (" -- Akirabox: ese enlace solo vale en el navegador. Empieza la descarga, "
                    "copia el enlace de download.akirabox.com que sale en Ctrl+J (o en tu "
                    "gestor de descargas), cancela y pegalo aqui.")
        elif last == "HTTP 403":
            hint = (" -- El servidor rechaza a este programa (403). Si el enlace ha caducado, "
                    "genera uno nuevo.")
        raise PipeError("No se puede abrir el enlace (%s): %s%s" % (net_reason(last) if last.startswith("HTTP ") else last,
                                                                    self.original, hint))

    # -- lectura ----------------------------------------------------------
    def stream(self, offset, cfg, cancel, meter):
        if self.size >= 0 and offset >= self.size:
            return
        if self.ranges and self.size > 0:
            yield from _ranged(self.url, offset, self.size, cfg, cancel, meter)
        else:
            if offset > 0:
                raise PipeError("El servidor no permite continuar a medias")
            yield from _single(self.url, cancel, meter)


def _single(url, cancel, meter):
    with _open(url, timeout=60) as r:
        while True:
            if cancel.is_set():
                raise Cancelled()
            data = r.read(MiB)
            if not data:
                return
            meter(len(data))
            yield data


class SlowConn(PipeError):
    """Una conexión que va mucho más lenta que las demás: se deja y el trozo se pide por otra."""


def _fetch_range(url, a, b, cancel, meter, tries=6, on_trouble=None, ka=None, slow=None, on_reopen=None, wait_turn=None,
                 accepted=None):
    want = b - a + 1
    step = 256 * 1024 if slow else MiB
    last = None
    rng = {"Range": "bytes=%d-%d" % (a, b)}
    for attempt in range(tries):
        if cancel.is_set():
            raise Cancelled()
        got = bytearray()
        try:
            r = ka.open(url, rng, 25) if ka is not None else None
            reused = r is not None
            if r is None:
                r = _open(url, rng, timeout=25)
            try:
                if r.status != 206:
                    raise PipeError("el servidor no respeto el rango pedido")
                if accepted is not None:
                    accepted(1)
                t_start = time.monotonic()
                while len(got) < want:
                    if cancel.is_set():
                        raise Cancelled()
                    piece = r.read(min(step, want - len(got)))
                    if not piece:
                        break
                    got += piece
                    meter(len(piece))
                    if slow is not None and slow(len(got), time.monotonic() - t_start):
                        raise SlowConn("conexión lenta")
            except BaseException:
                if reused:
                    ka.close()
                raise
            finally:
                if accepted is not None and r.status == 206:
                    accepted(-1)
                if not reused:
                    r.close()
            if len(got) == want:
                if reused:
                    if r.will_close:
                        ka.close()
                    elif on_reopen is not None and ka.range_degraded(want, time.monotonic() - t_start):
                        on_reopen()
                return bytes(got)
            if reused:
                ka.close()
            last = "respuesta corta (%d de %d bytes)" % (len(got), want)
            if on_trouble:
                on_trouble("corte")
        except (Cancelled, PipeError):
            raise
        except urllib.error.HTTPError as e:
            last = "HTTP %s" % e.code
            if e.code in (403, 429, 503, 509) and on_trouble:
                on_trouble(last)
            if e.code in (429, 503):
                time.sleep(_retry_after(e) or (10 if e.code == 429 else 3))
                if wait_turn is not None:
                    # el servidor no admite tantas conexiones: esta deja su hueco y espera turno
                    # (si siguiera reintentando, el servidor seguiría diciendo que no a todas)
                    wait_turn()
                    continue
        except Exception as e:
            last = str(e)
            if on_trouble:
                on_trouble("corte")
        time.sleep(min(30, 2 ** attempt))
    raise PipeError("Fallo al descargar un trozo: %s" % last)


# Alojamientos que pueden limitar o castigar muchas conexiones a la vez (cuentas gratis,
# enlaces de un solo uso, debrid). Con ellos se empieza con pocas conexiones y se van
# sumando de una en una mientras el servidor lo aguante (como un gestor de descargas);
# el rechazo baja el techo temporalmente. El envío por rangos tiene copias de rescate.
LIMITED_HOSTS = ("akirabox.", "datanodes.to", "vikingfile.com", "fileditch", "1fichier.com",
                 "rapidgator.net", "ddownload.com", "katfile.com", "nitroflare.com",
                 "torbox", "tb-cdn", "real-debrid", "rdb.gg", "alldebrid", "debrid-link",
                 "premiumize", "pikpak")
LIMITED_CAP = 2
# servicios de pago que si dejan varias descargas a la vez
DEBRID_HOSTS = ("torbox", "tb-cdn", "real-debrid", "rdb.gg", "alldebrid", "debrid-link", "premiumize")


def host_conn_cap(url):
    host = urllib.parse.urlparse(url).netloc.lower()
    return LIMITED_CAP if any(h in host for h in LIMITED_HOSTS) else None


# ---------------------------------------------------------------------------
# Modo diagnóstico de velocidad: graba, segundo a segundo, la descarga, el envío a la consola, el ping a la PS5, la
# señal Wi-Fi y el estado TCP de la conexión de envío, y al acabar escribe un informe que dice dónde estuvo el freno.
# Solo se activa con el ajuste «diag_mode». No guarda enlaces, nombres de archivo ni contraseñas: solo el nombre del
# servidor de descarga y números.
# ---------------------------------------------------------------------------
DIAG_DIR = None          # lo pone app.py (carpeta de datos / diagnostico)
DIAG_VERSION = ""
_REC_IDLE = 25.0         # segundos sin movimiento para dar por terminada una grabación

REC_COLS = ("t_s", "dl_mb_s", "send_mb_s", "send_busy_pct", "send_wait_pct", "conn_active", "conn_allowed",
            "conn_ceiling", "ready", "window", "head_ready", "tcp_rtt_ms", "tcp_minrtt_ms", "tcp_cwnd", "tcp_sndwnd",
            "tcp_inflight", "tcp_retrans_bytes", "tcp_timeouts", "ping_ms", "wifi_signal_pct", "wifi_rx_mbps",
            "wifi_tx_mbps", "wifi_channel", "cpu_pct", "send_reopens", "http_renewed")


def _tcp_info_reader():
    """Función que lee el estado TCP de un socket (Windows: SIO_TCP_INFO; Linux: TCP_INFO). None si no se puede."""
    try:
        if os.name == "nt":
            import ctypes

            class V0(ctypes.Structure):
                _fields_ = [("State", ctypes.c_uint32), ("Mss", ctypes.c_uint32), ("ConnectionTimeMs", ctypes.c_uint64),
                            ("TimestampsEnabled", ctypes.c_ubyte), ("RttUs", ctypes.c_uint32),
                            ("MinRttUs", ctypes.c_uint32), ("BytesInFlight", ctypes.c_uint32),
                            ("Cwnd", ctypes.c_uint32), ("SndWnd", ctypes.c_uint32), ("RcvWnd", ctypes.c_uint32),
                            ("RcvBuf", ctypes.c_uint32), ("BytesOut", ctypes.c_uint64), ("BytesIn", ctypes.c_uint64),
                            ("BytesReordered", ctypes.c_uint32), ("BytesRetrans", ctypes.c_uint32),
                            ("FastRetrans", ctypes.c_uint32), ("DupAcksIn", ctypes.c_uint32),
                            ("TimeoutEpisodes", ctypes.c_uint32), ("SynRetrans", ctypes.c_ubyte)]
            ioctl = ctypes.WinDLL("Ws2_32").WSAIoctl
            ioctl.argtypes = [ctypes.c_size_t, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                              ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p, ctypes.c_void_p]
            ioctl.restype = ctypes.c_int

            def read(sock):
                ver, info, ret = ctypes.c_uint32(0), V0(), ctypes.c_uint32()
                rc = ioctl(sock.fileno(), 0xD8000027, ctypes.byref(ver), ctypes.sizeof(ver), ctypes.byref(info),
                           ctypes.sizeof(info), ctypes.byref(ret), None, None)
                if rc != 0 or ret.value < ctypes.sizeof(info):
                    return None
                return {"tcp_rtt_ms": info.RttUs / 1000.0, "tcp_minrtt_ms": info.MinRttUs / 1000.0,
                        "tcp_cwnd": info.Cwnd, "tcp_sndwnd": info.SndWnd, "tcp_inflight": info.BytesInFlight,
                        "tcp_retrans_bytes": info.BytesRetrans, "tcp_timeouts": info.TimeoutEpisodes}
            return read
        if sys.platform.startswith("linux"):
            import struct

            def read(sock):
                buf = sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_INFO, 232)
                if len(buf) < 104:
                    return None
                mss = struct.unpack_from("=I", buf, 16)[0]
                info = {"tcp_rtt_ms": struct.unpack_from("=I", buf, 68)[0] / 1000.0,
                        "tcp_cwnd": struct.unpack_from("=I", buf, 80)[0] * mss}
                # Linux expone los bytes retransmitidos en kernels con la estructura ampliada.
                if len(buf) >= 216:
                    info["tcp_retrans_bytes"] = struct.unpack_from("=Q", buf, 208)[0]
                return info
            return read
    except Exception:
        pass
    return None


def _ping_ms(host, timeout=1.0):
    """Ping a la consola (ICMP). Devuelve ms, o -1 si no contesta, o None si no se puede probar."""
    try:
        if os.name == "nt":
            cmd = ["ping", "-n", "1", "-w", str(int(timeout * 1000)), host]
            kw = {"creationflags": 0x08000000, "encoding": "oem", "errors": "replace"}
        else:
            cmd = ["ping", "-c", "1", "-W", str(max(1, int(timeout))), host]
            kw = {}
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 2, **kw).stdout
        m = re.search(r"(?:tiempo|time)\s*([=<])\s*([\d.,]+)\s*ms", out, re.I)
        if m:
            return float(m.group(2).replace(",", "."))
        return -1.0
    except Exception:
        return None


def _wifi_info():
    """Señal y velocidad del Wi-Fi del PC (Windows: netsh). Sin nombre de red. {} si no hay Wi-Fi o no se puede."""
    if os.name != "nt":
        return {}
    try:
        out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, encoding="oem", errors="replace", timeout=4,
                             creationflags=0x08000000).stdout
    except Exception:
        return {}
    r = {}
    for line in out.splitlines():
        k, _, v = line.partition(":")
        k, v = k.strip().lower(), v.strip()
        if not v:
            continue
        num = re.match(r"[\d.,]+", v)
        n = float(num.group(0).replace(",", ".")) if num else None
        if n is None:
            continue
        if k.startswith(("señal", "senal", "signal")):
            r["wifi_signal_pct"] = n
        elif k.startswith(("velocidad de recep", "receive rate")):
            r["wifi_rx_mbps"] = n
        elif k.startswith(("velocidad de transm", "transmit rate")):
            r["wifi_tx_mbps"] = n
        elif k.startswith(("canal", "channel")):
            r["wifi_channel"] = n
    return r


class _Recorder:
    def __init__(self):
        self.lock = threading.Lock()
        self.active = False
        self.cfg = {}
        self.probes = {}
        self.counters = {}
        self.events = []
        self.pending_marks = {}
        self.job = None
        self.meta = {}
        self.tcp_sock = None
        self.tcp_read = None
        self.gauges = {}
        self.rows = []
        self.last_move = 0.0
        self.path = None
        self.fh = None
        self.report_path = None
        self.tick = 1.0

    # --- lo que llaman la descarga y el envío (no hacen nada si el modo está apagado) -------------------------------
    def arm(self, cfg):
        if not cfg.get("diag_mode") or not DIAG_DIR:
            return False
        job = cfg.get("_diag_job")
        with self.lock:
            if self.active:
                self.last_move = time.monotonic()
                if job:
                    self.job = job
                    self.events.extend(self.pending_marks.pop(job, ()))
                return True
            self.active = True
            self.cfg = dict(cfg)
            self.counters = {}
            self.job = job
            self.events = list(self.pending_marks.pop(job, ()))
            self.probes = {}
            self.gauges = {}
            self.tcp_sock = None
            self.meta = {"inicio": time.strftime("%Y-%m-%d %H:%M:%S"), "version": DIAG_VERSION,
                         "sistema": "%s %s" % (sys.platform, os.name), "ps5": bool(cfg.get("ps5_ip"))}
            if job:
                self.meta["job"] = job
            self.rows = []
            self.last_move = time.monotonic()
            try:
                os.makedirs(DIAG_DIR, exist_ok=True)
                base = os.path.join(DIAG_DIR, "%s-%09d" % (time.strftime("%Y%m%d-%H%M%S"), time.time_ns() % 10**9))
                self.path, self.report_path = base + ".csv", base + "-informe.txt"
                self.fh = open(self.path, "w", encoding="utf-8", newline="")
                self.fh.write(",".join(REC_COLS) + "\n")
            except OSError:
                self.fh = None
        threading.Thread(target=self._run, daemon=True, name="diagnostico").start()
        return True

    def add(self, key, n):
        if self.active:
            with self.lock:
                self.counters[key] = self.counters.get(key, 0) + n
                self.last_move = time.monotonic()

    def probe(self, name, fn):
        """Registra una función que devuelve un dict de valores actuales (una vez por segundo)."""
        if self.active:
            with self.lock:
                self.probes[name] = fn

    def unprobe(self, name):
        with self.lock:
            self.probes.pop(name, None)

    def set_meta(self, **kw):
        if self.active:
            with self.lock:
                self.meta.update({k: v for k, v in kw.items() if v not in (None, "")})

    def attach_socket(self, sock):
        if self.active:
            with self.lock:
                self.tcp_sock = sock
                if self.tcp_read is None:
                    self.tcp_read = _tcp_info_reader()

    def detach_socket(self, sock):
        with self.lock:
            if self.tcp_sock is sock:
                self.tcp_sock = None

    def mark(self, job, action):
        item = (time.time(), "MARCA: %s · trabajo %s" % (action, job))
        with self.lock:
            if self.active and self.job == job:
                self.events.append(item)
            elif action == "Reanudar":
                # La grabación anterior puede haber cerrado mientras el trabajo estaba en pausa.
                self.pending_marks[job] = [item]
                if len(self.pending_marks) > 400:
                    self.pending_marks.pop(next(iter(self.pending_marks)))

    def ftp_reopened(self, job, offset):
        with self.lock:
            if self.active and self.job == job and len(self.events) < 400:
                text = "MARCA: reapertura FTP confirmada · trabajo %s · byte %d" % (job or "sin ID", offset)
                self.events.append((time.time(), text))

    # --- el hilo que escribe una fila por segundo ----------------------------------------------------------------
    def _slow_probes(self):
        host = self.cfg.get("ps5_ip")

        def ping_loop():
            while self.active:
                if host:
                    v = _ping_ms(host)
                    if v is not None:
                        self.gauges["ping_ms"] = v
                time.sleep(1.0)

        def wifi_loop():
            while self.active:
                w = _wifi_info()
                if w:
                    self.gauges.update(w)
                time.sleep(4.0)
        threading.Thread(target=ping_loop, daemon=True).start()
        threading.Thread(target=wifi_loop, daemon=True).start()

    def _run(self):
        self._slow_probes()
        t0 = time.monotonic()
        last = t0
        prev = {}
        cpu0 = time.process_time()
        while True:
            time.sleep(self.tick)
            now = time.monotonic()
            dt = max(0.05, now - last)
            last = now
            with self.lock:
                c = dict(self.counters)
                probes = list(self.probes.values())
                sock, reader = self.tcp_sock, self.tcp_read
                idle = now - self.last_move
            row = {"t_s": round(now - t0, 1)}
            row["dl_mb_s"] = round((c.get("dl", 0) - prev.get("dl", 0)) / dt / 1e6, 2)
            row["send_mb_s"] = round((c.get("send", 0) - prev.get("send", 0)) / dt / 1e6, 2)
            row["send_busy_pct"] = round(min(100.0, (c.get("sendall_s", 0) - prev.get("sendall_s", 0)) / dt * 100), 0)
            row["send_wait_pct"] = round(min(100.0, (c.get("wait_s", 0) - prev.get("wait_s", 0)) / dt * 100), 0)
            row["send_reopens"] = c.get("reopen", 0)
            row["http_renewed"] = c.get("renewed", 0)
            row["cpu_pct"] = round((time.process_time() - cpu0) / dt * 100, 0)
            cpu0 = time.process_time()
            prev = c
            for fn in probes:
                try:
                    row.update(fn() or {})
                except Exception:
                    pass
            if sock is not None and reader is not None:
                try:
                    row.update(reader(sock) or {})
                except Exception:
                    pass
            row.update({k: v for k, v in self.gauges.items()})
            self.rows.append(row)
            if self.fh:
                try:
                    self.fh.write(",".join("" if row.get(k) is None else str(row.get(k)) for k in REC_COLS) + "\n")
                    self.fh.flush()
                except OSError:
                    pass
            if idle > _REC_IDLE or not self.active:
                break
        self._finish()

    def _finish(self):
        with self.lock:
            self.active = False
            rows, events, meta = list(self.rows), list(self.events), dict(self.meta)
            fh, self.fh = self.fh, None
            path, report_path, cfg = self.path, self.report_path, self.cfg
        try:
            if fh:
                fh.close()
        except OSError:
            pass
        if not rows or (len(rows) < 10 and not events):
            try:
                if path:
                    os.remove(path)
            except OSError:
                pass
            return
        try:
            text = diag_report(rows, events, meta, cfg)
            with open(report_path, "w", encoding="utf-8") as fo:
                fo.write(text)
            log = cfg.get("_log")
            if log:
                log("🩺 Informe de diagnóstico guardado: " + os.path.basename(report_path))
        except Exception:
            pass


REC = _Recorder()


def _stat(v):
    v = sorted(x for x in v if x is not None)
    if not v:
        return None
    return {"avg": sum(v) / len(v), "med": v[len(v) // 2], "p10": v[int(len(v) * 0.1)], "min": v[0], "max": v[-1]}


def _col(rows, k):
    return [r[k] for r in rows if isinstance(r.get(k), (int, float))]


def _mean(v):
    return sum(v) / len(v) if v else None


def _episodes(rows, key, med, frac=0.5, min_len=8):
    """Tramos seguidos en los que 'key' estuvo por debajo de frac*mediana durante al menos min_len segundos."""
    out, start = [], None
    for i, r in enumerate(rows + [{key: med}]):
        low = isinstance(r.get(key), (int, float)) and r[key] < med * frac
        if low and start is None:
            start = i
        elif not low and start is not None:
            if i - start >= min_len:
                out.append((start, i))
            start = None
    return out


def diag_report(rows, events, meta, cfg=None):
    """Informe en texto: resumen, bajadas de velocidad y, en cada una, qué estaba pasando y dónde parece estar el freno."""
    L = []
    dur = rows[-1]["t_s"]
    L.append("INFORME DE DIAGNÓSTICO DE VELOCIDAD — PS5 Directo %s" % (meta.get("version") or ""))
    L.append("Inicio: %s · duración: %d min %d s · sistema: %s" % (meta.get("inicio", "?"), dur // 60, dur % 60,
                                                                   meta.get("sistema", "?")))
    if meta.get("job"):
        L.append("Trabajo al inicio: %s" % meta["job"])
    if meta.get("limited"):
        L.append("Ese servidor limita las conexiones (empieza con pocas y sube).")
    L.append("")
    send, dl = _col(rows, "send_mb_s"), _col(rows, "dl_mb_s")
    ss, ds = _stat([x for x in send]), _stat([x for x in dl])
    L.append("RESUMEN")
    if ss:
        L.append("  Envío a la consola: media %.1f MB/s · mediana %.1f · el 10%% peor %.1f · mínimo %.1f · máximo %.1f"
                 % (ss["avg"], ss["med"], ss["p10"], ss["min"], ss["max"]))
    if ds and ds["max"] > 0:
        L.append("  Descarga:           media %.1f MB/s · mediana %.1f · el 10%% peor %.1f · mínimo %.1f · máximo %.1f"
                 % (ds["avg"], ds["med"], ds["p10"], ds["min"], ds["max"]))
    key = "send_mb_s" if ss and ss["max"] > 0 else "dl_mb_s"
    base = _stat(_col(rows, key))
    verdicts = []
    if base:
        # la referencia es lo bueno que fue (percentil alto), no la mediana: si casi todo el rato va lento, también cuenta
        vals = _col(rows, key)
        win = 5
        good = max((sum(vals[i:i + win]) / win for i in range(0, max(1, len(vals) - win + 1))), default=0)
        slow_s = sum(1 for v in vals if v < good * 0.5)
        L.append("  Mejor velocidad mantenida (5 s seguidos): %.1f MB/s" % good)
        L.append("  Tiempo por debajo de la mitad de esa velocidad: %d s de %d s (%.0f%%)"
                 % (slow_s, len(vals), 100.0 * slow_s / max(1, len(vals))))
        eps = _episodes(rows, key, good, 0.5, 8)
        if good < 15 and len(rows) >= 20:
            # nunca pasó de ahí: no hay «bajadas», el límite es constante. Se analiza toda la grabación como un tramo
            eps = [(0, len(rows))]
            L.append("  La velocidad nunca pasó de %.0f MB/s: no hay bajadas, el límite es constante. Se analiza toda la grabación." % good)
        L.append("")
        L.append("BAJADAS DE VELOCIDAD (%d)" % len(eps))
        if not eps:
            L.append("  No hubo ninguna bajada clara. Si el problema te sale a ti pero aquí no, repite con un envío más largo.")
        ok_rows = [r for i, r in enumerate(rows) if not any(a <= i < b for a, b in eps)]
        for n, (a, b) in enumerate(eps[:12], 1):
            seg = rows[a:b]
            L.append("  %d) del segundo %d al %d (%d s) · envío %.1f MB/s (antes %.1f)" % (
                n, seg[0]["t_s"], seg[-1]["t_s"], len(seg), _mean(_col(seg, "send_mb_s")) or 0,
                _mean(_col(ok_rows, "send_mb_s")) or 0))

            def cmp(label, k, fmt="%.0f", unit=""):
                x, y = _mean(_col(seg, k)), _mean(_col(ok_rows, k))
                if x is not None:
                    L.append("       %-34s durante la bajada %s%s · el resto del tiempo %s%s" % (
                        label, fmt % x, unit, (fmt % y) if y is not None else "?", unit))
            cmp("Ping a la PS5 (ms)", "ping_ms", "%.0f")
            cmp("RTT de la conexión de envío (ms)", "tcp_rtt_ms", "%.0f")
            cmp("Señal Wi-Fi (%)", "wifi_signal_pct", "%.0f")
            cmp("Velocidad Wi-Fi de envío (Mbps)", "wifi_tx_mbps", "%.0f")
            cmp("Tiempo dentro de sendall (%)", "send_busy_pct", "%.0f")
            cmp("Tiempo esperando a la descarga (%)", "send_wait_pct", "%.0f")
            cmp("Descarga (MB/s)", "dl_mb_s", "%.1f")
            cmp("Conexiones de descarga en uso", "conn_active", "%.1f")
            cmp("Conexiones permitidas", "conn_allowed", "%.1f")
            cmp("Trozos listos esperando", "ready", "%.1f")
            cmp("CPU del programa (% de un núcleo)", "cpu_pct", "%.0f")
            verdicts.append(_verdict(seg, ok_rows))
            L.append("       → " + verdicts[-1][0])
        if len(eps) > 12:
            L.append("  … y %d bajadas más." % (len(eps) - 12))
        L.append("")
        L.append("CONCLUSIÓN AUTOMÁTICA (indicios, no certeza)")
        if verdicts:
            from collections import Counter
            top = Counter(v[1] for v in verdicts).most_common()
            for k, n in top:
                L.append("  · %s (en %d de %d bajadas)" % (_VERDICT_TXT[k], n, len(verdicts)))
        else:
            L.append("  · Sin bajadas que analizar.")
    L.append("")
    L.append("QUÉ PASÓ (marcas del diagnóstico)")
    for t, txt in sorted(events):
        L.append("  %s %s" % (time.strftime("%H:%M:%S", time.localtime(t)), txt))
    L.append("")
    L.append("Datos segundo a segundo: archivo .csv con el mismo nombre. Pásame los dos archivos (este informe y el .csv).")
    return "\n".join(L) + "\n"


_VERDICT_TXT = {
    "download": "El freno está en la DESCARGA: el envío esperaba al siguiente trozo (servidor del enlace lento o conexiones atascadas).",
    "limit": "El servidor del enlace LIMITA las conexiones: la app llegó a pocas conexiones y por eso no pasa de ahí.",
    "bufferbloat": "El freno está en la RED al enviar a la consola: el ping a la PS5 se disparó durante las bajadas (cola llena en el Wi-Fi/router).",
    "wifi": "El freno está en el WI-FI: la señal o la velocidad del enlace Wi-Fi del PC bajó durante las bajadas.",
    "loss": "Hay PÉRDIDAS TCP apreciables durante el tramo lento. Pueden contribuir a la caída.",
    "window": "El envío opera cerca de la ventana anunciada por la PS5. Para localizar la espera entre la red Wi-Fi y la consola hace falta una comparación por cable.",
    "console": "El freno parece estar en la CONSOLA: el envío iba lento sin que subiera el ping, ni bajara el Wi-Fi, ni hubiera pérdidas (disco o FTP de la PS5).",
    "pc": "El freno parece estar en el PC: la CPU del programa iba al límite durante las bajadas.",
    "unknown": "Sin datos suficientes para decir dónde está el freno (falta ping, Wi-Fi o TCP).",
}


def _verdict(seg, ok):
    def m(rows, k):
        return _mean(_col(rows, k))
    wait, busy = m(seg, "send_wait_pct"), m(seg, "send_busy_pct")
    allowed, ceil = m(seg, "conn_allowed"), m(seg, "conn_ceiling")
    if wait is not None and wait > 50 and (busy or 0) < 40:
        if allowed is not None and ceil is not None and ceil <= 3:
            return ("el envío esperaba a la descarga y el servidor solo deja %.0f conexiones" % ceil, "limit")
        return ("el envío esperaba %.0f%% del tiempo a que llegara el siguiente trozo de la descarga" % wait, "download")
    if busy is not None and busy > 60:
        p1, p0 = m(seg, "ping_ms"), m(ok, "ping_ms")
        r1, r0 = m(seg, "tcp_rtt_ms"), m(ok, "tcp_rtt_ms")
        if p1 is not None and p0 is not None and p1 > max(3 * p0, p0 + 25):
            return ("enviaba sin parar y el ping a la PS5 pasó de %.0f a %.0f ms" % (p0, p1), "bufferbloat")
        if r1 is not None and r0 is not None and r1 > max(3 * r0, r0 + 25):
            return ("enviaba sin parar y el RTT de la conexión pasó de %.0f a %.0f ms" % (r0, r1), "bufferbloat")
        s1, s0 = m(seg, "wifi_signal_pct"), m(ok, "wifi_signal_pct")
        w1, w0 = m(seg, "wifi_tx_mbps"), m(ok, "wifi_tx_mbps")
        if (s1 is not None and s0 is not None and s1 < s0 - 15) or (w1 is not None and w0 is not None and w1 < w0 * 0.6):
            return ("enviaba sin parar y el Wi-Fi empeoró (señal %s → %s %%)" % (
                "%.0f" % s0 if s0 is not None else "?", "%.0f" % s1 if s1 is not None else "?"), "wifi")
        retrans = sent_bytes = 0
        for prev, cur in zip(seg, seg[1:]):
            old, new = prev.get("tcp_retrans_bytes"), cur.get("tcp_retrans_bytes")
            rate = cur.get("send_mb_s")
            if old is None or new is None or new < old or rate is None:
                continue
            if prev.get("send_reopens") != cur.get("send_reopens"):
                continue
            retrans += new - old
            sent_bytes += rate * 1e6 * max(0, cur["t_s"] - prev["t_s"])
        # Umbral orientativo por volumen durante el tramo. Un timeout aislado no explica media hora.
        if sent_bytes > 0 and retrans >= 0.01 * sent_bytes:
            return ("bytes retransmitidos equivalentes al %.1f%% del volumen enviado" %
                    (100 * retrans / sent_bytes), "loss")
        windows = [r for r in seg if (r.get("tcp_sndwnd") or 0) > 0
                   and (r.get("tcp_inflight") or 0) > 0 and r.get("tcp_cwnd") is not None]
        full = sum(r["tcp_inflight"] >= 0.9 * r["tcp_sndwnd"] and r["tcp_cwnd"] >= r["tcp_sndwnd"]
                   for r in windows)
        if len(windows) >= max(5, len(seg) / 2) and full >= 0.8 * len(windows):
            return ("los bytes en vuelo alcanzaron el 90%% de la ventana anunciada en %.0f%% de las "
                    "muestras TCP activas (con ventana de congestión suficiente en esos casos)" % (100 * full / len(windows)),
                    "window")
        if m(seg, "cpu_pct") is not None and m(seg, "cpu_pct") > 90:
            return ("la CPU del programa iba al límite", "pc")
        if p1 is None and r1 is None:
            return ("enviaba sin parar pero faltan datos de ping/TCP para saber por qué", "unknown")
        return ("enviaba sin parar y no cambió el ping, ni el Wi-Fi, ni hubo pérdidas", "console")
    return ("no queda claro: ni esperaba a la descarga ni enviaba sin parar", "unknown")



class _Diag:
    """Diagnóstico de velocidad: cada 15 s deja en el registro una línea con lo que limita la descarga
    (conexiones, velocidad por conexión, rechazos del servidor, conexiones lentas, disco, CPU, la consola)."""

    def __init__(self, log, every=15.0):
        self.log = log or (lambda m: None)
        self.every = every
        self.lock = threading.Lock()
        self.bytes = 0
        self.chunks = 0
        self.chunk_t = 0.0
        self.kinds = {}
        self.slow = 0
        self.write_t = 0.0
        self.t = time.time()
        self.cpu = time.process_time()
        self.stop = threading.Event()

    def wrap(self, meter):
        def m(n):
            with self.lock:
                self.bytes += n
            REC.add("dl", n)
            meter(n)
        return m

    def kind(self, k):
        with self.lock:
            self.kinds[k] = self.kinds.get(k, 0) + 1

    def chunk(self, secs):
        with self.lock:
            self.chunks += 1
            self.chunk_t += secs

    def start(self, extra):
        def run():
            while not self.stop.wait(self.every):
                try:
                    self.line(extra())
                except Exception:
                    pass
        threading.Thread(target=run, daemon=True).start()

    def line(self, extra):
        with self.lock:
            now, cpu = time.time(), time.process_time()
            dt = max(0.001, now - self.t)
            rate = self.bytes / dt / 1e6
            per = (self.chunk_t / self.chunks) if self.chunks else 0
            parts = ["📊 %.1f MB/s" % rate]
            if extra.get("conns"):
                a, act, cei, mx = extra["conns"]
                parts.append("conexiones %d en uso de %d permitidas (techo %d de %d)" % (act, a, cei, mx))
                if act:
                    parts.append("%.2f MB/s por conexión" % (rate / act))
            if self.chunks:
                parts.append("%d trozos, %.1f s cada uno" % (self.chunks, per))
            if self.kinds:
                parts.append("problemas del servidor: " + ", ".join("%s ×%d" % kv for kv in sorted(self.kinds.items())))
            if self.slow:
                parts.append("conexiones lentas cambiadas ×%d" % self.slow)
            if self.write_t > 0.05:
                parts.append("escribiendo en disco %.0f%% del tiempo" % min(100, self.write_t / dt * 100))
            parts.append("CPU del programa %.0f%% de un núcleo" % ((cpu - self.cpu) / dt * 100))
            if extra.get("ready") is not None:
                r, w = extra["ready"][:2]
                head = extra["ready"][2] if len(extra["ready"]) > 2 else None
                if head is False and r:
                    why = " → el siguiente trozo aún no ha llegado (una conexión lenta retiene a las demás)"
                elif r >= 0.8 * w and head is not False:
                    why = " → el freno es el envío a la consola"
                elif r <= 1:
                    why = " → el freno es la descarga"
                else:
                    why = ""
                parts.append("trozos listos esperando %d de %d" % (r, w) + why)
            self.bytes = self.chunks = 0
            self.chunk_t = self.write_t = 0.0
            self.kinds = {}
            self.slow = 0
            self.t, self.cpu = now, cpu
        self.log(" · ".join(parts))


def _merge_iv(iv):
    out = []
    for a, b in sorted(iv):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _retry_after(e):
    try:
        v = e.headers.get("Retry-After") if getattr(e, "headers", None) else None
        return max(1.0, min(60.0, float(v))) if v else 0.0
    except Exception:
        return 0.0


def segmented_to_file(url, path, size, cfg, cancel, meter, progress=None, log=None, prefix=0):
    """Descarga a un archivo como Free Download Manager: el archivo se reparte en tramos grandes y cada conexión
    baja SU tramo con una sola petición larga, escribiendo en su sitio según llega (TCP coge toda la velocidad y
    el servidor ve pocas peticiones, así que no se enfada con 429). Cuando una conexión acaba, parte por la mitad
    el tramo que más le falta a otra y se queda con la segunda mitad. Una conexión que se queda lenta se corta y
    se vuelve a abrir. Recuerda lo bajado (path + ".trozos") para seguir donde iba. progress(bytes_hechos)."""
    log = log or (lambda m: None)
    diag = _Diag(log)
    meter = diag.wrap(meter)
    if REC.arm(cfg):
        REC.set_meta(limited=bool(host_conn_cap(url)))
    MIN = 2 * MiB                       # tramo mínimo que merece la pena partir
    base = max(1, int(cfg.get("streams", 8)))
    cap = 2                    # se empieza con 2 y se va sumando, sin avalancha inicial de peticiones
    workers = max(base, RAMP_MAX)
    ramp = True
    mapf = path + ".trozos"
    done_iv = []
    try:
        with open(mapf, encoding="utf-8") as fh:
            m = json.load(fh)
        if m.get("size") == size:
            if m.get("v") == 2:
                done_iv = [[int(a), int(b)] for a, b in m.get("done") or []]
            elif m.get("chunk"):
                ck = int(m["chunk"])
                done_iv = [[int(a) * ck, min(size, (int(b) + 1) * ck)] for a, b in m.get("done") or []]
    except Exception:
        pass
    if prefix and not done_iv:
        done_iv = [[0, int(prefix)]]
    if not os.path.isfile(path):
        open(path, "wb").close()
        done_iv = []
    done_iv = _merge_iv([[max(0, a), min(size, b)] for a, b in done_iv if b > a])
    # lo que falta: los huecos
    segs, pos = [], 0
    for a, b in done_iv + [[size, size]]:
        if a > pos:
            segs.append({"p": pos, "e": a, "busy": False})
        pos = max(pos, b)
    cond = threading.Condition()
    flock = threading.Lock()
    st = {"allowed": cap if ramp else workers, "ceiling": workers, "ramp_t": time.time(), "trouble_t": 0.0,
          "active": 0, "error": None, "saved_t": 0.0, "fails": 0, "pause_until": 0.0,
          "done": sum(b - a for a, b in done_iv)}
    rates = {}                          # conexión -> MB/s de su petición actual

    def save(force=False):
        now = time.time()
        if not force and now - st["saved_t"] < 2:
            return
        st["saved_t"] = now
        done_iv[:] = _merge_iv(done_iv)
        try:
            tmp = mapf + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"v": 2, "size": size, "done": done_iv}, fh)
            os.replace(tmp, mapf)
        except OSError:
            pass

    def trouble(kind, wait=0.0):
        diag.kind(kind)
        with cond:
            now = time.time()
            if wait:
                st["pause_until"] = max(st["pause_until"], now + wait)
            if st["allowed"] > 1 and now - st["trouble_t"] > 10:
                st["allowed"] -= 1
                st["trouble_t"] = now
                st["ceiling"] = max(1, st["allowed"])
                log("El servidor va con problemas (%s): bajo a %d conexiones" % (kind, st["allowed"]))

    def grow():
        now = time.time()
        if st["ceiling"] < workers and st["trouble_t"] and now - st["trouble_t"] > 90 and now - st["ramp_t"] > 90:
            st["ceiling"] += 1        # cada minuto y medio sin problemas se vuelve a probar una más
        step = 0.5 if st["allowed"] < 8 else 1.5
        if st["allowed"] < st["ceiling"] and now - st["ramp_t"] > step and now - st["trouble_t"] > 20:
            st["allowed"] += 1
            st["ramp_t"] = now
            if st["allowed"] == workers and ramp:
                log("El servidor aguanta %d conexiones" % st["allowed"])
            cond.notify_all()

    def pick():
        """(con cond) un tramo libre, o la segunda mitad del tramo que más le falta a otra conexión."""
        free = [g for g in segs if not g["busy"] and g["e"] - g["p"] > 0]
        if free:
            g = min(free, key=lambda g: g["p"])
            g["busy"] = True
            return g
        busy = [g for g in segs if g["busy"] and g["e"] - g["p"] >= 2 * MIN]
        if not busy:
            return None
        g = max(busy, key=lambda g: g["e"] - g["p"])
        mid = g["p"] + (g["e"] - g["p"]) // 2
        n = {"p": mid, "e": g["e"], "busy": True}
        g["e"] = mid
        segs.append(n)
        return n

    def worker(wid):
        while True:
            with cond:
                while True:
                    grow()
                    if st["error"] is not None or cancel.is_set():
                        return
                    if st["done"] >= size:
                        return
                    if st["active"] < st["allowed"] and time.time() >= st["pause_until"]:
                        g = pick()
                        if g is not None:
                            break
                        if not any(x["busy"] for x in segs):
                            return
                    cond.wait(0.5)
                st["active"] += 1
            ok = run(wid, g)
            with cond:
                st["active"] -= 1
                g["busy"] = False
                rates.pop(wid, None)
                if g["p"] >= g["e"] and g in segs:
                    segs.remove(g)
                cond.notify_all()
            if ok is False:
                cancel.wait(min(20, 2 ** min(5, st["fails"])))

    def run(wid, g):
        """Baja el tramo g con una petición; devuelve True si fue bien, False si hay que esperar un poco."""
        with cond:
            a, e = g["p"], g["e"]
        if a >= e:
            return True
        t0 = time.time()
        got = 0
        try:
            r = _open(url, {"Range": "bytes=%d-%d" % (a, size - 1 if e >= size else e - 1)}, timeout=30)
        except urllib.error.HTTPError as ex:
            code = ex.code
            if code in (429, 503, 509, 403):
                trouble("HTTP %d" % code, _retry_after(ex) or (10 if code == 429 else 3))
                with cond:
                    st["fails"] += 1
                    if st["fails"] > 40:
                        st["error"] = PipeError("El servidor rechaza la descarga (HTTP %d)" % code)
                return False
            with cond:
                st["fails"] += 1
                if st["fails"] > 12 or code in (404, 410):
                    st["error"] = PipeError("No se puede bajar (HTTP %d)" % code)
            return False
        except Exception:
            trouble("corte")
            with cond:
                st["fails"] += 1
                if st["fails"] > 30:
                    st["error"] = PipeError("La conexión con el servidor falla una y otra vez")
            return False
        try:
            if r.status != 206 and not (r.status == 200 and a == 0):
                with cond:
                    st["error"] = PipeError("El servidor no deja bajar a trozos")
                return True
            pos = a
            while not cancel.is_set():
                with cond:
                    lim = g["e"]
                if pos >= lim:
                    break
                piece = r.read(min(512 * 1024, lim - pos))
                if not piece:
                    break
                with cond:
                    lim = g["e"]                 # otra conexión ha podido quedarse con el final
                if pos + len(piece) > lim:
                    piece = piece[:max(0, lim - pos)]
                if piece:
                    tw = time.time()
                    with flock:
                        fh_out.seek(pos)
                        fh_out.write(piece)
                    diag.write_t += time.time() - tw
                    meter(len(piece))
                    with cond:
                        done_iv.append([pos, pos + len(piece)])
                        pos += len(piece)
                        g["p"] = pos
                        st["done"] += len(piece)
                        st["fails"] = 0
                        got += len(piece)
                        el = time.time() - t0
                        rates[wid] = got / max(0.5, el)
                        dn = st["done"]
                        save()
                        # ¿esta conexión se arrastra comparada con las demás? se corta y se vuelve a abrir
                        slow = False
                        if el > 12 and len(rates) >= 3:
                            others = sorted(v for k, v in rates.items() if k != wid)
                            med = others[len(others) // 2]
                            slow = rates[wid] < 0.2 * med
                    if progress:
                        progress(dn)
                    if slow:
                        diag.slow += 1
                        return True
            diag.chunk(time.time() - t0)
            return True
        except Exception:
            trouble("corte")
            with cond:
                st["fails"] += 1
            return False
        finally:
            try:
                r.close()
            except Exception:
                pass

    if ramp:
        log("Empiezo con %d conexiones y subo hasta %d mientras el servidor lo aguante" % (cap, workers))
    if progress:
        progress(st["done"])
    fh_out = open(path, "r+b")
    diag.start(lambda: {"conns": (st["allowed"], st["active"], st["ceiling"], workers)})
    REC.probe("dl", lambda: {"conn_active": st["active"], "conn_allowed": st["allowed"], "conn_ceiling": st["ceiling"]})
    threads = [threading.Thread(target=worker, args=(k,), daemon=True) for k in range(workers)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            while t.is_alive():
                t.join(0.5)
    finally:
        diag.stop.set()
        REC.unprobe("dl")
        with cond:
            save(force=True)
        with flock:
            try:
                fh_out.close()
            except OSError:
                pass
    if cancel.is_set():
        raise Cancelled()
    if st["error"] is not None:
        raise st["error"]
    if st["done"] < size or _merge_iv(done_iv) != [[0, size]]:
        raise PipeError("La descarga se ha quedado a medias: pulsa Reintentar (sigue donde iba)")
    with open(path, "r+b") as fh:
        fh.truncate(size)
    try:
        os.remove(mapf)
    except OSError:
        pass
    return size


class _Limiter:
    """Limite de velocidad comun a todos los envios (bytes/s; 0 = sin limite)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.t = time.time()
        self.allow = 0.0

    def take(self, n, rate):
        if not rate or rate <= 0:
            return
        while True:
            with self.lock:
                now = time.time()
                self.allow = min(float(rate), self.allow + (now - self.t) * rate)
                self.t = now
                if self.allow >= min(n, rate):
                    self.allow -= n
                    return
                wait = (min(n, rate) - self.allow) / rate
            time.sleep(min(wait, 0.5))


LIMITER = _Limiter()


RAMP_MAX = 16      # hasta cuántas conexiones se sube con los alojamientos que van sumando


_RANGE_RAMP_RECOVERY = 20
_RANGE_CEILING_RECOVERY = 90
_RANGE_FIXED_RECOVERY = 120


def _ranged(url, start, end, cfg, cancel, meter):
    chunk = max(1, int(cfg.get("chunk_mb", 8))) * MiB
    workers = max(1, int(cfg.get("streams", 8)))
    log = cfg.get("_log") or (lambda m: None)
    diag = _Diag(cfg.get("_log"))
    meter = diag.wrap(meter)
    cap = host_conn_cap(url)
    if REC.arm(cfg):
        REC.set_meta(limited=bool(cap))
    chunk = max(chunk, 8 * MiB)      # menos peticiones: los servidores castigan muchas peticiones seguidas (429)
    if cap:
        # como un gestor de descargas: se va subiendo (hasta 16) mientras el servidor lo aguante
        workers = max(workers, RAMP_MAX)
    ramp = bool(cap and workers > cap)
    if ramp:
        log("Este alojamiento puede limitar las conexiones: empiezo con %d y subo hasta %d si lo aguanta"
            % (cap, workers))
    can_hedge = True      # con todos: un trozo atascado no puede parar el envío entero
    window = max(workers + 1, int(cfg.get("buffer_mb", 256)) * MiB // chunk)
    if cap:
        window = max(window, 2 * workers + 2)   # que un trozo lento no deje paradas a las demás conexiones
    total = int(math.ceil((end - start) / float(chunk)))
    results = {}
    cond = threading.Condition()
    state = {"next_task": 0, "next_start": 0, "needed": 0, "error": None, "stop": False,
             "allowed": cap if ramp else workers, "active": 0, "trouble_t": 0.0,
             "ceiling": workers, "ramp_t": time.time(), "last_error": 0.0}

    def trouble(kind):
        """El servidor da problemas (403, 429, 503, cortes): usar una conexion menos."""
        diag.kind(kind)
        with cond:
            now = time.time()
            state["last_error"] = now
            too_many = "429" in kind or "503" in kind
            # cuántas conexiones a la vez ha aceptado el servidor hace poco: un 429 no baja de ahí
            proven = state.get("proven", 0) if now - state.get("proven_t", 0) < 60 else 0
            full = state["active"] >= state["allowed"]
            if too_many:
                # con todas las conexiones en uso, el 429 es por «demasiadas a la vez»: quitando una se arregla y
                # basta una pausa corta. Si llega con conexiones libres, es «vas muy deprisa»: todos esperan más.
                # (si ya aceptó esas mismas conexiones a la vez hace poco, es un rechazo pasajero: pausa corta)
                short = full or (proven and state["allowed"] <= proven)
                state["pause_until"] = max(state.get("pause_until", 0), now + (2 if short else 8))
                state["calm_t"] = now
            if state["allowed"] > 1 and (not too_many or state["allowed"] > proven) and (
                    now - state["trouble_t"] > 10 or (too_many and full)):
                # un 429/503 con todas las conexiones en uso = una conexión de más: se quita ya, no una cada 10 s
                state["allowed"] -= 1
                state["trouble_t"] = now
                if ramp and kind.startswith("HTTP"):
                    # el alojamiento ha dicho que no (403/429/503/509): de momento no pasar de aquí.
                    # Un corte suelto de la red no cuenta: antes eso dejaba el techo bajo para siempre.
                    state["ceiling"] = max(1, state["allowed"])
                log("El servidor va con problemas (%s): bajo a %d conexiones" % (kind, state["allowed"]))

    use_ka = _KeepAlive.usable(url)

    def worker():
        ka = _KeepAlive() if use_ka else None
        try:
            _worker(ka)
        finally:
            if ka is not None:
                ka.close()

    def grow():
        """(con cond cogido) sumar conexiones: rápido al principio, con calma después, como FDM."""
        now = time.time()
        if ramp:
            if (state["ceiling"] < workers and state["trouble_t"] and now - state["last_error"] > _RANGE_CEILING_RECOVERY
                    and now - state["ramp_t"] > _RANGE_CEILING_RECOVERY):
                state["ceiling"] += 1      # cada minuto y medio sin problemas se vuelve a probar una más
            step = 0.5 if state["allowed"] < 8 else 1.5
            if (state["allowed"] < state["ceiling"] and now - state["ramp_t"] > step
                    and now - state["last_error"] > _RANGE_RAMP_RECOVERY):
                state["allowed"] += 1
                state["ramp_t"] = now
                if state["allowed"] == state["ceiling"]:
                    log("El alojamiento aguanta %d conexiones" % state["allowed"])
                cond.notify_all()
        elif (state["allowed"] < workers and state["trouble_t"]
                and now - max(state["last_error"], state["trouble_t"]) > _RANGE_FIXED_RECOVERY):
            state["allowed"] += 1
            state["trouble_t"] = now

    def _worker(ka):
        while True:
            with cond:
                i = state["next_task"]
                if i >= total or state["stop"] or cancel.is_set():
                    return
                state["next_task"] += 1
                while not state["stop"] and not cancel.is_set():
                    grow()
                    if (i == state["next_start"] and i < state["needed"] + window and state["active"] < state["allowed"]
                            and not state.get("waiting") and time.time() >= state.get("pause_until", 0)):
                        break
                    cond.wait(0.5)
                if state["stop"] or cancel.is_set():
                    return
                state["next_start"] += 1
                started[i] = time.time()
                state["active"] += 1
                cond.notify_all()
            try:
                fetch(i, ka=ka)
            finally:
                with cond:
                    state["active"] -= 1
                    cond.notify_all()

    def accepted(d):
        with cond:
            state["recv"] = state.get("recv", 0) + d
            if d > 0:
                now = time.time()
                if state["recv"] >= state.get("proven", 0) or now - state.get("proven_t", 0) > 60:
                    state["proven"] = state["recv"]
                    state["proven_t"] = now

    def wait_turn():
        """(sin cond) una conexión rechazada por el servidor suelta su hueco y espera a que haya sitio."""
        with cond:
            state["active"] -= 1
            state["waiting"] = state.get("waiting", 0) + 1   # tiene prioridad: su trozo va antes que los nuevos
            cond.notify_all()
            try:
                while not state["stop"] and not cancel.is_set():
                    grow()
                    if state["active"] < state["allowed"] and time.time() >= state.get("pause_until", 0):
                        break
                    cond.wait(0.5)
            finally:
                state["waiting"] -= 1
            state["active"] += 1
            if state["stop"] or cancel.is_set():
                raise Cancelled()

    def reopened():
        with diag.lock:
            diag.slow += 1
        log("Descarga: conexión HTTP renovada tras dos trozos lentos")
        REC.add("renewed", 1)

    def fetch(i, hedge=False, ka=None):
        a = start + i * chunk
        b = min(end, a + chunk) - 1
        t0 = time.time()

        def too_slow(got, el):
            # una conexión que se arrastra frena todo el envío (va en orden): se cambia por otra
            if el < 8 or len(durations) < 6:
                return False
            med = sorted(durations)[len(durations) // 2]
            return got / el < 0.25 * (chunk / max(0.05, med)) and el > 2.5 * med
        try:
            for attempt in range(4):
                try:
                    data = _fetch_range(url, a, b, cancel, meter, on_trouble=trouble, ka=ka,
                                        slow=too_slow if attempt < 3 else None, on_reopen=reopened,
                                        wait_turn=None if hedge else wait_turn, accepted=accepted)
                    break
                except SlowConn:
                    diag.slow += 1
                    if ka is not None:
                        ka.close()
                    with cond:
                        if i < state["needed"] or i in results:
                            return            # la otra copia ya llegó
        except Exception as e:
            with cond:
                # si es la copia de rescate, o el original ya llego, no es grave
                if not hedge and i >= state["needed"] and i not in results:
                    state["error"] = e
                cond.notify_all()
            return
        diag.chunk(time.time() - t0)
        with cond:
            durations.append(time.time() - t0)
            del durations[:-32]
            if i >= state["needed"] and i not in results:
                results[i] = data
            cond.notify_all()

    started = {}
    durations = []
    hedged = set()
    threads = [threading.Thread(target=worker, daemon=True) for _ in range(min(workers, total))]
    if cfg.get("_log"):
        diag.start(lambda: {"conns": (state["allowed"], state["active"], state.get("ceiling", workers), workers),
                            "ready": (len(results), window, state["needed"] in results)})
    REC.probe("dl", lambda: {"conn_active": state["active"], "conn_allowed": state["allowed"],
                             "conn_ceiling": state.get("ceiling", workers), "ready": len(results), "window": window,
                             "head_ready": 1 if state["needed"] in results else 0})
    for t in threads:
        t.start()
    try:
        for i in range(total):
            with cond:
                while i not in results:
                    if state["error"] is not None:
                        raise state["error"]
                    if cancel.is_set():
                        raise Cancelled()
                    # Un trozo atascado frena todo el envio a la PS5: si tarda mucho
                    # mas de lo normal, se pide otra vez por otra conexion y gana
                    # la que llegue antes (como hacen los gestores de descargas).
                    if (can_hedge and i in started and i not in hedged and durations
                            and time.time() - state.get("calm_t", 0) > 60):
                        typical = sorted(durations)[len(durations) // 2]
                        if time.time() - started[i] > max(4.0, 3 * typical):
                            hedged.add(i)
                            threading.Thread(target=fetch, args=(i, True), daemon=True).start()
                    cond.wait(0.5)
                data = results.pop(i)
                started.pop(i, None)
                hedged.discard(i)
                state["needed"] = i + 1
                cond.notify_all()
            yield data
    finally:
        diag.stop.set()
        REC.unprobe("dl")
        with cond:
            state["stop"] = True
            cond.notify_all()


def stamp_changed(old, new):
    """True si dos huellas dicen claramente que el archivo remoto es otro."""
    if not old or not new:
        return False
    if old.get("size", -1) >= 0 and new.get("size", -1) >= 0 and old["size"] != new["size"]:
        return True
    if old.get("etag") and new.get("etag"):
        return old["etag"] != new["etag"]
    if old.get("lastmod") and new.get("lastmod"):
        return old["lastmod"] != new["lastmod"]
    return False


class FileSource:
    kind = "file"

    def __init__(self, path):
        self.path = path.strip().strip('"')
        self.original = self.path
        self.name = safe_name(os.path.basename(self.path))
        self.size = -1
        self.ranges = True

    def probe(self):
        if not os.path.isfile(self.path):
            raise PipeError("No existe el archivo: %s" % self.path)
        self.size = os.path.getsize(self.path)
        return self

    def stream(self, offset, cfg, cancel, meter):
        with open(self.path, "rb") as f:
            f.seek(offset)
            while True:
                if cancel.is_set():
                    raise Cancelled()
                data = f.read(4 * MiB)
                if not data:
                    return
                meter(len(data))
                yield data


class FolderSource:
    """Una carpeta del PC: se manda entera, archivo a archivo, conservando la estructura."""
    kind = "folder"

    def __init__(self, path):
        self.path = os.path.abspath(path.strip().strip('"'))
        self.original = self.path
        self.name = safe_name(os.path.basename(self.path.rstrip("\\/")) or "carpeta")
        self.size = -1
        self.ranges = True
        self.files = []      # [(ruta relativa con /, tamano)]
        self.dirs = []

    def probe(self):
        if not os.path.isdir(self.path):
            raise PipeError("No existe la carpeta: %s" % self.path)
        files, dirs = [], []
        for root, ds, fs in os.walk(self.path):
            ds.sort()
            rel_root = os.path.relpath(root, self.path).replace("\\", "/")
            rel_root = "" if rel_root == "." else rel_root
            for d in ds:
                dirs.append((rel_root + "/" + d).lstrip("/"))
            for f in sorted(fs):
                full = os.path.join(root, f)
                try:
                    files.append(((rel_root + "/" + f).lstrip("/"), os.path.getsize(full)))
                except OSError:
                    pass
        self.files, self.dirs = files, dirs
        self.size = sum(sz for _, sz in files)
        return self


class FtpSource:
    """Un archivo en otro servidor FTP (un NAS, por ejemplo): ftp://usuario:clave@host:puerto/ruta"""
    kind = "url"

    def __init__(self, url):
        self.original = url.strip()
        u = urllib.parse.urlparse(self.original)
        self.host = u.hostname or ""
        self.port = u.port or 21
        self.user = urllib.parse.unquote(u.username or "anonymous")
        self.pw = urllib.parse.unquote(u.password or "")
        self.path = urllib.parse.unquote(u.path or "/")
        self.name = safe_name(posixpath.basename(self.path) or "archivo")
        self.size = -1
        self.ranges = True

    def _connect(self):
        f = ftplib.FTP()
        f.encoding = "utf-8"
        f.connect(self.host, self.port, timeout=30)
        f.login(self.user, self.pw)
        f.set_pasv(True)
        f.voidcmd("TYPE I")
        return f

    def probe(self):
        try:
            f = self._connect()
        except Exception as e:
            raise PipeError("No puedo conectar con el FTP %s:%s (%s)" % (self.host, self.port, e))
        try:
            s = Ftp.size(f, self.path)
            if s is None:
                raise PipeError("No existe en el FTP: %s" % self.path)
            self.size = s
        finally:
            try:
                f.quit()
            except Exception:
                pass
        return self

    def stream(self, offset, cfg, cancel, meter):
        tries = 0
        while True:
            f = None
            try:
                f = self._connect()
                conn = f.transfercmd("RETR " + self.path, rest=offset or None)
                with conn:
                    while True:
                        if cancel.is_set():
                            raise Cancelled()
                        data = conn.recv(MiB)
                        if not data:
                            break
                        offset += len(data)
                        tries = 0
                        meter(len(data))
                        yield data
                try:
                    f.voidresp()
                except Exception:
                    pass
                if self.size >= 0 and offset < self.size:
                    raise PipeError("el FTP corto la descarga")
                return
            except (Cancelled, GeneratorExit):
                raise
            except Exception as e:
                tries += 1
                if tries > int(cfg.get("retries", 8)):
                    raise PipeError("Fallo al leer del FTP %s: %s" % (self.host, e))
                time.sleep(min(30, 2 * tries))
            finally:
                if f is not None:
                    try:
                        f.close()
                    except Exception:
                        pass


def _smb_parts(text):
    """smb://servidor/carpeta/resto o \\\\servidor\\carpeta\\resto -> (servidor, carpeta, [resto...]) o None."""
    m = re.match(r"(?i)^smb://(?:[^@/]*@)?([^/]+)/([^/]+)/?(.*)$", text)
    if not m and not sys.platform.startswith("win"):
        m = re.match(r"^\\\\([^\\/]+)[\\/]([^\\/]+)[\\/]?(.*)$", text)
    if not m:
        return None
    rest = [urllib.parse.unquote(x) for x in re.split(r"[\\/]+", m.group(3)) if x]
    return m.group(1), urllib.parse.unquote(m.group(2)), rest


def smb_path(text, mount=True):
    """Una carpeta compartida de la red (SMB: Windows, Samba, casi todos los NAS) como ruta normal del PC.
    Windows la abre directamente (\\\\servidor\\carpeta, con el usuario guardado en el Explorador); en macOS y Linux se
    usa donde esté montada y, si no lo está, se pide al sistema que la monte (él pregunta usuario y contraseña).
    Devuelve la ruta o lanza PipeError con lo que hay que hacer."""
    parts = _smb_parts(text)
    if not parts:
        return text
    host, share, rest = parts
    if sys.platform.startswith("win"):
        return "\\\\" + "\\".join([host, share] + rest)
    def find():
        try:                                                       # montada con mount/cifs o por el Finder
            with open("/proc/mounts") as fh:
                for ln in fh:
                    f = ln.split()
                    if len(f) > 2 and f[2] in ("cifs", "smb3", "smbfs") and \
                            f[0].replace("\\040", " ").lower().rstrip("/") == ("//%s/%s" % (host, share)).lower():
                        return f[1].replace("\\040", " ")
        except OSError:
            pass
        if sys.platform == "darwin":
            try:
                out = subprocess.run(["mount"], capture_output=True, text=True, timeout=5).stdout
                for ln in out.splitlines():
                    mm = re.match(r"^//(?:[^@]*@)?([^/]+)/(.+?) on (.+?) \(smbfs", ln)
                    if mm and mm.group(1).lower() == host.lower() and urllib.parse.unquote(mm.group(2)).lower() == share.lower():
                        return mm.group(3)
            except Exception:
                pass
        g = "/run/user/%d/gvfs" % os.getuid() if hasattr(os, "getuid") else ""
        if g and os.path.isdir(g):                                 # escritorios Linux (Archivos/Nautilus, Dolphin...)
            for d in os.listdir(g):
                if d.lower() == ("smb-share:server=%s,share=%s" % (host, share)).lower():
                    return os.path.join(g, d)
        return ""
    base = find()
    if not base and mount:
        url = "smb://%s/%s" % (host, urllib.parse.quote(share))
        try:
            if sys.platform == "darwin":
                subprocess.run(["osascript", "-e", 'mount volume "%s"' % url], capture_output=True, timeout=120)
            elif shutil.which("gio"):
                subprocess.run(["gio", "mount", url], capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
        except Exception:
            pass
        base = find()
    if not base:
        raise PipeError("No puedo abrir la carpeta compartida %s en %s. Ábrela una vez en tu explorador de archivos "
                        "(con su usuario y contraseña) y vuelve a probar." % (share, host))
    return os.path.join(base, *rest)


def make_source(text):
    text = text.strip().strip('"')
    if re.match(r"^https?://", text, re.I):
        return UrlSource(text)
    if re.match(r"^ftp://", text, re.I):
        return FtpSource(text)
    text = smb_path(text)
    if os.path.isdir(text):
        return FolderSource(text)
    return FileSource(text)


_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep",
                                       "oct", "nov", "dec"), 1)}


def _list_mode(perm):
    """'drwxr-xr-x' -> 0o755 (None si no se entiende)."""
    if len(perm) < 10:
        return None
    m = 0
    for i, ch in enumerate(perm[1:10]):
        if ch not in "-":
            m |= 1 << (8 - i)
    return m


def _list_mtime(mon, day, yt):
    import time as _t
    try:
        mo = _MONTHS[mon[:3].lower()]
        d = int(day)
        if ":" in yt:
            hh, mm = (int(x) for x in yt.split(":"))
            now = _t.localtime()
            y = now.tm_year if (mo, d) <= (now.tm_mon, now.tm_mday) else now.tm_year - 1
        else:
            y, hh, mm = int(yt), 0, 0
        return int(_t.mktime((y, mo, d, hh, mm, 0, 0, 0, -1)))
    except Exception:
        return None


def ftp_listdir(f, path):
    """[(nombre, {"type": "file"|"dir", "size": int, "mtime": int|None, "mode": int|None})].
    Usa MLSD tal cual (sin OPTS MLST: ftpsrv responde "504 Option not supported") y, si el
    servidor no tiene MLSD, LIST. Lanza ftplib.error_perm 550 si la carpeta no existe."""
    import time as _t
    out = []
    # Primero se entra en la carpeta y se lista "lo de aqui": ftpsrv no hace caso a la ruta de
    # MLSD/LIST y devolvia la carpeta actual (la raiz de la PS5). Si no existe, CWD da 550.
    f.cwd(path)
    try:
        lines = []
        f.retrlines("MLSD", lines.append)
        for ln in lines:
            facts_s, _, name = ln.partition(" ")
            if not name or name in (".", ".."):
                continue
            facts = {}
            for kv in facts_s.split(";"):
                k, _, v = kv.partition("=")
                if k:
                    facts[k.lower()] = v
            t = facts.get("type", "").lower()
            if t not in ("file", "dir"):
                continue
            mt = facts.get("modify")
            try:
                mt = int(_t.mktime(_t.strptime(mt[:14], "%Y%m%d%H%M%S"))) if mt else None
            except Exception:
                mt = None
            mode = facts.get("unix.mode")
            try:
                mode = int(mode, 8) if mode else None
            except ValueError:
                mode = None
            try:
                size = int(facts.get("size") or 0)
            except ValueError:
                size = 0
            out.append((name, {"type": t, "size": size, "mtime": mt, "mode": mode}))
        return out
    except ftplib.error_perm as e:
        if str(e).startswith("550"):
            raise
    finally:
        try:
            f.voidcmd("TYPE I")
        except Exception:
            pass
    # servidor sin MLSD: LIST al estilo "ls -l"
    lines = []
    try:
        f.retrlines("LIST", lines.append)
    finally:
        try:
            f.voidcmd("TYPE I")
        except Exception:
            pass
    for ln in lines:
        parts = ln.split(None, 8)
        if len(parts) < 9 or parts[8] in (".", ".."):
            continue
        kind = "dir" if ln.startswith("d") else ("file" if ln.startswith("-") else None)
        if not kind:
            continue
        try:
            size = int(parts[4])
        except ValueError:
            size = 0
        out.append((parts[8], {"type": kind, "size": size, "mtime": _list_mtime(parts[5], parts[6], parts[7]),
                               "mode": _list_mode(parts[0])}))
    return out


def ftp_sizes(f, path):
    """{nombre: tamano} de los archivos de una carpeta remota (None si no existe)."""
    try:
        return _ftp_sizes(f, path)
    finally:
        try:
            f.voidcmd("TYPE I")     # MLSD/LIST dejan la conexion en ASCII y REST fallaria
        except Exception:
            pass


def _ftp_sizes(f, path):
    try:
        ents = ftp_listdir(f, path)
    except ftplib.error_perm:
        return None
    return {n: x["size"] for n, x in ents if x["type"] == "file"}


SAMPLE = 64 * 1024


def ftp_resync(f):
    """Al cortar una descarga a medias algunos servidores mandan una respuesta de mas (426 y luego 226),
    y la siguiente orden recibiria la respuesta equivocada. Manda un NOOP y lee hasta su 200."""
    old = None
    try:
        old = f.sock.gettimeout()
        f.sock.settimeout(5)
        f.putcmd("NOOP")
        for _ in range(4):
            line = f.getmultiline()
            if line[:3] in ("200", "500", "502"):     # 50x: no conoce NOOP, pero es su respuesta: ya está al día
                break
    except Exception:
        pass
    finally:
        try:
            f.sock.settimeout(old)
        except Exception:
            pass


def ftp_peek(f, path, offset, n):
    """Lee n bytes de un archivo de la consola desde offset, sin bajarlo entero."""
    out = bytearray()
    conn = f.transfercmd("RETR " + path, rest=offset or None)
    try:
        while len(out) < n:
            b = conn.recv(min(65536, n - len(out)))
            if not b:
                break
            out += b
    finally:
        conn.close()
    try:
        f.voidresp()
    except ftplib.Error:
        pass                      # «426 conexión cortada»: la hemos cortado nosotros
    if len(out) >= n:
        ftp_resync(f)
    return bytes(out)


def same_content(f, remote, local, size):
    """¿Los primeros `size` bytes del archivo del PC son los que hay en la consola? Los pequeños se comparan enteros; de
    los grandes, varios trozos repartidos (principio y final incluidos), que basta para distinguir dos versiones."""
    if size <= 0:
        return True
    if size <= 4 * SAMPLE:
        spots = [(0, size)]
    else:
        spots = [(int((size - SAMPLE) * k / 4), SAMPLE) for k in range(5)]
    with open(local, "rb") as fh:
        for off, n in spots:
            fh.seek(off)
            if fh.read(n) != ftp_peek(f, remote, off, n):
                return False
    return True


class SentMemo:
    """Qué archivos del PC (tamaño y fecha) se han mandado a una carpeta de la consola. Sirve para continuar un envío
    cortado sin volver a mandar nada y, a la vez, no dar por buenos los archivos de OTRA versión que pesan lo mismo."""

    def __init__(self, folder, remote_root):
        self.path = os.path.join(folder, hashlib.sha1(remote_root.encode("utf-8")).hexdigest() + ".json")
        self.lock = threading.Lock()
        self.t = time.time()
        try:
            with open(self.path, encoding="utf-8") as fh:
                self.d = dict(json.load(fh))
        except Exception:
            self.d = {}

    def same(self, rel, stamp):
        """True = es el que se mandó; False = ha cambiado; None = no se sabe."""
        old = self.d.get(rel)
        return None if old is None else list(old) == list(stamp)

    def put(self, rel, stamp):
        with self.lock:
            self.d[rel] = list(stamp)
        if time.time() - self.t > 5:
            self.save()

    def save(self):
        with self.lock:
            self.t = time.time()
            data = json.dumps(self.d)
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                with open(self.path + ".tmp", "w", encoding="utf-8") as fh:
                    fh.write(data)
                os.replace(self.path + ".tmp", self.path)
            except OSError:
                pass


KEY_FILE_RX = re.compile(r"(?i)(^|/)(eboot\.bin|param\.json|param\.sfo|[^/]+\.s?prx|[^/]+\.elf)$")


def _tree_stale(f, src, remote_root, partly, memo, log):
    """De lo que ya hay en la consola, lo que NO es lo de esta carpeta (rutas que hay que mandar enteras).
    partly: {ruta: (bytes que hay en la consola, tamaño en el PC)}."""
    if not partly:
        return set()
    stamps = {}
    for rel in partly:
        try:
            st = os.stat(os.path.join(src.path, *rel.split("/")))
            stamps[rel] = (st.st_size, st.st_mtime_ns)
        except OSError:
            pass

    def differs(rel):
        return not same_content(f, remote_root + "/" + rel, os.path.join(src.path, *rel.split("/")), partly[rel][0])
    # los archivos que identifican la versión se miran siempre (lo de la consola lo puede haber cambiado otro programa)
    keys = sorted((r for r in partly if KEY_FILE_RX.search(r)), key=lambda r: (r.count("/"), r))[:12]
    bad = {r for r in keys if differs(r)}
    if bad:
        known = {}
    else:
        known = {r: memo.same(r, stamps.get(r) or ()) for r in partly} if memo is not None else {}
    stale = bad | {r for r, v in known.items() if v is False}
    doubt = [r for r in partly if known.get(r) is None and r not in bad and r not in keys]
    if bad:
        stale |= set(doubt)
    elif doubt:
        # no se mandaron desde aquí: los que están a medias se miran todos, y de los completos hasta 150 repartidos
        half = [r for r in doubt if partly[r][0] < partly[r][1]]
        whole = [r for r in doubt if partly[r][0] == partly[r][1]]
        stale |= {r for r in half if differs(r)}
        step = max(1, len(whole) // 150)
        wrong = {r for r in whole[::step] if differs(r)}
        stale |= wrong if step == 1 or not wrong else set(whole)
    if stale:
        log("En la consola hay %d archivos de otra versión: los mando enteros, sin aprovechar lo que había" % len(stale))
    return stale


def upload_tree(cfg, src, remote_root, cancel, log, progress, workers=None, on_plan=None):
    """Manda una FolderSource a remote_root. Salta los archivos que ya estan (mismo tamano y mismo
    contenido), continua los que se cortaron (mas pequenos) y vuelve a mandar los demas.
    Usa varias conexiones a la vez (cfg parallel_files). progress(bytes_hechos, ruta_actual).
    on_plan(bytes_que_faltan), si se da, se llama tras comparar y antes de enviar nada
    (para comprobar el espacio libre); puede lanzar una excepcion para no seguir.
    Devuelve (enviados, saltados, continuados)."""
    import queue
    by_dir = {}
    for rel, size in src.files:
        d, _, n = rel.rpartition("/")
        by_dir.setdefault(d, []).append((n, size, rel))
    workers = max(1, min(4, int(workers or cfg.get("parallel_files", 2) or 1)))
    lock = threading.Lock()
    st = {"done": 0, "sent": 0, "skipped": 0, "resumed": 0, "err": None}
    tasks = queue.Queue()
    memo = SentMemo(cfg["_memo_dir"], remote_root) if cfg.get("_memo_dir") else None
    # 1) una sola conexion: crear carpetas y ver que hay ya en la consola
    w = _FtpWriter(cfg, cancel, log)
    try:
        w.mkdir(remote_root)
        for d in src.dirs:
            w.mkdir(remote_root + "/" + d)
        there = {}
        for d in sorted(by_dir):
            rdir = remote_root + ("/" + d if d else "")
            w.mkdir(rdir)
            there[d] = w._retry(lambda: ftp_sizes(w.f, rdir)) or {}
        partly = {rel: (there[d].get(name), size) for d in by_dir for name, size, rel in by_dir[d]
                  if there[d].get(name) and there[d][name] <= size}
        stale = w._retry(lambda: _tree_stale(w.f, src, remote_root, partly, memo, log))
        for d in sorted(by_dir):
            rdir = remote_root + ("/" + d if d else "")
            for name, size, rel in by_dir[d]:
                got = there[d].get(name) if rel not in stale else None
                if got == size:
                    st["skipped"] += 1
                    st["done"] += size
                    continue
                offset = got if (got is not None and 0 < got < size) else 0
                st["done"] += offset      # lo que ya habia en la consola cuenta como hecho
                tasks.put((rdir + "/" + name, rel, size, offset))
    finally:
        w.close()
    if on_plan is not None:
        on_plan(max(0, src.size - st["done"]))
    progress(st["done"], "")
    if tasks.empty():
        return 0, st["skipped"], 0

    # 2) varias conexiones subiendo archivos a la vez
    def worker():
        ww = _FtpWriter(cfg, cancel, log)
        try:
            while st["err"] is None:
                try:
                    rpath, rel, size, offset = tasks.get_nowait()
                except queue.Empty:
                    return
                if cancel.is_set():
                    raise Cancelled()
                if offset:
                    with lock:
                        st["resumed"] += 1
                    log("Continuando %s desde %s MB" % (rel, offset // MiB))
                local = os.path.join(src.path, *rel.split("/"))
                if memo is not None:
                    st_l = os.stat(local)
                    memo.put(rel, (st_l.st_size, st_l.st_mtime_ns))
                ww.begin(rpath, offset)
                pos = offset
                with open(local, "rb") as fh:
                    fh.seek(offset)
                    while True:
                        if cancel.is_set() or st["err"] is not None:
                            raise Cancelled()
                        chunk = fh.read(2 * MiB)
                        if not chunk:
                            break
                        ww.write(chunk)
                        pos += len(chunk)
                        with lock:
                            st["done"] += len(chunk)
                            d = st["done"]
                        progress(d, rel)
                ww.end(size)
                with lock:
                    st["sent"] += 1
        except Exception as e:
            with lock:
                if st["err"] is None:
                    st["err"] = e
        finally:
            ww.close()

    ths = [threading.Thread(target=worker, daemon=True) for _ in range(min(workers, tasks.qsize()))]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    if memo is not None:
        memo.save()
    if st["err"] is not None:
        if cancel.is_set() or isinstance(st["err"], Cancelled):
            raise Cancelled()
        raise st["err"]
    return st["sent"], st["skipped"], st["resumed"]


def ftp_download(cfg, remote, local, cancel, progress, size=None):
    """Baja un archivo de la PS5 al PC (continua si ya hay un .part)."""
    os.makedirs(os.path.dirname(local) or ".", exist_ok=True)
    part = local + ".part"
    retries = int(cfg.get("retries", 8))
    for attempt in range(retries + 1):
        if cancel.is_set():
            raise Cancelled()
        off = os.path.getsize(part) if os.path.isfile(part) else 0
        f = None
        try:
            f = Ftp(cfg).connect()
            with open(part, "ab") as fh:
                state = {"n": off}

                def cb(data):
                    if cancel.is_set():
                        raise Cancelled()
                    fh.write(data)
                    state["n"] += len(data)
                    progress(state["n"])
                f.retrbinary("RETR " + remote, cb, blocksize=MiB, rest=off or None)
            if size is not None and os.path.getsize(part) != size:
                raise PipeError("descarga incompleta")
            os.replace(part, local)
            return
        except Cancelled:
            raise
        except Exception as e:
            if attempt >= retries:
                raise PipeError("No pude bajar %s: %s" % (remote, e))
            time.sleep(min(30, 2 * (attempt + 1)))
        finally:
            if f is not None:
                try:
                    f.close()
                except Exception:
                    pass


def concat_stream(parts, offset, cfg, cancel, meter):
    """Lee varias fuentes como si fueran un unico archivo (para unir .001 .002 ...)."""
    base = 0
    for p in parts:
        if offset < base + p.size:
            yield from p.stream(max(0, offset - base), cfg, cancel, meter)
            offset = base + p.size
        base += p.size


# ---------------------------------------------------------------------------
# FTP de la PS5
# ---------------------------------------------------------------------------

def clean_host(text):
    """Deja solo la IP/nombre de la PS5 aunque se escriba con espacios, ftp://, puerto o
    comas: ' ftp://192,168,1,50:2121/ ' -> ('192.168.1.50', 2121)."""
    t = re.sub(r"[\s\u200b\u00a0\ufeff]+", "", str(text or ""))
    t = re.sub(r"^[a-z][a-z0-9+.-]*://", "", t, flags=re.I)
    t = t.split("/", 1)[0].split("@")[-1]
    port = None
    m = re.match(r"^(.*?):(\d{1,5})$", t)
    if m and m.group(1).count(":") == 0:
        t, port = m.group(1), int(m.group(2))
    if re.fullmatch(r"[\d,.]+", t):
        t = t.replace(",", ".")
    return t.strip(".").strip("[]"), port


def raw_mode(f):
    """ftpsrv (ps5-payload-dev) descifra al vuelo los SELF (eboot.bin, .prx, .sprx): al bajarlos
    llega el ELF de dentro, con otro tamano, y los listados tambien dan ese tamano. Su comando
    SELF lo activa/desactiva en cada conexion: lo dejamos apagado para ver los archivos tal
    cual estan. Los servidores que no lo conocen responden con error y no pasa nada.
    (Gracias a RichyMX por encontrarlo.)"""
    try:
        r = f.sendcmd("SELF")
        if "enabled" in r.lower():
            r = f.sendcmd("SELF")
        return "disabled" in r.lower()
    except ftplib.all_errors:
        return False


_FTP_TIMING = os.environ.get("PS5D_TIMING") == "1"


class _TimedFTP(ftplib.FTP):
    active = 0
    guard = threading.Lock()
    counted = False

    def connect(self, *args, **kwargs):
        start = time.perf_counter()
        try:
            response = super().connect(*args, **kwargs)
        except Exception as exc:
            print("PS5D_TIMING ftp.connect", round((time.perf_counter() - start) * 1000, 2), type(exc).__name__)
            raise
        with self.guard:
            type(self).active += 1
            self.counted = True
            active = type(self).active
        print("PS5D_TIMING ftp.connect", round((time.perf_counter() - start) * 1000, 2), active)
        return response

    def close(self):
        try:
            super().close()
        finally:
            with self.guard:
                if self.counted:
                    type(self).active -= 1
                    self.counted = False


class Ftp:
    def __init__(self, cfg):
        self.host = clean_host(cfg["ps5_ip"])[0]
        self.port = int(cfg.get("ftp_port", 2121))
        self.user = cfg.get("ftp_user") or "anonymous"
        self.pw = cfg.get("ftp_pass") or ""

    def connect(self):
        if not self.host:
            raise PipeError("Falta la IP de la PS5: ponla en Ajustes")
        f = _TimedFTP() if _FTP_TIMING else ftplib.FTP()
        f.encoding = "utf-8"
        try:
            f.connect(self.host, self.port, timeout=30)
        except socket.gaierror:
            raise PipeError("La IP de la PS5 no es valida (%s): en Ajustes escribe solo los numeros, "
                            "por ejemplo 192.168.1.50, sin ftp:// ni puerto" % self.host)
        try:
            f.login(self.user, self.pw)
            f.set_pasv(True)
            f.voidcmd("TYPE I")
            raw_mode(f)
        except BaseException:
            # si falla el inicio de sesión no se deja la conexión abierta (el FTP de la consola tiene pocas)
            try:
                f.close()
            except Exception:
                pass
            raise
        try:
            f.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except Exception:
            pass
        return f

    @staticmethod
    def size(f, path):
        try:
            s = f.size(path)
            return int(s) if s is not None else None
        except ftplib.all_errors:
            return None

    @staticmethod
    def mkdirs(f, path):
        cur = ""
        for part in [p for p in path.split("/") if p]:
            cur += "/" + part
            try:
                f.mkd(cur)
            except ftplib.error_perm:
                pass

    def call(self, fn):
        f = self.connect()
        try:
            return fn(f)
        finally:
            try:
                f.quit()
            except Exception:
                try:
                    f.close()
                except Exception:
                    pass


def _open_stor(f, part, offset):
    """Abre la conexión de datos para escribir 'part' desde 'offset' (REST+STOR, o APPE si no hay REST)."""
    if offset:
        try:
            conn = f.transfercmd("STOR " + part, rest=offset)
        except ftplib.error_perm:
            conn = f.transfercmd("APPE " + part)
    else:
        conn = f.transfercmd("STOR " + part)
    try:
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * MiB)
    except Exception:
        pass
    return conn


def _size_works(f, path):
    """¿El servidor contesta a SIZE? (213 = sí, 550 = sí pero el archivo aún no existe; 500/502 = no lo sabe)."""
    try:
        f.sendcmd("SIZE " + path)
        return True
    except ftplib.error_perm as e:
        return str(e)[:3] not in ("500", "501", "502", "504")
    except ftplib.all_errors:
        return False


class _SendStats:
    """Línea 📤 en el registro cada 15 s: lo que de verdad se envía a la consola (la 📊 mide la descarga).
    Separa el tiempo dentro de sendall (la red o la consola frenan) del tiempo esperando el siguiente trozo
    (frena la descarga)."""

    def __init__(self, log, every=15.0):
        self.log = log or (lambda m: None)
        self.every = every
        self.reopens = 0
        self._reset(time.monotonic())

    def _reset(self, now):
        self.t = now
        self.b = 0
        self.in_send = 0.0
        self.in_wait = 0.0
        self.r0 = self.reopens

    def waited(self, secs):
        REC.add("wait_s", secs)
        self.in_wait += secs
        self._maybe()

    def sent(self, n, secs):
        REC.add("send", n)
        REC.add("sendall_s", secs)
        self.b += n
        self.in_send += secs
        self._maybe()

    def _maybe(self, force=False):
        now = time.monotonic()
        dt = now - self.t
        if dt < self.every and not force:
            return
        if dt > 0.5 and self.b:
            rate = self.b / dt / 1e6
            busy = self.in_send / dt * 100
            wait = self.in_wait / dt * 100
            why = (" → el freno es la red o la consola" if busy > 70 else
                   " → el freno es la descarga" if wait > 50 else "")
            extra = (" · conexiones cambiadas ×%d" % (self.reopens - self.r0)) if self.reopens > self.r0 else ""
            self.log("📤 %.1f MB/s a la consola · enviando %.0f%% del tiempo · esperando a la descarga %.0f%%%s%s"
                     % (rate, min(100, busy), min(100, wait), extra, why))
        self._reset(now)

    def flush(self):
        if time.monotonic() - self.t > 5:
            self._maybe(force=True)


class _SendWatch:
    """Vigila la velocidad de envío a la consola. Por Wi-Fi, una conexión larga con la PS5 a veces se va
    frenando (de 50 MB/s a 8 y vuelta, sin parar) y al pausar y reanudar vuelve a ir rápida: es la
    conexión, no la red. Aquí solo se mide el tiempo que se pasa enviando (si lo que frena es la
    descarga, no cuenta) y, si lleva un rato muy por debajo de lo mejor que ha ido, se pide abrir otra.
    Si abrirla de nuevo no sirve, se deja de hacer."""
    WINDOW = 6.0        # segundos de envío que se miran cada vez
    MIN_AGE = 15.0      # una conexión recién abierta no se juzga hasta pasado este tiempo
    GAP = 30.0          # tiempo mínimo entre dos cambios de conexión
    DROP = 0.45         # "muy por debajo": menos del 45 % de lo mejor
    MIN_BEST = 12e6     # por debajo de 12 MB/s de máximo no merece la pena

    def __init__(self, log, cfg):
        self.log = log or (lambda m: None)
        self.on = bool(cfg.get("send_refresh", True))
        self.best = 0.0
        self.useless = 0
        self.count = 0
        self.last_switch = 0.0
        self.before = 0.0
        self._new()

    def _new(self):
        self.opened = time.monotonic()
        self.win_b = 0
        self.win_t = 0.0
        self.conn_best = 0.0

    def reopened(self):
        self.last_switch = time.monotonic()
        self._new()

    def sent(self, n, secs, limited):
        """Devuelve True si conviene abrir otra conexión ahora."""
        self.win_b += n
        self.win_t += secs
        if self.win_t < self.WINDOW:
            return False
        rate = self.win_b / max(1e-6, self.win_t)
        self.win_b, self.win_t = 0, 0.0
        now = time.monotonic()
        if self.before and now - self.last_switch > self.MIN_AGE:
            # ¿sirvió el último cambio? si la conexión nueva no va mejor, se cuenta como inútil
            if rate < self.before * 1.3:
                self.useless += 1
            else:
                self.useless = 0
            self.before = 0.0
        self.conn_best = max(self.conn_best, rate)
        self.best = max(self.best, rate)
        if (not self.on or limited or self.useless >= 3 or self.best < self.MIN_BEST
                or now - self.opened < self.MIN_AGE or now - self.last_switch < self.GAP
                or rate >= self.DROP * self.best):
            return False
        self.count += 1
        self.before = rate
        self.log("📶 El envío a la consola se ha frenado (%.1f MB/s, antes %.1f MB/s): abro otra conexión "
                 "y sigo desde donde iba (cambio %d)" % (rate / 1e6, self.best / 1e6, self.count))
        return True


class UploadVerificationError(PipeError):
    """El envío verificado no se puede publicar con seguridad."""


def _check_upload_target(f, path):
    try:
        size = f.size(path)
    except ftplib.error_perm as exc:
        if str(exc).startswith("550 "):
            return
        raise UploadVerificationError("No se pudo comprobar el destino con SIZE: %s" % exc) from exc
    if size is not None:
        raise UploadVerificationError("Ya existe un archivo en el destino de la PS5: %s" % path)
    raise UploadVerificationError("La PS5 no devolvió un tamaño válido para el destino.")


def upload(cfg, remote_final, total, make_iter, progress, cancel, log, resume=True, *,
           verify=None, staging=None, local=None):
    """Envia un flujo a remote_final. Escribe en .ps5part y renombra al final.

    make_iter(offset) devuelve un iterador de bytes desde 'offset'.
    progress(done_bytes) recibe el total enviado.
    Si se corta la conexion, reconecta y continua desde lo que ya hay en la PS5.
    local: ruta en el PC, si es un archivo del PC: lo que ya hay en la consola solo se aprovecha si es el mismo (puede
    ser otra versión con el mismo nombre y el mismo tamaño).
    """
    ftp = Ftp(cfg)
    REC.arm(cfg)
    part = staging or remote_final + ".ps5part"
    retries = int(cfg.get("retries", 8))
    attempt = 0
    while True:
        if cancel.is_set():
            raise Cancelled()
        f = None
        offset = sent = 0
        try:
            f = ftp.connect()
            Ftp.mkdirs(f, remote_final.rsplit("/", 1)[0])
            if verify is not None:
                _check_upload_target(f, remote_final)
            elif total >= 0 and Ftp.size(f, remote_final) == total and (
                    same_content(f, remote_final, local, total) if local else total > MiB):
                log("Ya estaba en la consola: %s" % remote_final)
                progress(total)
                return
            offset = 0
            if resume:
                have = Ftp.size(f, part)
                if have and (total < 0 or have <= total):
                    offset = have
                    if local and attempt == 0 and not same_content(f, part, local, have):
                        log("Lo que había a medias en la consola es de otro archivo: empiezo desde cero")
                        offset = 0
            if total >= 0 and offset == total:
                pass
            else:
                if offset:
                    log("Continuando desde %.1f MB" % (offset / MiB))
                progress(offset)
                sent = offset
                rate_fn = cfg.get("_limit_bps") or (lambda: 0)
                watch = _SendWatch(log, cfg)
                if watch.on and not _size_works(f, part):
                    watch.on = False      # sin SIZE no se puede comprobar dónde va: no se cambia de conexión
                stats = _SendStats(log)
                conn = _open_stor(f, part, offset)
                REC.attach_socket(conn)
                switch = False
                try:
                    it = iter(make_iter(offset))
                    while True:
                        t_wait = time.monotonic()
                        data = next(it, None)
                        stats.waited(time.monotonic() - t_wait)
                        if data is None:
                            break
                        mv = memoryview(data)
                        for k in range(0, len(mv), MiB):
                            piece = mv[k:k + MiB]
                            LIMITER.take(len(piece), rate_fn())
                            if cancel.is_set():
                                raise Cancelled()
                            if switch:
                                # la conexión con la consola se había ido frenando: se cierra limpia y se
                                # abre otra desde donde iba (como pausar y reanudar, sin perder lo descargado).
                                # Se hace aquí, con más datos ya en la mano, para no abrir un STOR vacío al final.
                                switch = False
                                conn_old = conn
                                conn.close()
                                conn = None
                                f.voidresp()
                                have = Ftp.size(f, part)
                                if have != sent:
                                    raise PipeError("la consola tiene %s bytes y se habían enviado %s"
                                                    % (have, sent))
                                if cancel.is_set():
                                    raise Cancelled()
                                REC.detach_socket(conn_old)
                                conn = _open_stor(f, part, sent)
                                REC.attach_socket(conn)
                                watch.reopened()
                                stats.reopens += 1
                                REC.add("reopen", 1)
                                if cfg.get("diag_mode"):
                                    REC.ftp_reopened(cfg.get("_diag_job"), sent)
                            t0 = time.monotonic()
                            conn.sendall(piece)
                            dt = time.monotonic() - t0        # solo el envío: sin contar el progreso
                            sent += len(piece)
                            progress(sent)
                            stats.sent(len(piece), dt)
                            if watch.sent(len(piece), dt, bool(rate_fn())):
                                switch = True
                    REC.detach_socket(conn)
                    conn.close()
                    conn = None
                finally:
                    if conn is not None:
                        REC.detach_socket(conn)
                        try:
                            conn.close()
                        except Exception:
                            pass
                    stats.flush()
                f.voidresp()
                if total >= 0 and sent < total:
                    # la descarga se acabó antes de tiempo: no se da por buena ni se reinicia el contador
                    raise PipeError("la descarga terminó antes de tiempo (%s de %s bytes)" % (sent, total))
            got = Ftp.size(f, part)
            if verify is not None:
                if got != total or sent != total:
                    raise UploadVerificationError("Tamaño del envío incorrecto: PS5 %s, enviados %s, esperados %s bytes."
                                                  % (got, sent, total))
                verify(f, part)
                if cancel.is_set():
                    raise Cancelled()
                _check_upload_target(f, remote_final)
            else:
                if total >= 0 and got is not None and got != total:
                    raise PipeError("Tamano en la consola %s distinto del esperado %s" % (got, total))
                try:
                    f.delete(remote_final)
                except ftplib.all_errors:
                    pass
            f.rename(part, remote_final)
            log("Enviado: %s" % remote_final)
            return
        except (Cancelled, UploadVerificationError):
            raise
        except PipeError as e:
            if "no permite continuar" in str(e):
                log("El servidor no deja continuar; se empieza desde cero")
                resume = False
                try:
                    if f:
                        f.delete(part)
                except Exception:
                    pass
            if sent - offset >= 8 * MiB:
                attempt = 0       # este intento sí avanzó: un corte suelto no gasta los reintentos de todo el envío
            attempt += 1
            if attempt > retries:
                raise
            log("Problema: %s. Reintento %d/%d" % (e, attempt, retries))
            time.sleep(min(60, 3 * attempt))
        except Exception as e:
            if sent - offset >= 8 * MiB:
                attempt = 0
            attempt += 1
            if attempt > retries:
                raise PipeError("Conexion con la PS5 perdida: %s" % e)
            if isinstance(e, OSError):
                console_lost()
            log("Conexion cortada (%s). Reintento %d/%d" % (e, attempt, retries))
            time.sleep(min(60, 3 * attempt))
        finally:
            if f is not None:
                try:
                    f.quit()
                except Exception:
                    try:
                        f.close()
                    except Exception:
                        pass


# ---------------------------------------------------------------------------
# BFpilot (puerto 5905)
# ---------------------------------------------------------------------------

# carpeta temporal de una descompresión en BFpilot 0.5 o posterior: al reiniciarse no la borra
BF_STAGE_RX = re.compile(r"/(BFpilot/|\.bfpilot-)staging/extract-[^/]+$")


class BFpilot:
    def __init__(self, cfg):
        self.base = "http://%s:%s" % (clean_host(cfg["ps5_ip"])[0], int(cfg.get("bf_port", 5905)))
        self.cfg = cfg
        self._no_cross = False          # BFpilot 0.5.1 o más nuevo: no mueve de una carpeta a otra al renombrar
        self._ftp = None                # conexión FTP para esos movimientos (una para todos: pueden ser miles)
        self._ftp_lock = threading.Lock()

    def _req(self, method, path, params=None, form=None, timeout=20):
        if not self.cfg.get("ps5_ip"):
            raise PipeError("Falta la IP de la PS5: ponla en Ajustes")
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None
        headers = {"User-Agent": "PS5Directo"}
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
        except urllib.error.HTTPError as e:
            body = e.read()
            try:
                j = json.loads(body.decode("utf-8", "replace"))
                raise PipeError(j.get("error") or "HTTP %s" % e.code)
            except ValueError:
                raise PipeError("BFpilot respondio HTTP %s" % e.code)
        try:
            j = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            raise PipeError("Respuesta rara de BFpilot")
        if isinstance(j, dict) and j.get("ok") is False:
            raise PipeError(j.get("error") or "error de BFpilot")
        return j

    def alive(self):
        try:
            j = self._req("GET", "/api/status", timeout=5)
            return j.get("version") or j.get("tag") or "ok"
        except Exception:
            return None

    def listdir(self, path):
        j = self._req("GET", "/api/fs/list", {"path": path})
        return j.get("entries", [])

    def exists(self, path):
        try:
            self._req("GET", "/api/fs/stat", {"path": path})
            return True
        except PipeError:
            return False

    def mkdir(self, path):
        self._req("GET", "/api/fs/mkdir", {"path": path})

    def rename(self, src, dst):
        """Renombra o mueve dentro del mismo disco (al momento, sin copiar). Desde la 0.5.1, BFpilot solo cambia el
        nombre dentro de la misma carpeta («Invalid name» si no): entre carpetas se hace por FTP, que es lo mismo."""
        cross = posixpath.dirname(src.rstrip("/")) != posixpath.dirname(dst.rstrip("/"))
        if not (cross and self._no_cross):
            try:
                self._req("GET", "/api/fs/rename", {"src": src, "dst": dst})
                return
            except PipeError as e:
                if not cross or "invalid name" not in str(e).lower():
                    raise
                self._no_cross = True
        self._ftp_rename(src, dst)

    def _ftp_rename(self, src, dst):
        with self._ftp_lock:
            for again in (True, False):
                fresh = self._ftp is None
                try:
                    if fresh:
                        self._ftp = Ftp(self.cfg).connect()
                    self._ftp.rename(src, dst)
                    return
                except ftplib.error_perm as e:
                    raise PipeError("No he podido mover %s a %s: %s" % (src, dst, e))
                except (OSError, EOFError, ftplib.Error) as e:
                    self._ftp_close()
                    if fresh or not again:          # con la conexión recién abierta no es que estuviera caducada
                        raise PipeError("Este BFpilot no mueve entre carpetas y el FTP de la consola no responde (%s): "
                                        "carga ftpsrv y pulsa Reintentar" % net_reason(e))

    def _ftp_close(self):
        f, self._ftp = self._ftp, None
        if f is not None:
            try:
                f.close()
            except Exception:
                pass

    def chmod(self, path, mode="777"):
        for left in range(20, -1, -1):
            try:
                return self._req("GET", "/api/fs/chmod", {"path": path, "mode": mode})
            except PipeError as e:
                if not left or "job is" not in str(e):      # 0.5: solo uno a la vez («another file-manager job is running»)
                    raise
                time.sleep(0.25)

    def _chmod_tree(self, root, cancel=None, progress=None):
        """BFpilot 0.5 o más nuevo: la carpeta entera de una vez, y comprueba cada archivo. Devuelve cuántos ha dejado
        bien, o None si este BFpilot es de los de antes (no mira «recursive»: solo ha cambiado la carpeta)."""
        box = {}

        def run():
            try:
                for left in range(60, -1, -1):
                    try:
                        box["r"] = self._req("GET", "/api/fs/chmod", {"path": root, "mode": "777", "recursive": "1"},
                                             timeout=3600)
                        return
                    except PipeError as e:
                        if not left or "job is" not in str(e) or (cancel is not None and cancel.is_set()):
                            raise
                        time.sleep(1)
            except Exception as e:
                box["e"] = e
        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(1.5)
        while t.is_alive():
            if cancel is not None and cancel.is_set():
                try:
                    self._req("GET", "/api/fs/job/cancel")
                except Exception:
                    pass
                raise Cancelled()
            if progress:
                try:
                    n = int(self._req("GET", "/api/fs/job/status").get("doneFiles") or 0)
                    progress(n, n)
                except Exception:
                    pass
            t.join(1.5)
        if "e" in box:
            raise box["e"]
        n = box["r"].get("verified")
        return None if n is None else int(n)

    def fix_perms(self, root, cancel=None, log=None, progress=None):
        """Pone permisos 777 a una carpeta y todo lo que hay dentro.

        El unrar de BFpilot copia los permisos que trae el RAR (666 o 444 si se hizo en
        Windows): sin permiso de ejecucion la PS5 no la arranca (CE-107750-0).
        Con miles de archivos (RetroArch: 20.000) se cambian varios a la vez, para no tardar un cuarto de hora.
        progress(revisados, cambiados) de vez en cuando.
        Devuelve (cambiados, revisados, {nombre: modo_antiguo} de los importantes).
        """
        from concurrent.futures import ThreadPoolExecutor
        st = {"changed": 0, "seen": 0, "ftp": False, "t": 0.0}
        notable = {}
        lock = threading.Lock()
        ftp = None
        pending = []

        def flush(batch):
            nonlocal ftp
            if not batch:
                return
            if not st["ftp"]:
                def one(path):
                    self.chmod(path)
                    return 1
                try:
                    with ThreadPoolExecutor(max_workers=6) as ex:
                        n = sum(ex.map(one, batch))
                    with lock:
                        st["changed"] += n
                    return
                except PipeError as e:
                    if "endpoint" not in str(e).lower() and "404" not in str(e):
                        raise
                    st["ftp"] = True
                    if log:
                        log("Este BFpilot no sabe cambiar permisos: lo hago por FTP")
            if ftp is None:
                ftp = Ftp(self.cfg).connect()
            for path in batch:
                ftp.sendcmd("SITE CHMOD 777 " + path)
                st["changed"] += 1

        def tick():
            if progress and time.time() - st["t"] > 1:
                st["t"] = time.time()
                progress(st["seen"], st["changed"])

        try:
            for e in self.listdir(root):
                if e["name"].lower() == "eboot.bin" and e.get("mode") is not None:
                    notable["eboot.bin"] = e["mode"]
        except PipeError:
            pass
        try:
            whole = self._chmod_tree(root, cancel, progress)
            if whole is not None:
                return whole, max(0, whole - 1), notable
        except PipeError as e:
            if "endpoint" not in str(e).lower() and "404" not in str(e):
                raise

        try:
            flush([root])
            stack = [root]
            while stack:
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                d = stack.pop()
                for e in self.listdir(d):
                    st["seen"] += 1
                    path = d + "/" + e["name"]
                    mode = e.get("mode")
                    if e["name"].lower() == "eboot.bin" and mode is not None:
                        notable[path[len(root):].lstrip("/")] = mode
                    if mode != 0o777:
                        pending.append(path)
                    if e.get("dir"):
                        stack.append(path)
                if len(pending) >= 120:
                    flush(pending)
                    pending = []
                    tick()
            flush(pending)
        finally:
            if ftp is not None:
                try:
                    ftp.quit()
                except Exception:
                    pass
        return st["changed"], st["seen"], notable

    def read_text(self, path):
        try:
            j = self._req("GET", "/api/fs/text", {"path": path})
            return j.get("text") or j.get("content") or ""
        except Exception:
            return ""

    def wait_job(self, cancel, timeout=3600, on_tick=None):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            if on_tick is not None:
                try:
                    on_tick()
                except Exception:
                    pass
            j = self._req("GET", "/api/fs/job/status")
            if not j.get("busy"):
                if j.get("error"):
                    raise PipeError(j.get("error"))
                return
            time.sleep(1)
        raise PipeError("BFpilot tarda demasiado")

    def delete(self, path, cancel=None, on_tick=None):
        for _ in range(60):
            try:
                self._req("POST", "/api/fs/delete", form={"path": path, "recursive": "1"})
                break
            except PipeError as e:
                if "already running" in str(e) or "another" in str(e):
                    time.sleep(2)
                    continue
                if "No such file" in str(e) or "not found" in str(e).lower():
                    return
                raise
        self.wait_job(cancel, timeout=4 * 3600, on_tick=on_tick)

    def du(self, path, timeout=20):
        """Tamano total de una carpeta (o archivo), o None."""
        try:
            return int(self._req("GET", "/api/fs/du", {"path": path}, timeout=timeout).get("size") or 0)
        except Exception:
            return None

    def places(self):
        try:
            return self._req("GET", "/api/fs/places")
        except Exception:
            return {}

    def extract(self, src, dst, password, cancel, on_status, threads=0):
        """Descomprime en la consola y espera a que acabe. Si BFpilot se cierra a medias (se cuelga, alguien lo reinicia),
        el nuevo no sabe nada de este trabajo: se limpia lo que dejó a medias y se empieza otra vez, tres veces como mucho."""
        for n in range(3):
            stage = [""]
            j = self._extract_once(src, dst, password, cancel, on_status, threads, stage)
            if j is not None:
                return j
            try:
                self._req("GET", "/api/fs/stat", {"path": dst})
                return {"state": "done", "percent": 100}       # el destino solo aparece al terminar: había acabado
            except PipeError:
                pass
            on_status({"state": "esperando", "current": "BFpilot se ha reiniciado: vuelvo a empezar esta parte"})
            if stage[0].startswith(dst + ".") and "/" not in stage[0][len(dst):] or BF_STAGE_RX.search(stage[0]):
                try:
                    self.delete(stage[0], cancel)
                except PipeError:
                    pass
        raise PipeError("BFpilot se cierra cada vez que descomprime este archivo. Reinicia la consola y pulsa Reintentar, "
                        "o elige descomprimir en el PC")

    def _extract_once(self, src, dst, password, cancel, on_status, threads, stage):
        """Lo de extract, una vez. None = BFpilot contesta, pero ya no tiene este trabajo."""
        form = {"src": src, "dst": dst, "password": password or "",
                "threads": str(max(0, min(8, int(threads or 0)))), "cleanupPartial": "1"}
        for _ in range(120):
            try:
                self._req("POST", "/api/fs/archive/prepare", form=form)
                break
            except PipeError as e:
                if "already running" in str(e) or "another" in str(e):
                    on_status({"state": "esperando", "current": "BFpilot ocupado con otra tarea"})
                    time.sleep(5)
                    continue
                raise
        misses = gone = 0
        while True:
            if cancel.is_set():
                try:
                    self._req("GET", "/api/fs/job/cancel")
                except Exception:
                    pass
                raise Cancelled()
            try:
                j = self._req("GET", "/api/fs/archive/status")
                misses = 0
            except Exception as e:
                misses += 1
                if misses == 3:
                    console_lost()
                if misses > 120:
                    raise PipeError("BFpilot ha dejado de responder: %s" % e)
                time.sleep(2)
                continue
            mine = (j.get("source") == src and j.get("destination") == dst)
            state = j.get("state")
            gone = 0 if mine else gone + 1
            if gone >= 8:
                return None
            if mine:
                stage[0] = str(j.get("stage") or stage[0])
                on_status(j)
                if state == "done":
                    return j
                if state == "error":
                    raise PipeError(j.get("error") or "la extraccion fallo")
            time.sleep(1)


ON_LOST = None          # la aplicación pone aquí a quién avisar cuando un servicio de la consola deja de contestar


def console_lost():
    if ON_LOST:
        try:
            ON_LOST()
        except Exception:
            pass


def is_password_error(msg):
    m = (msg or "").lower()
    return "password" in m or "checksum" in m or "crc" in m


# ---------------------------------------------------------------------------
# Descomprimir en el PC con 7-Zip, sobre la marcha, y mandar los archivos sueltos
# ---------------------------------------------------------------------------
#
# 7-Zip saca TODOS los archivos seguidos por su salida estandar (x -so), en el
# mismo orden que su listado. Con el listado (nombres, tamanos y CRC) cortamos ese
# chorro en archivos y los subimos uno a uno por FTP. No se escribe nada
# descomprimido en el disco del PC, y cada archivo se comprueba con su CRC.

import subprocess
import zlib
from collections import deque


def find_7z(custom=""):
    cands = []
    if custom:
        c = custom.strip().strip('"')
        cands.append(os.path.join(c, "7z.exe") if os.path.isdir(c) else c)
    for env in ("PROGRAMFILES", "PROGRAMW6432", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        root = os.environ.get(env)
        if root:
            cands.append(os.path.join(root, "7-Zip", "7z.exe"))
            cands.append(os.path.join(root, "Programs", "7-Zip", "7z.exe"))
    import shutil
    for n in ("7z", "7zz", "7z.exe"):
        w = shutil.which(n)
        if w:
            cands.append(w)
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


_NOWIN = 0x08000000 if os.name == "nt" else 0      # CREATE_NO_WINDOW


def _7z_cmd(exe, *args, password=None):
    cmd = [exe] + list(args) + ["-sccUTF-8", "-bd", "-y"]
    if password:
        cmd.append("-p" + password)
    return cmd


def _pw_error(text):
    t = (text or "").lower()
    return ("wrong password" in t or "encrypted" in t or "cannot read password" in t
            or "can not read password" in t or "break signaled" in t)


# Errores de 7-Zip -> causa y que hacer (en vez del texto en ingles de 7-Zip)
_7Z_ERRORS = [
    ("password", r"wrong password|cannot read password|can not read password|encrypted",
     "La contraseña no es la buena.", "Escríbela en el trabajo (o en Ajustes › contraseñas) y pulsa Reintentar."),
    ("damaged", r"crc failed|data error|headers error|unexpected end of (archive|data)|checksum error|"
                r"is not valid|there are data after the end",
     "El archivo está dañado o se bajó incompleto.",
     "Pulsa «Descargar de nuevo». Si vuelve a pasar, el archivo del servidor está mal: busca otro enlace."),
    ("volume", r"missing volume|unavailable start of archive|can ?not find volume|next volume",
     "Falta una de las partes (o no se llama igual que las demás).",
     "Pega todas las partes juntas (.part1, .part2… o .001, .002…) y vuelve a añadirlo."),
    ("method", r"unsupported method|unsupported compression|unsupported feature",
     "Tu 7-Zip no conoce el método de compresión de este archivo.",
     "Actualiza 7-Zip (7-zip.org) o pon la ruta de uno más nuevo en Ajustes. También puedes descomprimirlo en la consola."),
    ("space", r"not enough space|no space left|disk full|there is not enough space",
     "No queda sitio en el disco del PC.", "Libera espacio o elige otra carpeta (Ajustes › carpeta temporal)."),
    ("access", r"access is denied|permission denied|being used by another process|operation not permitted",
     "Windows o el antivirus no dejan escribir ahí.",
     "Cierra lo que esté usando esa carpeta, elige otra carpeta o añade la carpeta como excepción en el antivirus."),
    ("long", r"path too long|file name too long|name too long",
     "Las rutas de dentro son demasiado largas para Windows.", "Elige una carpeta corta, por ejemplo C:\\PS5."),
    ("notarchive", r"can ?not open (the )?file as (an )?archive|is not archive|unknown archive",
     "Ese archivo no es un comprimido que 7-Zip sepa abrir.",
     "Puede que el enlace bajara una página web en vez del archivo, o que sea otro formato. Comprueba el enlace."),
]


def explain_7z(text):
    """(clave, mensaje para el usuario) a partir de lo que dice 7-Zip."""
    t = (text or "").lower()
    for key, rx, why, fix in _7Z_ERRORS:
        if re.search(rx, t):
            return key, "%s %s" % (why, fix)
    tail = (text or "").strip().splitlines()[-3:]
    return "other", ("7-Zip no pudo descomprimirlo (%s). Pulsa «Diagnóstico» para ver qué pasó." %
                     (" ".join(tail)[-200:] or "sin detalles"))


def list_7z(exe, archive, password=None):
    """Devuelve (entradas, propiedades del archivo). Cada entrada: path, size, dir, crc, enc."""
    p = subprocess.run(_7z_cmd(exe, "l", "-slt", archive, password=password),
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       creationflags=_NOWIN, timeout=600)
    out = p.stdout.decode("utf-8", "replace")
    err = p.stderr.decode("utf-8", "replace")
    if p.returncode != 0 or "----------" not in out:
        # sin las fichas de cada archivo: su «Encrypted = -» parecía un problema de contraseña
        rest = "\n".join(ln for ln in out.splitlines() if ln.strip() and " = " not in ln and not ln.rstrip().endswith(" ="))
        msg = (err.strip() or rest.strip()[-400:] or "codigo %s" % p.returncode)
        if _pw_error(msg):
            raise PipeError("7-Zip no pudo leer el archivo: %s" % msg[-400:])   # se prueban otras contraseñas
        raise PipeError(explain_7z(msg)[1] + " [7-Zip: %s]" % msg.strip().splitlines()[-1][:160])
    head, body = out.split("----------", 1)
    props = {}
    for line in head.splitlines():
        if " = " in line:
            k, v = line.split(" = ", 1)
            props[k.strip()] = v.strip()
    entries = []
    for block in re.split(r"\r?\n\s*\r?\n", body):
        d = {}
        for line in block.splitlines():
            if " = " in line:
                k, v = line.split(" = ", 1)
                d.setdefault(k.strip(), v.strip())
            elif line.endswith(" ="):
                d.setdefault(line[:-2].strip(), "")
        if "Path" not in d:
            continue
        attrs = d.get("Attributes", "")
        is_dir = d.get("Folder") == "+" or attrs.startswith("D")
        path = d["Path"].replace("\\", "/").strip("/")
        parts = [x for x in path.split("/") if x not in ("", ".")]
        if not parts or ".." in parts:
            raise PipeError("Ruta peligrosa dentro del comprimido: %s" % d["Path"])
        if d.get("Hard Link") or d.get("Symbolic Link"):
            raise PipeError("El comprimido tiene enlaces (%s); eso solo lo sabe extraer BFpilot. "
                            "Descomprimelo en la PS5." % path)
        if d.get("Alternate Stream") == "+":
            continue
        crc = d.get("CRC") or ""
        entries.append({
            "path": "/".join(parts), "dir": is_dir,
            "size": 0 if is_dir else int(d.get("Size") or 0),
            "crc": int(crc, 16) if re.fullmatch(r"[0-9A-Fa-f]{8}", crc) else None,
            "enc": d.get("Encrypted") == "+",
        })
    return entries, props


def open_7z(exe, archive, cands):
    """(entradas, contraseña que lo abre de verdad). Muchos comprimidos enseñan su lista con cualquier contraseña (o sin
    ella): si hay varias para elegir se comprueba sacando un archivo. (None, None) si ninguna sirve; con la lista y None
    si no lleva contraseña."""
    entries = None
    for c in [None] + [x for x in cands if x]:
        try:
            entries, _ = list_7z(exe, archive, c)
        except PipeError as e:
            if not _pw_error(str(e)):
                raise
            continue
        enc = [e for e in entries if e["enc"] and not e["dir"] and e["size"] > 0]
        if not enc:
            return entries, c
        if c is None:
            continue
        one = min(enc, key=lambda e: e["size"])["path"]
        try:                              # con -i!: un nombre que empieza por - o @ no es una opción de 7-Zip
            p = subprocess.run(_7z_cmd(exe, "t", "-spd", archive, "-i!" + one, password=c), stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=_NOWIN, timeout=180)
        except subprocess.TimeoutExpired:     # lleva minutos sacando datos sin quejarse: la contraseña vale
            return entries, c
        if p.returncode == 0 or not _pw_error(p.stderr.decode("utf-8", "replace")):
            return entries, c             # abre (o falla por otra cosa: que lo diga al descomprimir)
    return None, None


def needs_password(entries):
    return any(e["enc"] for e in entries)


class _FtpWriter:
    """Una conexion FTP abierta para subir muchos archivos seguidos, con reconexion.

    Guarda los ultimos MB enviados del archivo en curso: si se corta la conexion,
    pregunta a la PS5 cuanto le llego y reenvia desde ahi sin volver a descomprimir.
    """
    KEEP = 64 * MiB

    def __init__(self, cfg, cancel, log):
        self.cfg, self.cancel, self.log = cfg, cancel, log
        self.ftp = Ftp(cfg)
        self.f = None
        self.conn = None
        self.dirs = set()
        self.retries = int(cfg.get("retries", 8))
        self.rate_fn = cfg.get("_limit_bps") or (lambda: 0)

    def _connect(self):
        self.close()
        self.f = self.ftp.connect()
        self.dirs = set()

    def mkdir(self, path):
        if path in self.dirs:
            return
        self._retry(lambda: Ftp.mkdirs(self.f, path))
        cur = ""
        for part in [p for p in path.split("/") if p]:
            cur += "/" + part
            self.dirs.add(cur)

    def _retry(self, fn):
        attempt = 0
        while True:
            if self.cancel.is_set():
                raise Cancelled()
            try:
                if self.f is None:
                    self._connect()
                return fn()
            except (Cancelled, PipeError):
                raise
            except Exception as e:
                attempt += 1
                self.close()
                if attempt > self.retries:
                    raise PipeError("Conexion con la PS5 perdida: %s" % e)
                self.log("Conexion cortada (%s). Reintento %d/%d" % (e, attempt, self.retries))
                time.sleep(min(30, 3 * attempt))

    def _open_data(self, path, offset):
        if offset:
            c = self.f.transfercmd("STOR " + path, rest=offset)
        else:
            c = self.f.transfercmd("STOR " + path)
        try:
            c.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * MiB)
        except Exception:
            pass
        return c

    def begin(self, path, offset=0):
        self.path = path
        self.sent = offset
        self.tail = deque()
        self.tail_len = 0
        self.mkdir(path.rsplit("/", 1)[0] or "/")
        self.conn = self._retry(lambda: self._open_data(path, offset))

    def _remember(self, data):
        self.tail.append(data)
        self.tail_len += len(data)
        while self.tail and self.tail_len - len(self.tail[0]) >= self.KEEP:
            self.tail_len -= len(self.tail.popleft())

    def _recover(self, why):
        """Reconecta y reenvia lo que no llego, desde la copia de los ultimos MB."""
        attempt = 0
        while True:
            attempt += 1
            if attempt > self.retries:
                raise PipeError("Conexion con la PS5 perdida: %s" % why)
            self.log("Conexion cortada (%s). Reintento %d/%d" % (why, attempt, self.retries))
            time.sleep(min(30, 3 * attempt))
            if self.cancel.is_set():
                raise Cancelled()
            try:
                self._connect()
                have = Ftp.size(self.f, self.path) or 0
                start = self.sent - self.tail_len
                if have < start or have > self.sent:
                    raise PipeError("se perdio demasiado del archivo %s; empieza otra vez" % self.path)
                self.conn = self._open_data(self.path, have)
                skip = have - start
                for chunk in self.tail:
                    if skip >= len(chunk):
                        skip -= len(chunk)
                        continue
                    self.conn.sendall(memoryview(chunk)[skip:])
                    skip = 0
                return
            except (Cancelled, PipeError):
                raise
            except Exception as e:
                why = str(e)

    def write(self, data):
        mv = memoryview(data)
        for k in range(0, len(mv), MiB):
            piece = mv[k:k + MiB]
            LIMITER.take(len(piece), self.rate_fn())
            if self.cancel.is_set():
                raise Cancelled()
            chunk = bytes(piece)
            self.sent += len(chunk)
            self._remember(chunk)
            try:
                self.conn.sendall(chunk)
            except Exception as e:
                self._recover(str(e))

    def end(self, size):
        for attempt in range(3):
            try:
                self.conn.close()
                self.conn = None
                self.f.voidresp()
                got = Ftp.size(self.f, self.path)
                if got is not None and got != size:
                    raise PipeError("tamano en la consola %s distinto del esperado %s" % (got, size))
                return
            except PipeError:
                raise
            except Exception as e:
                self._recover(str(e))
        raise PipeError("No pude cerrar %s en la PS5" % self.path)

    def close(self):
        for o in (self.conn, self.f):
            if o is not None:
                try:
                    o.close()
                except Exception:
                    pass
        self.conn = self.f = None


def stream_extract_7z(exe, archive, entries, password, remote_root, cfg, cancel, log,
                      progress, on_file=None, skip=0, capture=None):
    """Descomprime con 7-Zip hacia la salida estandar y sube cada archivo a remote_root.

    skip: cuantas entradas iniciales ya estaban subidas (se leen y se descartan).
    progress(bytes_subidos_en_total, ruta_actual). on_file(indice_hecho).
    Devuelve el numero de entradas hechas.
    """
    proc = subprocess.Popen(_7z_cmd(exe, "x", "-so", "-bb0", "-bsp0", archive, password=password),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=_NOWIN, bufsize=0)
    errbuf = []
    threading.Thread(target=lambda: errbuf.append(proc.stderr.read()), daemon=True).start()
    stop_watch = threading.Event()

    def watch_cancel():
        while not stop_watch.wait(0.5):
            if cancel.is_set():
                try:
                    proc.kill()
                except Exception:
                    pass
                return
    threading.Thread(target=watch_cancel, daemon=True).start()

    def err_text():
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
        time.sleep(0.2)
        return b"".join(x for x in errbuf if x).decode("utf-8", "replace").strip()

    w = _FtpWriter(cfg, cancel, log)
    done_bytes = sum(e["size"] for e in entries[:skip])
    i = 0
    try:
        for i, e in enumerate(entries):
            remote = remote_root + "/" + e["path"]
            if e["dir"]:
                if i >= skip:
                    w.mkdir(remote)
                    if on_file:
                        on_file(i + 1)
                continue
            left = e["size"]
            crc = 0
            upload = i >= skip
            keep = [] if capture is not None and e["path"] in capture and e["size"] < MiB else None
            if upload:
                w.begin(remote)
            while left > 0:
                data = proc.stdout.read(min(4 * MiB, left))
                if cancel.is_set():
                    raise Cancelled()
                if not data:
                    msg = err_text()
                    if _pw_error(msg):
                        raise PipeError("7-Zip: contrasena incorrecta (%s)" % msg[-200:])
                    raise PipeError("7-Zip se paro en %s: %s" % (e["path"], msg[-300:] or "sin datos"))
                left -= len(data)
                crc = zlib.crc32(data, crc)
                if keep is not None:
                    keep.append(data)
                if upload:
                    w.write(data)
                    done_bytes += len(data)
                    progress(done_bytes, e["path"])
            if e["crc"] is not None and crc != e["crc"]:
                raise PipeError("El archivo %s no cuadra con su CRC (datos danados o contrasena "
                                "incorrecta)" % e["path"])
            if keep is not None:
                capture[e["path"]] = b"".join(keep)
            if upload:
                w.end(e["size"])
                if on_file:
                    on_file(i + 1)
        extra = proc.stdout.read(1)
        rc = proc.wait(timeout=120)
        if cancel.is_set():
            raise Cancelled()
        if extra or rc != 0:
            msg = err_text()
            raise PipeError("7-Zip termino con errores (codigo %s): %s" % (rc, msg[-300:]))
        return len(entries)
    finally:
        stop_watch.set()
        w.close()
        if proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass


class _CountReader:
    """Envuelve un archivo y cuenta lo leido (para el progreso del .tar.gz)."""
    def __init__(self, f):
        self.f, self.n = f, 0

    def read(self, k=-1):
        d = self.f.read(k)
        self.n += len(d)
        return d


def stream_extract_tar(path, remote_root, cfg, cancel, log, progress, on_file=None, skip=0):
    """Descomprime un .tar / .tar.gz / .tar.bz2 / .tar.xz del PC sobre la marcha y sube cada
    archivo a remote_root. progress(bytes_del_comprimido_leidos, total_comprimido, ruta).
    skip: miembros ya subidos antes (se leen y se descartan).
    Devuelve (archivos, bytes, {ruta de sce_sys/param.json: contenido})."""
    import tarfile
    total = os.path.getsize(path)
    nfiles = nbytes = 0
    params = {}
    w = _FtpWriter(cfg, cancel, log)
    try:
        with open(path, "rb") as raw:
            cr = _CountReader(raw)
            with tarfile.open(fileobj=cr, mode="r|*") as tf:
                for i, m in enumerate(tf):
                    if cancel.is_set():
                        raise Cancelled()
                    parts = [x for x in m.name.replace("\\", "/").split("/") if x not in ("", ".")]
                    if not parts or ".." in parts:
                        raise PipeError("Ruta peligrosa dentro del comprimido: %s" % m.name)
                    remote = remote_root + "/" + "/".join(parts)
                    rel = "/".join(parts)
                    if m.isfile() and rel.lower().endswith("sce_sys/param.json") and m.size < MiB:
                        params[rel] = tf.extractfile(m).read()
                        if i < skip:
                            continue
                        w.begin(remote)
                        w.write(params[rel])
                        w.end(m.size)
                        nfiles += 1
                        nbytes += m.size
                        if on_file:
                            on_file(i + 1)
                        continue
                    if i < skip:
                        continue
                    if m.isdir():
                        w.mkdir(remote)
                    elif m.isfile():
                        fh = tf.extractfile(m)
                        w.begin(remote)
                        while True:
                            data = fh.read(4 * MiB)
                            if not data:
                                break
                            w.write(data)
                            progress(cr.n, total, m.name)
                        w.end(m.size)
                        nfiles += 1
                        nbytes += m.size
                    else:
                        log("Me salto %s (enlace o archivo especial)" % m.name)
                    if on_file:
                        on_file(i + 1)
                    progress(cr.n, total, m.name)
    except tarfile.TarError as e:
        raise PipeError("El .tar esta danado o no es un tar: %s" % e)
    finally:
        w.close()
    return nfiles, nbytes, params
