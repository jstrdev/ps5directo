"""El robot de novedades (tools/escena.py) con un GitHub de mentira: que encuentre recomps y ports, y que siga
descartando lo que no recomendamos."""
import base64
import datetime as dt
import http.server
import json
import os
import subprocess
import sys
import threading
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import escena as S  # noqa: E402

day = lambda n: (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")      # noqa: E731


def repo(name, desc, stars, created, rel=None, topics=(), lang="C++", pushed=0):
    return {"full_name": name, "name": name.split("/")[1], "description": desc, "stargazers_count": stars, "size": 900,
            "created_at": day(created), "pushed_at": day(pushed), "language": lang, "topics": list(topics),
            "html_url": "https://github.com/" + name, "_rel": rel}


REPOS = [
    repo("a/oot-ps5", "Native PS5 port of an old classic", 20, 90, rel=3),
    repo("b/PS5_Wind", "Unofficial PS5 homebrew port. No game data: built from your own dump.", 12, 70, rel=2),
    repo("c/new-ps5-recomp", "PlayStation 5 static recompilation port", 5, 6, rel=1),
    repo("d/old-ps5-recomp", "PS5 recompilation port", 50, 300, rel=200),
    repo("e/today-ps5-recomp", "PS5 recompilation port", 6, 0, rel=0),
    repo("f/ps5-game-dumps", "PS5 port dumps, free games", 90, 20, rel=2),
    repo("g/readme-ps5-recomp", "PS5 recomp", 10, 20, rel=2, lang=None),
    repo("h/pc-recomp", "static recompilation for Windows", 80, 20, rel=2),
    repo("instore/ps5-recomp", "PS5 recomp port", 80, 20, rel=2),
    repo("src/GoW-PS5", "Static recompilation for the PS5 - source only, built from your own disc", 12, 90),
    repo("src/few-ps5-recomp", "PS5 static recompilation, source only", 3, 9),
    repo("src/old-ps5-recomp", "PS5 static recompilation, source only", 60, 200),
    repo("src/ps5-notes", "Notes about PS5", 12, 9),
    repo("lst/hidden", "A classic, native on PlayStation 5: recompiled", 4, 12, rel=2),
    repo("lst/win-only", "Recomp for Windows", 40, 12, rel=2),
    repo("shop/asked-ps5-port", "Native PS5 port", 3, 12, rel=2),
    repo("bad/ps5-emulator-pc", "PS5 Emulator PC 2026 - Run PS5 games and homebrew on your PC with a fast PS5 emulator for Windows", 83, 20,
         rel=1, topics=["ps5-homebrew"]),
    repo("bad/ps5-tool", "PS5 homebrew tool", 40, 20, rel=1, topics=["ps5-homebrew"]),
    repo("bad/ps5-empty", "PS5 homebrew thing", 60, 20, topics=["ps5-homebrew"], lang=None),
    repo("instore/second-ps5-thing", "A second thing for PS5", 2, 9, rel=2),
]


class GH(http.server.BaseHTTPRequestHandler):
    calls = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(u.query)).get("q", "")
        GH.calls.append(q)
        out, code = [], 200
        if u.path == "/recomp.json":
            out = {"games": [{"id": "x", "source": {"repo": "instore/ps5-recomp"}}]}
        elif u.path.startswith("/raw/") and u.path.endswith("recompiled-games.json"):
            out = [{"url": "https://github.com/lst/hidden", "platforms": ["PS5 (jailbroken)"]},
                   {"url": "https://github.com/lst/win-only", "platforms": ["PS5"]}, {"url": "https://github.com/no/ps", "platforms": ["Windows"]}]
        elif u.path == "/repos/%s/issues" % S.STORE_REPO:
            out = [{"title": "Add a PS5 port", "body": "https://github.com/shop/asked-ps5-port."}, {"title": "hi", "body": "https://github.com/x/y"}]
        elif u.path.endswith("/commits"):
            out = [{"commit": {"message": m, "committer": {"date": day(n)}}} for m, n in
                   (("README: thanks", 0), ("Version 01.09: meshes are prepared once", 1), ("Version 01.08: x", 3))] if "GoW" in u.path else []
        elif u.path.endswith("/readme"):
            md = b"![b](https://img.shields.io/x.png)\n<img src='docs/images/banner.png' width=9>"
            if "bad/ps5-tool" in u.path:
                md = b"[Download](https://www.mediafire.com/file/x/Software.zip/file)\nArchive password: 2026"
            out = {"content": base64.b64encode(md).decode()}
        elif u.path in ["/repos/" + r["full_name"] for r in REPOS]:
            out = next(r for r in REPOS if u.path == "/repos/" + r["full_name"])
        elif u.path == "/search/repositories":
            items = []
            for r in REPOS:
                if r["full_name"].startswith(("lst/", "shop/")):
                    continue
                text = (r["full_name"] + " " + r["description"]).lower().replace("playstation 5", "ps5")
                words = [w for w in q.replace('"playstation 5"', "ps5").replace("playstation 5", "ps5").split() if ":" not in w]
                quals = [w.split(":", 1) for w in q.split() if ":" in w]
                users = [v for k, v in quals if k == "user"]
                ok = all(w in text for w in words) and (not users or r["full_name"].split("/")[0] in users)
                for k, v in quals:
                    ok = ok and (k != "stars" or r["stargazers_count"] >= int(v[2:])) and (k != "topic" or v in r["topics"])
                    ok = ok and (k != "created" or r["created_at"][:10] > v[1:]) and (k != "pushed" or r["pushed_at"][:10] > v[1:])
                if ok:
                    items.append(r)
            out = {"items": items}
        else:
            r = next((r for r in REPOS if u.path == "/repos/%s/releases" % r["full_name"]), None)
            if r and r["_rel"] is not None:
                out = [{"tag_name": "v1", "published_at": day(r["_rel"]), "assets": [], "html_url": r["html_url"], "body": ""}]
            elif not r:
                code = 404
        b = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


