"""A worker decides when its result is ready and emits an event itself."""
import json
import os
import secrets
import subprocess
import time

time.sleep(1)
result = {"result": "ready", "receipt": secrets.token_hex(8)}
subprocess.run([os.environ["INTERRUPT_EMITTER"], "emit", "demo.ready", json.dumps(result)], check=True)
