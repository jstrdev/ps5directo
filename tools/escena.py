#!/usr/bin/env python3
"""Genera escena.json: las novedades de la scene de PS5 que salen en el cartel de Descubrir.

Lo ejecuta solo una GitHub Action (.github/workflows/escena.yml) cada 3 horas y sube el resultado al repo.
No hace falta tocarlo a mano. Mira dos cosas:
  1. Versiones nuevas de todo lo que hay en Descubrir (emuladores, apps, payloads) y de los payloads base.
  2. Proyectos nuevos de PS5 en GitHub (temas ps5-homebrew, ps5-jailbreak, ps5-payload...) con alguna versión
     publicada y un mínimo de estrellas. Lo que encaje con la lista de cosas que no recomendamos se descarta.
     Los ports que solo dan el código («constrúyelo con tu disco») también salen, marcados con «src»: su versión se saca
     de los mensajes de sus cambios, porque no publican descargas.
  3. Listas de la comunidad que se actualizan solas (LISTS) y las propuestas de RecompStore: de ahí salen los proyectos
     que no ponen temas ni dicen «PS5» donde la búsqueda de GitHub mira. Pasan los mismos filtros que los demás.

Además decide qué es «gordo» (nota por estrellas que gana de un día para otro, autor conocido, si trae algo que se
instala, versión grande de algo que ya está en Descubrir): lo mejor sale solo en la portada de Descubrir una semana
(«hot» en escena.json) y, si es un proyecto nuevo que se puede instalar, deja una propuesta de tarjeta para
catalogo.json (la convierte en una pull request el propio flujo, y entra solo si la aceptas).

Uso: GITHUB_TOKEN=... python3 tools/escena.py [salida.json] [propuestas.json]
"""
import datetime as dt
import json
import os
import html
import re
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import features as F  # noqa: E402

API = os.environ.get("PS5D_GITHUB_API") or "https://api.github.com"
TOKEN = os.environ.get("GITHUB_TOKEN") or ""
DAYS = 45               # lo que se guarda (la app enseña en el cartel solo lo de los últimos días)
NEW_MIN_STARS = 5       # proyectos nuevos: mínimo de estrellas para salir
TOPICS = ["ps5-homebrew", "ps5-jailbreak", "ps5-payload", "ps5-emulator", "playstation5-homebrew", "ps5-linux"]
BASE = ["drakmor/ShadowMountPlus", "ps5-payload-dev/ftpsrv", "ps5-payload-dev/elfldr", "ItsBlurf/BFpilot",
        "seregonwar/zftpd", "LightningMods/etaHEN", "EchoStretch/kstuff", "Gezine/Y2JB"]
# lo que decidimos no recomendar (y cualquier cosa de piratería): no sale nunca
SKIP = re.compile(r"(?i)gta.?(6|vi)\b|prospero.?store|botty|playden|art.?swap|psgfx|steamgrid|romm|nuvio|stremio|smarttube|trophy|savegam|save.?(manager|edit)"
                  r"|cheat|dump(er)?s?\b|piracy|pirat|warez|\bcrack(s|ed|er|ing)?\b|keygen|store.?(pkg|game)|free.?games|pkg.?(links|store)"
                  r"|nopaystation|psbox|hen.?store|overdrive|orbit.?store|game.?store|dlc.?unlock|fake.?licen|cooling.?system|fan.?(control|speed|curve)|save.?mgr|ps5.?save\b|ps5.?library|free.?(ps5.?)?games"
                  # tiendas, descargadores e indexadores de títulos
                  r"|\bstore\b|download.?manager|torrent|indexer|\bbotty"
                  # lo que toca la base de datos o el sistema de la consola (lo que puede dejarla mal)
                  r"|clean.?up|cleaner|debloat|app\.?db|database|registry|tab.?shift|hide.?(apps|psn)|activator|flasher"
                  # lo que no es para la PS5: PC, PS4, investigación, listas
                  r"|hackintosh|\bxnu\b|windows.?1[01]\b|for.?(the.?)?ps4\b(?!\W*(and|&|/|y)?\W*(ps5|playstation.?5))|ps4.?linux|^awesome|kyty"
                  # lo que ya hace PS5 Directo (comprimir y mandar)
                  r"|game.?compress|compress.{0,30}(send|ps5)")
# «constrúyelo con tu propio dump», «no incluye datos»: es lo que dicen los recomps y ports que hacen las cosas bien.
# Ahí no se mira la palabra «dump» (los descartaba como si fueran descargas); el resto de la frase, sí
OWN_COPY = re.compile(r"(?i)\b(your|user.supplied|legal(ly)?|own(ed)?|bring)\b[^.;:()]*\bdump(s|ed)?\b"
                      r"|\b(turns?|convert\w*|from) (a|an|the)\b[^.;:()]{0,40}\bdump\b")
# esto solo descarta si NO es un recomp o un port: «reverse-engineering» es el tema que ponen las descompilaciones, «PC port»
# sale en «PS5 port of the PC port», y «research» en el típico aviso de «for research purposes»
SKIP_NOT_PORT = re.compile(r"(?i)pc.?port|reverse.?engineering|\bresearch\b(?! (and|or|purposes?|use|only))")
# «Recomp Store lo prepara», «en la Play Store»: nombra una tienda, no es una
STORE_NAMES = re.compile(r"(?i)\b(recomp|play|app|prospero|epic|micro.?soft)[ -]?store\b(?=.*(set|install|from|via|through|on\b|in\b))")
# «emulador de PS5 para PC»: no es para la consola y casi siempre es un cebo con un virus dentro
PC_EMU = re.compile(r"(?i)(ps.?5|playstation.?5)\W*(pro\W*)?emulat\w*\W*(for|on|to|in)?\W*(your\W*|a\W*|the\W*)?(pc|windows|laptop|computer)\b"
                    r"|(ps.?5|playstation.?5)[^.;]*\b(on|to) (your|a|the) (pc|computer|laptop|windows)\b[^.;]*emulat"
                    r"|(ps.?5|playstation.?5)\W*(pro\W*)?emulat[^.;]*\b(on|for|to) (your |a |the )?(pc|windows|computer|laptop)\b")
