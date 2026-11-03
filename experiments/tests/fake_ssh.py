import json
import os
import sys
import time

log_path = os.environ["FAKE_SSH_LOG"]
with open(log_path, "a", encoding="utf-8") as stream:
    stream.write(json.dumps(sys.argv[1:]) + "\n")

command = sys.argv[-1]
if "outage.sh" in command and "pkill" not in command:
    print("wan_state=down ts=1790000000.125", flush=True)
    print("log line on stderr", file=sys.stderr, flush=True)
    if "slow" in os.environ.get("FAKE_SSH_MODE", ""):
        time.sleep(30)
    print("wan_state=up ts=1790000030.500", flush=True)
    sys.exit(int(os.environ.get("FAKE_SSH_RC", "0")))
if "fail" in command:
    print("it broke", file=sys.stderr)
    sys.exit(7)
print("hello from fake ssh")
