"""pyftpdlib comparte la señal de apagado (y el bucle) entre todos sus servidores: al cerrarse el de una prueba, el de la siguiente
cortaba sus conexiones. Aquí cada servidor FTP de prueba tiene los suyos."""
import threading

try:
    from pyftpdlib.ioloop import IOLoop
    from pyftpdlib.servers import FTPServer, ThreadedFTPServer

    _init = FTPServer.__init__

    def _own(self, address, handler, ioloop=None, backlog=100):
        if isinstance(self, ThreadedFTPServer):
            self._exit = threading.Event()
        _init(self, address, handler, ioloop or IOLoop(), backlog)
    FTPServer.__init__ = _own
except ImportError:
    pass