# descarga fuera de GitHub y con contraseña: así se le esconde al antivirus lo que lleva dentro
BAIT_HOST = re.compile(r"(?i)https?://(www\.)?(mediafire\.com|mega\.(nz|io)|dropbox\.com|gofile\.io|pixeldrain\.com|1fichier\.com"
                       r"|anonfiles?\.\w+|workupload\.com|krakenfiles\.com|drive\.google\.com|bit\.ly|tinyurl\.com|t\.me)/")
BAIT_PASS = re.compile(r"(?i)(archive|zip|rar|file|extract\w*|unpack\w*)\W{0,3}(the |archive )?_?(password|pass)\b|\b(password|pass)\s*[:=-]\s*\W*\w+")
PORT = re.compile(r"(?i)recomp|\bports?\b|ported|decomp")
PS5 = re.compile(r"(?i)ps5|playstation.?5|prospero|ppsa\d{5}")
PORT_MIN_STARS = 4      # recomps y ports: salen antes de hacerse conocidos
OWNER_MIN_STARS = 2     # lo nuevo de autores que ya tienen algo en Descubrir o en las tiendas
MIN_AGE_DAYS = 2        # con tan pocas estrellas: que no sea de hoy mismo (cebos)
MAX_LOOK = 160          # proyectos a los que se les mira la versión en cada pasada (el límite de GitHub es de 1000 a la hora)
SRC_MIN_STARS = 5       # ports de PS5 que solo dan el código (sin versión para bajar)
LIST_MIN_STARS = 3      # lo que viene de una lista o de las propuestas de RecompStore
MAX_LIST = 60           # proyectos de las listas que se miran en cada pasada
RAW = os.environ.get("PS5D_RAW") or "https://raw.githubusercontent.com"
LISTS = ["wangxiaoxiang5599/recompiled-games-list/main/data/recompiled-games.json",
         "SubmitGame/awesome-decomp-games/main/data/games.json",
         "Carter54git/Greates-Games-Decompilations-List/main/README.md"]
STORE_REPO = "elripalda/RecompStore"
WEEK_DAY, WEEK_HOUR = 6, 17     # resumen semanal por Telegram: domingo, desde las 17:00 UTC
PROPOSE_MIN_AGE_DAYS = 14   # un proyecto recién creado no se propone: que tenga recorrido (y que no sea un cebo)


def skip(text):
    text = OWN_COPY.sub(lambda m: re.sub(r"(?i)\bdump(s|ed)?\b", " ", m.group(0)), text)
    if PORT.search(text):
        text = STORE_NAMES.sub(" ", text)
    return SKIP.search(text) or (None if PORT.search(text) else SKIP_NOT_PORT.search(text))


def port_queries(day):
    """Recomps y ports de PS5, tengan la edad que tengan: lo que cuenta es que se hayan movido hace poco."""
    q = ["%s in:name,description pushed:>%s stars:>=%d" % (w, day, PORT_MIN_STARS)
         for w in ("ps5 recomp", "ps5 port", "ps5 recompilation", "ps5 native", '"playstation 5" recompilation')]
    q += ["topic:%s pushed:>%s stars:>=%d" % (t, day, PORT_MIN_STARS)
          for t in ("ps5-homebrew", "ps5-port", "ps5-recomp", "ps5-jailbreak")]
    return q + ["topic:static-recompilation ps5 pushed:>%s stars:>=%d" % (day, PORT_MIN_STARS)]


def owner_queries(owners, day):
    """Lo nuevo de los autores conocidos, varios por consulta (GitHub admite 256 letras)."""
    tail, out, cur = " created:>%s stars:>=%d" % (day, OWNER_MIN_STARS), [], ""
    for o in owners:
        if cur and len(cur) + len(o) + 6 + len(tail) > 250:
            out.append(cur + tail)
            cur = ""
        cur = (cur + " user:" + o).strip()
    return out + ([cur + tail] if cur else [])


def gh(path, params=None):
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    h = {"User-Agent": "PS5Directo-escena", "Accept": "application/vnd.github+json"}
    if TOKEN:
        h["Authorization"] = "Bearer " + TOKEN
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=30) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if e.code in (404, 451):
                return None
            if e.code in (403, 429) and i < 2:
                left, reset = e.headers.get("X-RateLimit-Remaining"), e.headers.get("X-RateLimit-Reset") or ""
                wait = float(reset) - time.time() if left == "0" and reset.isdigit() else 20 * (i + 1)
                if wait > 90:          # se acabó el cupo de la hora: se sigue sin esto en vez de esperar en cada consulta
                    raise
                time.sleep(max(1, wait))
                continue
            raise
        except Exception:
            if i == 2:
                raise
            time.sleep(5)


GH_REPO = re.compile(r"github\.com/([\w-]+/[\w.-]+)", re.I)


def repos_in(text):
    """Repos de GitHub enlazados en un texto."""
    out = []
    for m in GH_REPO.findall(text or ""):
        m = re.sub(r"(\.git|\.)$", "", m)
        if m.split("/")[0].lower() not in ("topics", "orgs", "sponsors", "features", "user-attachments", "apps"):
            out.append(m)
    return out


