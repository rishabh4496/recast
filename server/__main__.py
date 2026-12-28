import argparse
import socket
import sys

import uvicorn

from .app import create_app

FIRST_PORT = 8600


def listen(port=None):
    """A socket on `port`, or else on the first free port from 8600 up. The same
    port every time matters: the browser keeps themes and settings per address."""
    for number in [port] if port else range(FIRST_PORT, FIRST_PORT + 100):
        sock = socket.socket()
        if sys.platform == "win32":  # otherwise Windows lets two programs share a port
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", number))
            return sock
        except OSError:
            sock.close()
    sys.exit(f"Error: port {port} is in use" if port else "Error: no free port found")


class Server(uvicorn.Server):
    async def startup(self, sockets=None):
        await super().startup(sockets)
        if self.started:  # Pinokio opens this address as soon as it is printed
            print("Recast is running on http://127.0.0.1:%d" % sockets[0].getsockname()[1], flush=True)


def prepare():
    """Download what the default settings need and see if the engine starts."""
    from .engine import Engine
    engine = Engine()
    try:
        engine.start()
    except Exception as exc:
        sys.exit(f"Error: {exc}")
    print(f"Recast is ready to use, running on {engine.provider}", flush=True)


parser = argparse.ArgumentParser(prog="python -m server", description="Start Recast on this computer.")
parser.add_argument("--port", type=int, help=f"default: the first free port from {FIRST_PORT} up")
parser.add_argument("--prepare", action="store_true", help="download the models, check the engine and stop")
args = parser.parse_args()
sys.stdout.reconfigure(errors="replace")  # a letter the console cannot show must not stop the work
if args.prepare:
    prepare()
else:
    sock = listen(args.port)
    Server(uvicorn.Config(create_app(), log_level="warning")).run(sockets=[sock])
