import os
import shutil
import subprocess
import sys

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(RAIZ, "tools"))
import comprobar_repo as cr  # noqa: E402


def test_detecta_basura():
    mal = cr.problemas(["app.py", "speedprobe-1.csv", "dist/x.zip", "tests/__pycache__/a.pyc", "sub/otro.log"])
    nombres = " ".join(mal)
    for esperado in ("speedprobe-1.csv", "dist/x.zip", "a.pyc", "otro.log"):
        assert esperado in nombres
    assert "app.py" not in nombres


@pytest.mark.skipif(shutil.which("git") is None or not os.path.isdir(os.path.join(RAIZ, ".git")), reason="sin git")
def test_el_repositorio_esta_limpio():
    cwd = os.getcwd()
    os.chdir(RAIZ)
    try:
        assert cr.problemas() == []
    finally:
        os.chdir(cwd)