def listed():
    """Proyectos de PS5 que citan las listas de la comunidad y las propuestas de RecompStore, sin repetir. De un JSON se
    mira cada ficha entera; de un texto, cada línea: solo cuenta si ahí mismo se habla de la PS5."""
    out = []
    for path in LISTS:
        try:
            req = urllib.request.Request(RAW + "/" + path, headers={"User-Agent": "PS5Directo-escena"})
            with urllib.request.urlopen(req, timeout=40) as r:
                text = r.read(20 * 1024 * 1024).decode("utf-8", "replace")
            if path.endswith(".json"):
                j = json.loads(text)
                j = j.get("games") if isinstance(j, dict) else j
                rows = [(json.dumps(x, ensure_ascii=False), str(x.get("url") or "")) for x in j or [] if isinstance(x, dict)]
            else:
                rows = [(x, x) for x in text.splitlines()]
            found = [m for row, where in rows if PS5.search(row) for m in repos_in(where)]
            print("lista %s: %d de PS5" % (path.split("/")[1], len(found)))
            out += found
        except Exception as e:
            print("! lista", path, e)
    try:
        for x in gh("/repos/%s/issues" % STORE_REPO, {"state": "all", "sort": "created", "per_page": 50}) or []:
            text = "%s %s" % (x.get("title") or "", x.get("body") or "")
            if PS5.search(text):
                out += repos_in(text)[:3]
    except Exception as e:
        print("! propuestas de RecompStore:", e)
    seen, uniq = {STORE_REPO.lower()}, []
    for m in out:
        if m.lower() not in seen:
            seen.add(m.lower())
            uniq.append(m)
    return uniq


COMMIT_VER = re.compile(r"(?i)^\W*(?:(?:version|versión|release|bump(?: version)?(?: to)?|update to)\s*:?\s*v?|v)(\d+(?:\.\d+){1,3})\b[\s:.,–—-]*(.*)")


def source_version(repo):
    """(versión, fecha, qué cambia) de un proyecto que no publica descargas, por los mensajes de sus últimos cambios
    («Version 01.09: …»). ('', '', '') si no los numera así."""
    for c in gh("/repos/%s/commits" % repo, {"per_page": 40}) or []:
        k = (c or {}).get("commit") or {}
        m = COMMIT_VER.match((k.get("message") or "").split("\n")[0])
        if m:
            return m.group(1), ((k.get("committer") or {}).get("date") or ""), m.group(2).strip()
    return "", "", ""


def readme(repo):
    import base64
    try:
        return base64.b64decode((gh("/repos/%s/readme" % repo) or {}).get("content") or "").decode("utf-8", "replace")
    except Exception:
        return ""


def bait(r, rel):
    """Por qué parece un cebo (un proyecto falso para colar un virus), o ''."""
    if PC_EMU.search("%s. %s" % (r.get("name") or "", r.get("description") or "")):
        return "emulador de PS5 para PC"
    pkg = any(re.search(r"(?i)\.(pkg|ffpkg|ffpfsc?|exfat)$", a.get("name") or "") for a in (rel or {}).get("assets") or [])
    if not r.get("language") and not pkg and not installable(rel or {})[0]:
        return "no tiene código ni nada para la consola"
    md = readme(r.get("full_name") or "")
    if BAIT_HOST.search(md) and BAIT_PASS.search(md):
        return "descarga fuera de GitHub y con contraseña"
    return ""


def picture(repo, branch="HEAD"):
    """La primera imagen grande de su README (la portada que pone el autor), o ''. Las chapas de estado no valen."""
    md = readme(repo)[:12000]
    for u in re.findall(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)|<img[^>]+src=[\"']([^\"']+)", md):
        u = u[0] or u[1]
        if not re.search(r"(?i)\.(png|jpe?g|webp)(\?|$)", u) or re.search(r"(?i)badge|shields\.io|logo.?small|button", u):
            continue
        if not re.match(r"https?://", u):
            u = "%s/%s/%s/%s" % ("https://raw.githubusercontent.com", repo, branch, u.lstrip("./"))
        u = re.sub(r"^https://github\.com/([^/]+/[^/]+)/(?:blob|raw)/", r"https://raw.githubusercontent.com/\1/", u)
        if u.startswith(("https://raw.githubusercontent.com/", "https://user-images.githubusercontent.com/")):
            return u
    return ""


ICON_RX = re.compile(r"(?i)(^|/)(icon0|pic0|pic1|cover|banner|hero|project-logo|logo|app[-_]?icon|[\w-]*[-_]icon|icon)\.(png|jpe?g|webp)$")
ICON_ORDER = ("sce_sys/icon0", "icon0", "banner", "cover", "hero", "pic0", "pic1", "project-logo", "logo", "icon")


def icon(repo, branch="HEAD"):
    """Sin portada en el README: el icono con el que se instala (icon0.png) u otro del proyecto, o ''."""
    try:
        tree = (gh("/repos/%s/git/trees/%s?recursive=1" % (repo, branch)) or {}).get("tree") or []
    except Exception:
        return ""
    l = [t["path"] for t in tree if t.get("type") == "blob" and ICON_RX.search(t.get("path") or "") and 1500 < int(t.get("size") or 0) < 6000000
         and not re.search(r"(?i)(^|/)(samples?|examples?|third.?party|vendor|deps|external|node_modules)/", t["path"])]
    if not l:
        return ""
    low = lambda p: p.lower()                                                                  # noqa: E731
    l.sort(key=lambda p: (next((i for i, k in enumerate(ICON_ORDER) if k in low(p)), 99), p.count("/"), len(p)))
    return "https://raw.githubusercontent.com/%s/%s/%s" % (repo, branch, urllib.parse.quote(l[0]))


