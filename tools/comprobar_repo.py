"""Comprueba que el repositorio no lleva basura: CSV de pruebas, zips, instaladores, logs, caches...

Mira solo lo que Git TIENE subido (git ls-files). Sale con error si encuentra algo que no debe estar.
Lo usan: la automatizacion «Comprobar repositorio» (en cada subida), la publicacion de versiones
(antes de construir nada) y tests/test_repo_limpio.py.
"""
import fnmatch
import subprocess
import sys

PROHIBIDO = [
    "*.csv", "*.zip", "*.exe", "*.msi", "*.dmg", "*.apk", "*.tar.gz", "*.7z",
    "*.log", "*.pcap", "*.pcapng", "*.pyc", "*-informe.txt",
    "dist/*", "build/*", "*/__pycache__/*", "__pycache__/*", ".pytest_cache/*", ".backup/*",
]
# Excepciones legitimas (rutas exactas). Si algun dia hace falta un CSV/zip de prueba, se apunta aqui.
PERMITIDO = set()
LIMITE_MB = 3.0


def archivos():
    out = subprocess.run(["git", "ls-files", "-z"], capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8", "surrogateescape").split("\0") if p]


def problemas(lista=None):
    import os
    res = []
    for p in (archivos() if lista is None else lista):
        if p in PERMITIDO:
            continue
        for pat in PROHIBIDO:
            if fnmatch.fnmatch(p, pat):
                res.append("%s  (no debe estar en el repositorio: %s)" % (p, pat))
                break
        else:
            try:
                mb = os.path.getsize(p) / 1048576
            except OSError:
                continue
            if mb > LIMITE_MB:
                res.append("%s  (pesa %.1f MB; el limite es %.0f MB)" % (p, mb, LIMITE_MB))
    return res


def main():
    mal = problemas()
    if mal:
        print("EL REPOSITORIO LLEVA ARCHIVOS QUE NO DEBERIAN ESTAR:")
        for m in mal:
            print("  -", m)
        print("Quitalos (borralos de la carpeta, commit y push) antes de publicar.")
        return 1
    print("Repositorio limpio.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