def test_finds_ports_and_recomps(tmp_path):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GH)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    env = dict(os.environ, PS5D_GITHUB_API=base, PS5D_RECOMP=base + "/recomp.json", PS5D_RAW=base + "/raw", GITHUB_TOKEN="",
               TELEGRAM_BOT_TOKEN="")
    out = str(tmp_path / "escena.json")
    # los proyectos de Codeberg no pasan por el GitHub de mentira: sin red, esas dos consultas fallan y ya está
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "escena.py"), out], env=env, capture_output=True,
                       text=True, timeout=240)
    srv.shutdown()
    assert r.returncode == 0, r.stderr[-2000:]
    got = {x["repo"] for x in json.load(open(out, encoding="utf-8"))["items"]}
    assert {"a/oot-ps5", "b/PS5_Wind", "c/new-ps5-recomp", "instore/second-ps5-thing"} <= got
    assert {"src/GoW-PS5", "lst/hidden", "shop/asked-ps5-port"} <= got
    assert not got & {"src/few-ps5-recomp", "src/old-ps5-recomp", "src/ps5-notes", "lst/win-only"}
    assert not {x for x in got if x.startswith("bad/")}
    gow = next(x for x in json.load(open(out, encoding="utf-8"))["items"] if x["repo"] == "src/GoW-PS5")
    assert gow["src"] is True and gow["tag"] == "01.09" and gow["notes"] == "meshes are prepared once"
    assert gow["img"] == "https://raw.githubusercontent.com/src/GoW-PS5/HEAD/docs/images/banner.png"
    assert not got & {"d/old-ps5-recomp", "e/today-ps5-recomp", "f/ps5-game-dumps", "g/readme-ps5-recomp", "h/pc-recomp"}


def test_own_dump_is_not_piracy():
    for t in ("Port for PS5. No game data: built from your own dump.", "Turns a Switch 2 dump into a native PS5 title.",
              "PS5 recomp. Requires your own game dump", "Bring your own legally dumped copy"):
        assert not S.skip(t), t
    for t in ("PS5 game dumps", "free games for PS5", "PS5 dumper", "download PS5 dumps here", "pkg store for ps5",
              "Your free games store with dumps"):
        assert S.skip(t), t


def test_queries_fit_in_github():
    qs = S.owner_queries(["autor-numero-%d" % i for i in range(60)], "2026-01-01")
    assert all(len(q) <= 256 for q in qs) and sum(q.count("user:") for q in qs) == 60


def test_weekly_summary_once_a_week():
    t = lambda x: dt.datetime.strptime(x, "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone.utc)      # noqa: E731
    sunday = "2026-12-27 17:20"
    assert S.week_due({}, t(sunday))
    assert not S.week_due({"week": "2026-12-27T17:20:00Z"}, t("2026-12-27 20:20"))
    assert not S.week_due({}, t("2026-12-27 16:20")) and not S.week_due({}, t("2026-12-30 17:20"))
    assert S.week_due({"week": "2026-12-20T17:20:00Z"}, t("2026-12-28 03:00"))       # GitHub se saltó la del domingo
    items = [{"kind": "new", "name": "GoW", "tag": "01.09", "src": True, "stars": 12, "url": "https://github.com/a/b",
              "date": "2026-12-26T00:00:00Z", "first": "2026-12-01T00:00:00Z"},
             {"kind": "new", "name": "Viejo", "tag": "1", "stars": 99, "url": "u", "date": "2026-11-26T00:00:00Z", "first": "2026-11-01T00:00:00Z"}]
    text = S.week_text(items, t(sunday))
    assert "GoW 01.09 (hay que construirlo)" in text and "Viejo" not in text
    assert S.week_text([], t(sunday)) == ""


def test_fake_pc_emulators_never_show():
    bad = ("ps5-emulator-pc. Run PS5 games", "PS-5-Emulator. Experience PlayStation 5 Pro emulation on your PC.", "x. PS5 emulator for Windows",
           "PS5-Emulator. Play PS5 games on PC, the best PS5 emulator for PC")
    good = ("PS5SX3. Unofficial port of the RPCS3 PS3 emulator to a jailbroken PS5", "PS5_Mariachii. Independent NX2 emulator built from scratch for PS5.",
            "TrinityXSX. Play Xbox Series X S and DRM-free PC/GOG games on PlayStation 5", "PS5VR. A VR video player", "RetroArch-PS5. Emulators for PS5",
            "Ghost-VR. PS4 PS VR, PC VR, flat PC and Quest games on PS VR2, on a jailbroken PS5", "x. PS2 emulator for PS5, build it on your PC")
    assert all(S.PC_EMU.search(t) for t in bad) and not [t for t in good if S.PC_EMU.search(t)]


def test_icon_when_readme_has_no_picture(monkeypatch):
    tree = [{"type": "blob", "path": p, "size": n} for p, n in (("samples/neon/assets/cover.png", 9000), ("docs/logo.png", 9000),
            ("assets/sce_sys/icon0.png", 9000), ("ui/icons/L1.png", 9000), ("banner.png", 100))]
    monkeypatch.setattr(S, "gh", lambda u: {"tree": tree})
    assert S.icon("a/b") == "https://raw.githubusercontent.com/a/b/HEAD/assets/sce_sys/icon0.png"
    tree[2]["path"] = "x/readme.png"
    assert S.icon("a/b").endswith("/docs/logo.png")
    monkeypatch.setattr(S, "gh", lambda u: {})
    assert S.icon("a/b") == ""
