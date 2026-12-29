import json
import os
import subprocess

subprocess.run([*json.loads(os.environ["INTERRUPT_PUBLISH"]), "demo.ready", "ready"],
               input=os.environ["INTERRUPT_PARAMS"].encode(), check=True)