def week_items(items, now, days=7):
    """Lo nuevo y lo que ha avanzado estos días: proyectos nuevos (no las versiones de lo que ya está en Descubrir)."""
    lim = (now - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    return [x for x in items if x["kind"] == "new" and max(x.get("first") or "", x["date"]) >= lim]


def week_text(items, now):
    new = sorted(week_items(items, now), key=lambda x: -x.get("stars", 0))
    lim = (now - dt.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S")
    upd = [x for x in items if x["kind"] == "update" and x["date"] >= lim and not x.get("pre")]
    if not new and not upd:
        return ""
    L = ["Esta semana en la scene de PS5", ""]
    if new:
        L += ["Proyectos nuevos o que han avanzado:"]
        for x in new[:12]:
            L.append("• %s%s%s\n  %s" % (x["name"], " " + x["tag"] if x.get("tag") else "",
                                        " (hay que construirlo)" if x.get("src") else "", x["url"]))
        if len(new) > 12:
            L.append("…y %d más" % (len(new) - 12))
        L.append("")
    if upd:
        L += ["Con versión nueva: " + ", ".join("%s %s" % (x["name"], x["tag"]) for x in upd[:20])]
    return "\n".join(L)


def week_due(old, now):
    """¿Toca mandar el resumen? Una vez por semana, aunque GitHub se salte alguna pasada."""
    d = now - dt.timedelta(days=(now.weekday() - WEEK_DAY) % 7)
    due = d.replace(hour=WEEK_HOUR, minute=0, second=0, microsecond=0)
    if due > now:
        due -= dt.timedelta(days=7)
    return str(old.get("week") or "") < due.strftime("%Y-%m-%dT%H:%M:%SZ") and now - due < dt.timedelta(days=2)


def short(md, n=380):
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", md or "")             # imágenes fuera
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)                # enlaces: solo el texto
    t = re.sub(r"<[^>]+>|[#*_`>|]+", " ", t)
    t = html.unescape(t).replace("\u00a0", " ")                    # &nbsp; y compañía
    t = re.sub(r"(?m)^\s*[-=]{3,}\s*$|\s[-=]{3,}\s", " ", t)          # separadores ---
    t = re.sub(r"\s+", " ", t).strip()
    return t[:n].rsplit(" ", 1)[0] + "…" if len(t) > n else t


HOT_MIN = 6.0           # nota mínima para salir sola en portada
HOT_MAX = 2             # como mucho, a la vez
HOT_DAYS = 7            # días que se queda en portada
PROPOSE_MIN = 5.0       # nota mínima para proponer una tarjeta de Descubrir
PROPOSE_LINK_MIN = 7.0  # y para proponer una de solo guía (lo que se construye en el PC o no trae nada instalable)
TEXT_MIN_STARS = 15     # búsqueda por nombre o descripción: más exigente que por temas
NOREL_MIN_STARS = 30    # proyectos sin versión publicada (solo código): solo si ya son conocidos
SCENE_WORDS = re.compile(r"(?i)jailbr|homebrew|payload|etahen|kstuff|elfldr|emulat|\bport\b|recomp|native ps5|"
                         r"ps5.?(title|app)|ppsa\d|shadowmount|bfpilot|ftpsrv|byepervisor|umtx|y2jb")


def _ver(tag):
    m = re.search(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", tag or "")
    return tuple(int(x or 0) for x in m.groups()) if m else None


def bump(new_tag, old_tag):
    """'major', 'minor' o '' comparando dos versiones (v2.0 frente a v1.9 = major)."""
    a, b = _ver(new_tag), _ver(old_tag)
    if not a or not b or a <= b:
        return ""
    return "major" if a[0] > b[0] else "minor" if a[1] > b[1] else ""


def stars_delta(hist, repo, now_stars, today):
    """Estrellas ganadas desde hace ~1 día (la historia guarda una foto por día)."""
    h = [x for x in hist.get(repo.lower()) or [] if x[0] < today]
    return now_stars - h[-1][1] if h else 0


def score(x, known_owners, delta, big):
    """Nota de «lo gordo que es». Ver la explicación de arriba."""
    sc = 0.0
    own = x["repo"].split("/")[0].lower()
    if x["kind"] == "new":
        sc += 2 + min(x.get("stars", 0) / 25.0, 6)
        if x.get("installable"):
            sc += 2
    else:
        sc += 5 if big == "major" else 1.5 if big == "minor" else 0
        if x.get("cid"):
            sc += 0.5
    if own in known_owners:
        sc += 3 if x["kind"] == "new" else 0.5
    sc += min(max(delta, 0) / 5.0, 4)
    if x.get("pre"):
        sc -= 1
    return round(sc, 2)


def installable(rel):
    """Qué trae la versión: 'app' (.zip/.7z/.rar), 'payload' (.elf/.bin) o ''. Y el archivo."""
    best = ("", None)
    for a in rel.get("assets") or []:
        n = (a.get("name") or "").lower()
        if re.search(r"\.(zip|7z|rar)$", n) and not re.search(r"source|src|windows|win64|linux|macos|android|\.apk", n):
            if best[0] != "app":
                best = ("app", a)
        elif re.search(r"\.(elf|bin)$", n) and not re.search(r"eboot|param|bios|firmware", n) and not best[0]:
            best = ("payload", a)
    return best


def zip_tid(url):
    """Title ID (PPSA…/CUSA…) de un .zip sin bajarlo entero (lee solo el índice)."""
    import io
    import zipfile

    class RF(io.RawIOBase):
        def __init__(self, u):
            super().__init__()
            self.u, self.pos = u, 0
            with urllib.request.urlopen(urllib.request.Request(u, headers={"Range": "bytes=0-0", "User-Agent": "PS5Directo-escena"}),
                                        timeout=30) as r:
                self.size = int((r.headers.get("Content-Range") or "/0").rsplit("/", 1)[1])
                self.u = r.geturl()

        def readable(self):
            return True

        def seekable(self):
            return True

        def tell(self):
            return self.pos

        def seek(self, o, w=0):
            self.pos = o if w == 0 else self.pos + o if w == 1 else self.size + o
            return self.pos

        def read(self, n=-1):
            n = self.size - self.pos if n is None or n < 0 else min(n, self.size - self.pos)
            if n <= 0:
                return b""
            hd = {"Range": "bytes=%d-%d" % (self.pos, self.pos + n - 1), "User-Agent": "PS5Directo-escena"}
            with urllib.request.urlopen(urllib.request.Request(self.u, headers=hd), timeout=60) as r:
                d = r.read(n)
            self.pos += len(d)
            return d

        def readinto(self, b):
            d = self.read(len(b))
            b[:len(d)] = d
            return len(d)

    with zipfile.ZipFile(RF(url)) as z:
        for t in {n.split("/")[0] for n in z.namelist() if "/" in n}:
            if re.fullmatch(r"(?i)(PPSA|CUSA)\d{5}", t):
                return t.upper()
    return ""


def proposal(x, rel, kind, asset):
    """Tarjeta para catalogo.json de un proyecto nuevo (la revisa el dueño antes de entrar)."""
    repo = x["repo"]
    cid = re.sub(r"[^a-z0-9]+", "-", repo.split("/")[1].lower()).strip("-")[:30] or "nuevo"
    desc = x.get("desc") or x.get("notes") or ""
    card = {"id": cid, "kind": kind, "group": "tool", "name": x["name"], "repo": repo, "exp": True,
            "what": desc, "needs": "", "auto_tr": True, "en": {"what": desc},
            "icon": "https://github.com/%s.png" % repo.split("/")[0]}
    if kind == "app":
        tid = ""
        if asset and asset.get("name", "").lower().endswith(".zip"):
            try:
                tid = zip_tid(asset["browser_download_url"])
            except Exception as e:
                print("! zip", repo, e)
        if not tid:
            m = re.search(r"(?i)(PPSA|CUSA)\d{5}", asset.get("name") or "")
            tid = m.group(0).upper() if m else ""
        if not tid:
            return None                     # no se sabe su carpeta: mejor no proponer «Instalar»
        card["tid"] = tid
        card["sys"] = "Aplicación · " + tid
    else:
        card["sys"] = "Payload"
    stem = re.split(r"[-_ .]?v?\d", (asset.get("name") or "").rsplit(".", 1)[0], 1)[0]
    ext = (asset.get("name") or "x.zip").rsplit(".", 1)[-1].lower()
    card["asset"] = ([r"(?i)^" + re.escape(stem) + r".*\." + ext + "$"] if len(stem) >= 3 else []) + [r"(?i)\." + ext + "$"]
    return {"card": card, "score": x["score"], "stars": x.get("stars", 0), "url": x.get("url") or "https://github.com/" + repo,
            "tag": x.get("tag"),
            "file": asset.get("name"), "desc": desc}


def proposal_link(x):
    """Tarjeta de solo guía (enlace, qué es y pasos de su GitHub) para lo que no trae nada que se instale solo."""
    repo = x["repo"]
    cid = re.sub(r"[^a-z0-9]+", "-", repo.split("/")[1].lower()).strip("-")[:30] or "nuevo"
    desc = x.get("desc") or x.get("notes") or ""
    text = " ".join([repo, desc]).lower()
    group = "emu" if re.search(r"emulat|rpcs|pcsx|dolphin|ppsspp|mame|retro", text) else "tool"
    card = {"id": cid, "kind": "link", "group": group, "name": x["name"], "repo": repo, "exp": True, "what": desc,
            "needs": "No viene hecho para instalar: sigue la guía de su GitHub.", "auto_tr": True,
            "en": {"what": desc, "needs": "It doesn't come ready to install: follow its GitHub guide."},
            "guide": ["Ábrelo en GitHub y sigue su guía (el README)."],
            "icon": "https://github.com/%s.png" % repo.split("/")[0]}
    card["en"]["guide"] = ["Open it on GitHub and follow its guide (the README)."]
    return {"card": card, "score": x["score"], "stars": x.get("stars", 0), "url": x.get("url") or "https://github.com/" + repo,
            "tag": x.get("tag"), "file": "", "desc": desc}


RECOMP_CAT = os.environ.get("PS5D_RECOMP") or "https://recompstore.com/catalog.json"
POP_EVERY_H = 12        # cada cuánto se cuentan las descargas (gasta una petición por proyecto)


def recomp_repos():
    """Los repos de GitHub del catálogo de RecompStore (lo que sale en Novedades de la scene de la app)."""
    try:
        req = urllib.request.Request(RECOMP_CAT, headers={"User-Agent": "PS5Directo-escena", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            j = json.loads(r.read(8 * 1024 * 1024).decode("utf-8", "replace"))
    except Exception as e:
        print("! catálogo de RecompStore:", e)
        return []
    out = []
    for v in j.values() if isinstance(j, dict) else []:
        for x in v if isinstance(v, list) else []:
            if not isinstance(x, dict):
                continue
            src = x.get("source") if isinstance(x.get("source"), dict) else {}
            repo = str(src.get("repo") or x.get("repo") or "")
            if re.match(r"^[\w.-]+/[\w.-]+$", repo):
                out.append(repo)
    return out


def downloads(repo):
    """(descargas de todas sus versiones, descargas de las versiones de los últimos 30 días, [tag, fecha] de la última)."""
    rels = gh("/repos/%s/releases" % repo, {"per_page": 30}) or []
    lim = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%S")
    total = recent = 0
    last = None
    for r in rels if isinstance(rels, list) else []:
        if not isinstance(r, dict) or r.get("draft"):
            continue
        if r.get("published_at") and (last is None or r["published_at"] > last[1]):
            last = [r.get("tag_name") or "", r["published_at"]]
        n = sum(int(a.get("download_count") or 0) for a in r.get("assets") or [] if isinstance(a, dict))
        total += n
        if str(r.get("published_at") or "") >= lim:
            recent += n
    return total, recent, last


def popularity(old, repos, now):
    """Lo más popular AHORA: descargas en GitHub de la última semana (con la cuenta guardada de cada día). Mientras no
    hay una semana de historia, cuenta lo descargado de sus versiones del último mes. Así cambia de verdad cada día,
    como «Más populares» de RecompStore, en vez de quedarse fijo."""
    t_old = str(old.get("pop_t") or "")
    if old.get("pop") and t_old and t_old > (now - dt.timedelta(hours=POP_EVERY_H)).strftime("%Y-%m-%dT%H:%M:%SZ"):
        return old["pop"], old.get("dlh") or {}, t_old, old.get("relx") or {}
    today = now.strftime("%Y-%m-%d")
    dlh, pop, relx = dict(old.get("dlh") or {}), {}, {}
    for repo in sorted(set(repos), key=str.lower):
        low = repo.lower()
        try:
            total, recent, last = downloads(repo)
            if last:
                relx[low] = last
        except Exception as e:
            print("! descargas", repo, e)
            continue
        h = [e for e in dlh.get(low) or [] if e[0] != today] + [[today, total]]
        h = [e for e in h if e[0] >= (now - dt.timedelta(days=15)).strftime("%Y-%m-%d")]
        dlh[low] = h
        base = None
        for d, n in h:                        # la cuenta más cercana a hace 7 días (de al menos hace 3)
            age = (dt.datetime.strptime(today, "%Y-%m-%d") - dt.datetime.strptime(d, "%Y-%m-%d")).days
            if age >= 3 and (base is None or abs(age - 7) < abs(base[0] - 7)):
                base = (age, n)
        score = int(max(0, total - base[1]) * 7 / base[0]) if base else recent
        if score:
            pop[low] = score
        time.sleep(0 if "127.0.0.1" in API else 0.3)
    dlh = {k: v for k, v in dlh.items() if k in {r.lower() for r in repos}}
    return pop, dlh, now.strftime("%Y-%m-%dT%H:%M:%SZ"), relx


def forge(repo, path, params=None):
    """Como gh(), para los proyectos que están en Codeberg (u otro Forgejo): su API contesta como la de GitHub."""
    host = F.repo_host(repo)
    url = host + "/api/v1/repos/" + repo + path + ("?" + urllib.parse.urlencode(params) if params else "")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "PS5Directo-escena"}), timeout=30) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        print("!", url, e)
        return None


def on_github(repo):
    return F.repo_host(repo) == "https://github.com"


def newest(repo):
    if not on_github(repo):
        rels = forge(repo, "/releases", {"limit": 5}) or []
        rels = [r for r in rels if isinstance(r, dict) and not r.get("draft") and r.get("published_at")]
        rels.sort(key=lambda r: r["published_at"], reverse=True)
        return rels[0] if rels else None
    rels = gh("/repos/%s/releases" % repo, {"per_page": 5}) or []
    rels = [r for r in rels if isinstance(r, dict) and not r.get("draft") and r.get("published_at")]
    rels.sort(key=lambda r: r["published_at"], reverse=True)
    return rels[0] if rels else None


def main(out, props_out=""):
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
    try:                                                          # las tarjetas extra de catalogo.json, también
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "catalogo.json"),
                  encoding="utf-8") as fh:
            F.remote_apply(json.load(fh))
    except Exception as e:
        print("catalogo.json: %s" % e)
    known = {}                                                    # repo (minúsculas) -> (id de Descubrir, nombre)
    for c in F.CATALOG:
        for r in [c.get("repo")] + list(c.get("alts") or []):
            if r and "/" in r:
                known.setdefault(r.lower(), (c["id"], c.get("name") or r.split("/")[1]))
    for p in F.EXTRA_PAYLOADS:
        if p.get("repo"):
            known.setdefault(p["repo"].lower(), (p["id"], p.get("name") or p["repo"].split("/")[1]))
    for r in BASE:
        known.setdefault(r.lower(), ("", r.split("/")[1]))
    repos = {r.lower(): r for r in [c.get("repo") for c in F.CATALOG] + [p.get("repo") for p in F.EXTRA_PAYLOADS] + BASE if r}
    items, rel_dates = [], {}
    for low, repo in sorted(repos.items()):
        try:
            rel = newest(repo)
        except Exception as e:
            print("!", repo, e)
            continue
        if rel:                                   # fecha de la última versión de todo: la app ordena Descubrir con ella
            rel_dates[low] = [rel.get("tag_name") or "", rel["published_at"]]
        if not rel or rel["published_at"] < since:
            continue
        cid, name = known.get(low, ("", repo.split("/")[1]))
        stars = 0
        try:
            if on_github(repo):
                stars = int((gh("/repos/" + repo) or {}).get("stargazers_count") or 0)
            else:
                stars = int((forge(repo, "") or {}).get("stars_count") or 0)
        except Exception:
            pass
        prev = ""
        try:
            rels = [r for r in ((gh("/repos/%s/releases" % repo, {"per_page": 5}) if on_github(repo)
                                 else forge(repo, "/releases", {"limit": 5})) or []) if isinstance(r, dict)
                    and not r.get("draft") and r.get("published_at") and r.get("tag_name") != rel.get("tag_name")]
            rels.sort(key=lambda r: r["published_at"], reverse=True)
            prev = rels[0].get("tag_name") or "" if rels else ""
        except Exception:
            pass
        items.append({"id": "%s@%s" % (repo, rel.get("tag_name")), "kind": "update", "repo": repo, "cid": cid,
                      "name": name, "tag": rel.get("tag_name") or "", "pre": bool(rel.get("prerelease")),
                      "date": rel["published_at"], "notes": short(rel.get("body")), "url": rel.get("html_url") or "",
                      "stars": stars, "_big": bump(rel.get("tag_name"), prev)})
    # proyectos nuevos de PS5 que aún no están en Descubrir
    seen = set(repos)
    created = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=DAYS)).strftime("%Y-%m-%d")
    # por temas y, como muchos proyectos no los ponen, también por nombre o descripción (más estrellas y con palabras de
    # la scene, para no colar programas de PC que solo mencionan la PS5)
    queries = ["topic:%s created:>%s stars:>=%d" % (t, created, NEW_MIN_STARS) for t in TOPICS]
    queries += ["ps5 in:name,description created:>%s stars:>=%d" % (created, TEXT_MIN_STARS),
                "playstation 5 in:name,description created:>%s stars:>=%d" % (created, TEXT_MIN_STARS),
                # las distros de Linux para la PS5 (CachyOS, Bazzite…) no siempre dicen «homebrew» ni «payload»
                "ps5 linux in:name,description created:>%s stars:>=%d" % (created, TEXT_MIN_STARS)]
    in_recomp = {r.lower() for r in recomp_repos()}          # lo que ya sale en Descubrir por RecompStore
    busy = {}
    for r in in_recomp | {r.lower() for r in repos.values() if on_github(r)}:
        busy[r.split("/")[0]] = busy.get(r.split("/")[0], 0) + 1
    old_queries = len(queries)                               # las de siempre; desde aquí, las de recomps, ports y autores
    queries += port_queries(created) + owner_queries(sorted(busy, key=lambda o: (-busy[o], o))[:60], created)
    old_day = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=MIN_AGE_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
    look, src_look = 0, 0
    for i, q in enumerate(queries + ["listas"]):
        extra, from_list = i >= old_queries, q == "listas"
        try:
            if from_list:
                res = {"items": []}
                for full in [m for m in listed() if m.lower() not in seen and m.lower() not in in_recomp][:MAX_LIST]:
                    res["items"].append(gh("/repos/" + full) or {})
            else:
                res = gh("/search/repositories", {"q": q, "sort": "updated" if extra else "stars", "per_page": 50}) or {}
        except Exception as e:
            print("!", q, e)
            if not from_list:
                continue
        for r in res.get("items") or []:
            full = r.get("full_name") or ""
            if not full or full.lower() in seen or r.get("fork") or r.get("archived"):
                continue
            if from_list and int(r.get("stargazers_count") or 0) < LIST_MIN_STARS:
                continue
            text = " ".join([full, r.get("description") or ""] + list(r.get("topics") or []))
            if skip(text):
                continue
            if extra:
                # de PS5 de verdad, con código, que no sea de hoy y que no salga ya por RecompStore
                if (not PS5.search(text) or full.lower() in in_recomp or not r.get("language") or int(r.get("size") or 0) < 30
                        or (r.get("created_at") or "9999") > old_day or (look >= MAX_LOOK and not from_list)):
                    continue
                if not q.startswith(("topic:ps5", "user:")) and not PORT.search(text):
                    continue
                look += 1
            seen.add(full.lower())
            if q.startswith(("ps5 in:", "playstation 5 in:", "ps5 linux in:")) and not SCENE_WORDS.search(text):
                continue
            try:
                rel = newest(full)
            except Exception:
                rel = None
            stars = int(r.get("stargazers_count") or 0)
            if extra and rel and rel["published_at"] < since:
                continue                                          # se ha movido, pero sin versión nueva
            src = False
            if not rel:
                # solo el código. Si es un port de PS5 se construye con tu copia: sale antes, y su versión y su fecha son
                # las de sus cambios. El resto, solo si ya es conocido
                src = bool(PORT.search(text) and PS5.search(text) and r.get("language"))
                if stars < (SRC_MIN_STARS if src else NOREL_MIN_STARS) or (r.get("created_at") or "9999") > old_day:
                    continue
                tag, when, what = "", "", ""
                if src and src_look < 50:
                    src_look += 1
                    try:
                        tag, when, what = source_version(full)
                    except Exception as e:
                        print("! cambios", full, e)
                rel = {"tag_name": tag, "published_at": when or r.get("created_at") or "", "body": what,
                       "html_url": r.get("html_url") or "", "assets": []}
                if rel["published_at"] < since:
                    continue
            why = bait(r, rel)
            if why:
                print("descartado (%s): %s" % (why, full))
                continue
            kind, asset = installable(rel)
            items.append({"id": "%s@%s" % (full, rel.get("tag_name")), "kind": "new", "repo": full, "cid": "",
                          "name": r.get("name") or full, "tag": rel.get("tag_name") or "", "pre": bool(rel.get("prerelease")),
                          "date": rel["published_at"], "desc": short(r.get("description"), 280), "notes": short(rel.get("body")),
                          "stars": int(r.get("stargazers_count") or 0), "url": r.get("html_url") or "",
                          "installable": kind, "src": src, "_rel": rel, "_asset": asset,
                          "_created": r.get("created_at") or "", "_lang": r.get("language") or "", "_size": int(r.get("size") or 0)})
        time.sleep(0 if "127.0.0.1" in API else 2)                                             # la búsqueda tiene un límite más bajo
    items.sort(key=lambda x: x["date"], reverse=True)
    # --- lo gordo: nota de cada novedad, con la historia de estrellas de la vez anterior
    try:
        with open(out, encoding="utf-8") as fh:
            old = json.load(fh)
    except Exception:
        old = {}
    hist, now = dict(old.get("hist") or {}), dt.datetime.now(dt.timezone.utc)
    today = now.strftime("%Y-%m-%d")
    # cuándo se vio cada proyecto nuevo por primera vez (la primera pasada, cuándo se creó) y su imagen
    first, was = dict(old.get("first") or {}), {str(x.get("repo") or "").lower(): x for x in old.get("items") or []}
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    for x in items:
        if x["kind"] != "new":
            continue
        low = x["repo"].lower()
        if low not in first:
            first[low] = stamp if old.get("first") else (x.get("_created") or x["date"])
        x["first"] = first[low]
        # la que se encontró se guarda; si no había, se vuelve a mirar cuando saca versión nueva
        w = was.get(low, {})
        same = "ico" in w and w.get("tag") == x["tag"]
        x["img"] = w["img"] if w.get("img") or same else picture(x["repo"])
        x["ico"] = "" if x["img"] else w["ico"] if w.get("ico") or same else icon(x["repo"])
    live = {x["repo"].lower() for x in items}
    first = {k: v for k, v in first.items() if k in live or v >= (now - dt.timedelta(days=180)).strftime("%Y-%m-%d")}
    owners = {(c.get("repo") or "").split("/")[0].lower() for c in F.CATALOG if c.get("repo")}
    owners.discard("")
    recent = (now - dt.timedelta(days=HOT_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
    for x in items:
        d = stars_delta(hist, x["repo"], x.get("stars", 0), today)
        x["score"] = score(x, owners, d, x.get("_big", ""))
        h = [e for e in hist.get(x["repo"].lower()) or [] if e[0] != today] + [[today, x.get("stars", 0)]]
        hist[x["repo"].lower()] = h[-8:]
    hist = {k: v for k, v in hist.items() if v and v[-1][0] >= (now - dt.timedelta(days=10)).strftime("%Y-%m-%d")}
    # portada: lo que ya estaba sigue su semana; se completa con lo de más nota (de la última semana)
    hot = [h for h in old.get("hot") or [] if str(h.get("from") or "") >= (now - dt.timedelta(days=HOT_DAYS)).strftime("%Y-%m-%d")]
    hot = [h for h in hot if not PC_EMU.search("%s. %s" % (h.get("name") or "", h.get("text") or ""))]
    have = {h["repo"].lower() for h in hot}
    for x in sorted(items, key=lambda x: -x["score"]):
        if len(hot) >= HOT_MAX or x["score"] < HOT_MIN:
            break
        if x["date"] < recent or x["repo"].lower() in have:
            continue
        hot.append({"id": x["id"], "repo": x["repo"], "cid": x.get("cid") or "", "kind": x["kind"], "name": x["name"],
                    "tag": x.get("tag") or "", "text": x.get("desc") or x.get("notes") or "", "url": x["url"],
                    "stars": x.get("stars", 0), "score": x["score"], "big": x.get("_big", ""), "from": today})
        have.add(x["repo"].lower())
    # propuestas de tarjeta: proyectos nuevos que se pueden instalar y tienen nota
    props = []
    have_tid = {(c.get("tid") or "").upper() for c in F.CATALOG} - {""}
    old_enough = (now - dt.timedelta(days=PROPOSE_MIN_AGE_DAYS)).strftime("%Y-%m-%dT%H:%M:%S")
    for x in items:
        if x["kind"] != "new":
            continue
        why = ("ya está en RecompStore" if x["repo"].lower() in in_recomp else
               "sin código (solo README o binarios)" if not x.get("_lang") or x.get("_size", 0) < 30 else
               "demasiado nuevo" if (x.get("_created") or "9999") > old_enough else "")
        if why:
            print("no se propone (%s): %s" % (why, x["repo"]))
            continue
        pr = None
        if x.get("installable") and x["score"] >= PROPOSE_MIN:
            pr = proposal(x, x["_rel"], x["installable"], x["_asset"] or {})
            if pr and (pr["card"].get("tid") or "").upper() in have_tid:
                print("ya está en Descubrir con otro nombre (misma carpeta):", x["repo"])
                continue
        if not pr and x["score"] >= PROPOSE_LINK_MIN:
            pr = proposal_link(x)
        if pr:
            props.append(pr)
    for x in items:
        for k in [k for k in x if k.startswith("_")]:
            del x[k]
        x.pop("installable", None)
        if not x.get("src"):
            x.pop("src", None)
    week = str(old.get("week") or "")
    if os.environ.get("TELEGRAM_BOT_TOKEN") and week_due(old, now):
        import proponer
        text = week_text(items, now)
        if text and proponer.avisar(text):
            week = stamp
            print("Resumen de la semana enviado por Telegram")
    pop, dlh, pop_t, relx = popularity(old, list(repos.values()) + recomp_repos(), now)
    rel_dates = dict(relx, **rel_dates)          # fecha de la última versión también de todo lo de RecompStore
    data = {"_como": "Lo genera solo tools/escena.py (GitHub Action cada 3 horas). No lo edites a mano: "
                     "para destacar algo usa destacados.json.",
            "updated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "items": items[:120], "hot": hot, "hist": hist,
            "rel": rel_dates, "relx": relx, "pop": pop, "pop_t": pop_t, "dlh": dlh, "first": first, "week": week}
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    print("escena.json: %d novedades, %d en portada" % (len(items), len(hot)))
    if props_out:
        with open(props_out, "w", encoding="utf-8") as fh:
            json.dump(props, fh, ensure_ascii=False, indent=1)
        print("propuestas: %d" % len(props))


if __name__ == "__main__":
    sys.path.insert(0, os.path.join(HERE, "tools"))
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "escena.json"), sys.argv[2] if len(sys.argv) > 2 else "")
