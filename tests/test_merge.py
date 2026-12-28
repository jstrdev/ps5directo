"""Actualizar un programa: lo nuevo encima, lo tuyo se queda, y las carpetas enormes se cambian de una vez."""
import os
import random
import shutil

import pytest


class Disco:
    """BFpilot de mentira sobre carpetas de verdad; cuenta las órdenes y puede cortarse en la que se le diga."""
    def __init__(self, root, corta=None):
        self.root, self.n, self.corta = str(root), 0, corta

    def _p(self, p): return self.root + p

    def _orden(self):
        self.n += 1
        if self.n == self.corta:
            raise OSError("corte")

    def listdir(self, p):
        self._orden()
        return [{"name": e.name, "dir": e.is_dir()} for e in os.scandir(self._p(p))]

    def mkdir(self, p):
        self._orden()
        os.makedirs(self._p(p), exist_ok=True)

    def rename(self, a, b):
        self._orden()
        os.rename(self._p(a), self._p(b))

    def delete(self, p, cancel=None):
        self._orden()
        shutil.rmtree(self._p(p), ignore_errors=True)


def pon(root, files):
    for k, v in files.items():
        os.makedirs(os.path.dirname(str(root) + k), exist_ok=True)
        with open(str(root) + k, "w") as f:
            f.write(v)


def lee(root, sub):
    out = {}
    for d, _, fs in os.walk(str(root) + sub):
        for f in fs:
            p = os.path.join(d, f)
            out[p[len(str(root) + sub):]] = open(p).read()
    return out


@pytest.fixture
def app():
    import app
    return app


def test_carpeta_grande_de_una_vez_y_conserva_lo_tuyo(app, tmp_path):
    new = {"/s/data/rel/%d.json" % i: "nuevo%d" % i for i in range(3000)}
    new.update({"/s/eboot.bin": "n", "/s/data/a.txt": "n"})
    old = {"/d/data/rel/%d.json" % i: "viejo" for i in range(2900)}
    old.update({"/d/data/rel/mio.json": "MIO", "/d/data/rel/sub/mia.sav": "MIA", "/d/data/ajustes.ini": "MIO", "/d/eboot.bin": "v"})
    pon(tmp_path, new), pon(tmp_path, old)
    bf = Disco(tmp_path)
    app.bf_merge(bf, "/s", "/d")
    want = {k[2:]: v for k, v in old.items()}
    want.update({k[2:]: v for k, v in new.items()})
    assert lee(tmp_path, "/d") == want and bf.n < 40


def test_igual_que_archivo_a_archivo(app, tmp_path):
    for sem in range(40):
        rnd = random.Random(sem)
        def arbol(raiz, marca):
            fs = {}
            for d in ("", "/a", "/a/b", "/c"):
                for i in rnd.sample(range(160), rnd.choice((0, 5, 130, 150))):
                    fs["%s%s/%d" % (raiz, d, i)] = "%s%d" % (marca, i)
            return fs
        root = tmp_path / str(sem)
        new, old = arbol("/s", "n"), arbol("/d", "v")
        pon(root, dict(new, **{"/s/x": "n"})), pon(root, dict(old, **{"/d/y": "v"}))
        app.bf_merge(Disco(root), "/s", "/d")
        want = {k[2:]: v for k, v in old.items()}
        want.update({k[2:]: v for k, v in new.items()}, **{"/x": "n", "/y": "v"})
        assert lee(root, "/d") == want, sem


def test_si_se_corta_no_se_pierde_lo_tuyo(app, tmp_path):
    for corta in range(1, 30):
        root = tmp_path / str(corta)
        pon(root, {"/s/data/%d" % i: "n" for i in range(200)})
        pon(root, dict({"/d/data/%d" % i: "v" for i in range(150)}, **{"/d/data/mio%d" % i: "MIO" for i in range(5)}))
        try:
            app.bf_merge(Disco(root, corta), "/s", "/d")
        except OSError:
            assert sum(v == "MIO" for v in lee(root, "/d").values()) == 5, corta      # corte suelto: como estaba
            app.bf_merge(Disco(root), "/s", "/d")                                      # Reintentar
        got = lee(root, "/d")
        assert sum(v == "MIO" for v in got.values()) == 5 and sum(v == "n" for v in got.values()) == 200, corta


def test_si_la_consola_se_apaga_se_recupera_al_reintentar(app, tmp_path):
    class Muere(Disco):
        def rename(self, a, b):
            if self.n + 1 >= self.muere:
                self.n += 1
                raise OSError("apagada")
            return super().rename(a, b)
    for corta in range(1, 30):
        root = tmp_path / str(corta)
        pon(root, {"/s/data/%d" % i: "n" for i in range(200)})
        pon(root, dict({"/d/data/%d" % i: "v" for i in range(150)}, **{"/d/data/mio%d" % i: "MIO" for i in range(5)}))
        d = Muere(root)
        d.muere = corta
        try:
            app.bf_merge(d, "/s", "/d")
        except OSError:
            app.bf_merge(Disco(root), "/s", "/d")
        got = lee(root, "/d")
        assert sum(v == "MIO" for v in got.values()) == 5 and sum(v == "n" for v in got.values()) == 200, corta
        assert not [n for n in os.listdir(str(root) + "/d") if n.startswith(".")], corta
