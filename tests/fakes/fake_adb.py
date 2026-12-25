"""An adb that touches no phone: it writes down what it gets, and who has the locks then, and answers as told.

FAKE_ADB is a JSON: ``log`` (a file, one line per call), ``devices`` (serial -> state) and ``say`` (the start of a call ->
[code, output] or "hang")."""

import json
import os
import struct
import sys
import time
from pathlib import Path

conf = json.loads(os.environ["FAKE_ADB"])
args = sys.argv[1:]
try:
    held = sorted(json.loads((Path(os.environ["ORQ_HOME"]) / "locks.json").read_text(encoding="utf-8"))["holds"])
except (OSError, ValueError, KeyError):
    held = []
with open(conf["log"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"args": args, "held": held}) + "\n")
if args == ["devices"]:
    if "devices" in conf.get("say", {}):
        time.sleep(60)
    print("* daemon started successfully *\nList of devices attached")
    for serial, state in conf["devices"].items():
        print(f"{serial}\t{state}")
    sys.exit(0)
if args[0] == "-s":
    args = args[2:]
call = " ".join(args)
for start, answer in conf.get("say", {}).items():
    if call.startswith(start):
        if answer == "hang":
            time.sleep(60)
        print(answer[1])
        sys.exit(answer[0])
if call == "exec-out screencap -p":
    sys.stdout.buffer.write(b"[Warning] Multiple displays were found\n\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR"
                            + struct.pack(">II", 1080, 2400) + b"\r\n\x00\n" + b"\0\0\0\0IEND\xaeB`\x82")
elif call == "shell wm size":
    print("Physical size: 1440x3200\nOverride size: 1080x2400")
elif call.startswith("shell getprop"):
    print("Modelo X" if "model" in call else "15")
elif call.startswith("shell pidof"):
    print("77")
elif call.startswith("shell logcat"):
    print("--------- beginning of main")
    for n in range(400):
        print(f"12-24 10:00:00.000  {77 if n % 2 else 88}  99 E Unity   : Error {n}")
    print("12-24 10:00:01.000  88  99 E AndroidRuntime: Process: com.empresa.app")
elif args[0] == "pull":
    Path(args[2]).write_bytes(b"video")
