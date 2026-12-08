import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import speedprobe as probe

pyftpdlib = pytest.importorskip("pyftpdlib")
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import ThreadedFTPServer


@pytest.fixture
def ftp_server(tmp_path):
    root = tmp_path / "ftp"
    (root / "data").mkdir(parents=True)
    file = root / "data" / probe.REMOTE_NAME
    state = SimpleNamespace(delete_code=226, keep=False, reject_rest=None, reject_stor=False,
                            bad_size=False, disable_nlst=False, hide_size=False, commands=[], deleted=[], paths=[])

    class Handler(FTPHandler):
        def ftp_MLSD(self, path):
            self.respond("502 MLSD unsupported")

        def ftp_NLST(self, path):
            state.commands.append("NLST")
            if state.disable_nlst:
                self.respond("502 NLST unsupported")
            else:
                super().ftp_NLST(path)

        def ftp_SIZE(self, path):
            state.commands.append("SIZE")
            if state.bad_size and Path(path).exists():
                self.respond("213 17")
            elif state.hide_size:
                self.respond("550 File unavailable")
            else:
                super().ftp_SIZE(path)

        def ftp_REST(self, offset):
            state.commands.append(f"REST {offset}")
            if state.reject_rest:
                self.respond(state.reject_rest)
            else:
                super().ftp_REST(offset)

        def ftp_STOR(self, path, mode="w"):
            state.commands.append("STOR")
            state.paths.append(Path(path).name)
            if state.reject_stor:
                self.respond("550 Cannot open target")
            else:
                super().ftp_STOR(path, mode)

        def ftp_DELE(self, path):
            state.commands.append("DELE")
            target = Path(path)
            state.deleted.append(target.read_bytes())
            if not state.keep:
                target.unlink()
            self.respond(f"{state.delete_code} File deleted")

    auth = DummyAuthorizer()
    auth.add_anonymous(str(root), perm="elradfmwMT")
    Handler.authorizer = auth
    server = ThreadedFTPServer(("127.0.0.1", 0), Handler)
    port = server.socket.getsockname()[1]
    thread = threading.Thread(target=server.serve_forever,
                              kwargs={"timeout": 0.05, "handle_exit": False}, daemon=True)
    thread.start()
    try:
        yield state, file, SimpleNamespace(host="127.0.0.1", port=port, total_bytes=3 * probe.MIB,
                                            piece="1m", sndbuf="4m", busy=False)
    finally:
        server.close_all()
        thread.join(timeout=3)


class Sampler:
    download = None

    def start(self):
        pass

    finish = check = detach = start

    def attach(self, sock):
        pass

    def send(self, sock, data):
        sock.sendall(data)


@pytest.mark.parametrize("delete_code", [226, 250])
def test_single_verifies_deletion(ftp_server, delete_code):
    state, file, args = ftp_server
    state.delete_code = delete_code
    state.disable_nlst = delete_code == 250
    payload = b"A" * args.total_bytes
    probe.upload(args, "single", memoryview(payload), Sampler())
    assert state.deleted == [payload]
    assert not file.exists()
    assert state.commands.count("STOR") == 1
    assert state.commands[-3:] == ["DELE", "SIZE", "NLST"]


def test_reopen_checks_size_and_preserves_every_byte(ftp_server, monkeypatch):
    state, file, args = ftp_server
    monkeypatch.setattr(probe, "REOPEN_SECONDS", 0)
    payload = b"A" * probe.MIB + b"B" * probe.MIB + b"C" * probe.MIB
    probe.upload(args, "reopen30", memoryview(payload), Sampler())
    assert state.commands[2:] == [
        "STOR", "SIZE", f"REST {probe.MIB}", "STOR", "SIZE",
        f"REST {2 * probe.MIB}", "STOR", "SIZE", "DELE", "SIZE", "NLST",
    ]
    assert state.deleted == [payload]
    assert not file.exists()


@pytest.mark.parametrize("reply", ["502 REST unsupported", "200 Marker ignored"])
def test_failed_rest_identifies_operation_and_does_not_repeat_stor(ftp_server, monkeypatch, reply):
    state, file, args = ftp_server
    state.reject_rest = reply
    monkeypatch.setattr(probe, "REOPEN_SECONDS", 0)
    with pytest.raises(ValueError, match=rf"REST {probe.MIB}: {reply}"):
        probe.upload(args, "reopen30", memoryview(b"A" * args.total_bytes), Sampler())
    assert state.commands.count("STOR") == 1
    assert not file.exists()


def test_size_mismatch_stops_before_rest(ftp_server, monkeypatch):
    state, _, args = ftp_server
    state.bad_size = True
    monkeypatch.setattr(probe, "REOPEN_SECONDS", 0)
    with pytest.raises(ValueError, match=r"SIZE .*17 bytes"):
        probe.upload(args, "reopen30", memoryview(b"A" * args.total_bytes), Sampler())
    assert not any(cmd.startswith("REST ") for cmd in state.commands)


def test_failed_stor_identifies_operation(ftp_server):
    state, file, args = ftp_server
    state.reject_stor = True
    with pytest.raises(ValueError, match=r"STOR .*offset 0.*550 Cannot open target"):
        probe.upload(args, "single", memoryview(b"A" * args.total_bytes), Sampler())
    assert "DELE" not in state.commands
    assert not file.exists()


@pytest.mark.parametrize("hide_size", [False, True])
def test_delete_fails_if_file_remains(ftp_server, hide_size):
    state, file, args = ftp_server
    state.keep = True
    state.hide_size = hide_size
    file.write_bytes(b"still there")
    with probe.open_ftp(args) as ftp:
        with pytest.raises(ValueError, match=r"DELE .*226 File deleted.*muestran el archivo"):
            probe.delete_probe_file(ftp)
    assert file.read_bytes() == b"still there"


def test_existing_csv_is_preserved(tmp_path, capsys):
    path = tmp_path / "medicion.csv"
    path.write_bytes(b"anterior")
    assert probe.main(["127.0.0.1", "--csv", str(path)]) == 1
    assert path.read_bytes() == b"anterior"
    assert "El CSV ya existe y se ha conservado" in capsys.readouterr().err


@pytest.mark.parametrize("count", [1, 2, 4])
def test_parallel_round_splits_total_and_removes_unique_files(ftp_server, tmp_path, count):
    state, file, args = ftp_server
    args.total_bytes = 4 * probe.MIB + 3
    label = f"{count}ftp"
    rate = probe.parallel_round(args, count, label, tmp_path / "measure.csv",
                                memoryview(b"A" * (2 * probe.MIB)), None)
    assert rate > 0
    assert len(set(state.paths)) == count == len(state.paths)
    assert sorted(map(len, state.deleted)) == sorted(
        args.total_bytes // count + (i < args.total_bytes % count) for i in range(count))
    assert not list(file.parent.iterdir())
    assert len(list(tmp_path.glob(f"measure-{label}-ftp*.csv"))) == count


def test_parallel_space_rejects_insufficient_budget():
    args = SimpleNamespace(free_mib=256, total_bytes=256 * probe.MIB)
    with pytest.raises(ValueError, match="128 MiB de margen"):
        probe.check_parallel_space(args)
    args.free_mib = 384
    probe.check_parallel_space(args)
