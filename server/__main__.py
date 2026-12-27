import argparse

import uvicorn

from .app import create_app

parser = argparse.ArgumentParser(prog="python -m server", description="Start Recast on this computer.")
parser.add_argument("--port", type=int, default=8600)
port = parser.parse_args().port
print(f"Recast is starting on http://127.0.0.1:{port}", flush=True)
uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning")
