import argparse
import os
import socket
import sys
import threading
import traceback

from .desktop_shutdown import take_stdin, watch_shutdown_pipe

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


def serve(sock):
    from . import VERSION, data_folder
    from .terminal import Terminal
    data = data_folder()
    terminal = Terminal(data, VERSION)
    terminal.start()    # before the slow part, so that there is something to see from the first moment
    shutdown_requested = threading.Event()
    if os.environ.get("RECAST_DESKTOP_SHUTDOWN_PIPE") == "1":
        watch_shutdown_pipe(take_stdin(), shutdown_requested)
    problem = "Recast could not start"
    launcher = None
    try:
        import uvicorn

        from .app import create_app
        app = create_app(data_dir=data, terminal=terminal)
        launcher = app.state.launcher

        class Server(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets)
                if self.started:
                    terminal.ready("http://127.0.0.1:%d" % sockets[0].getsockname()[1])

            async def on_tick(self, counter):
                return shutdown_requested.is_set() or launcher.restarting or await super().on_tick(counter)

            async def shutdown(self, sockets=None):
                # Uvicorn waits for streaming responses BEFORE lifespan shutdown.
                launcher.stopping = True
                await super().shutdown(sockets)

        Server(uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=10)).run(sockets=[sock])
        problem = None
    except KeyboardInterrupt:   # uvicorn passes it on when everything is closed
        problem = None
    except Exception as exc:
        traceback.print_exc()
        problem += f": {exc}"
    finally:
        terminal.fail(problem) if problem else terminal.close()
    if problem:
        sys.exit(1)
    if launcher and launcher.restarting:
        sys.exit(75)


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
    serve(listen(args.port))
