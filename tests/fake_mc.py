"""Stands in for ``mc`` in tests. It passes the command to the local stand-in, which decides, and prints the answer.

The form of the answers was copied from the real ``mc`` (RELEASE.2026-09-19T15-24-59Z), which talked to a local test server.
"""

import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

if __name__ == "__main__":
    scheme, _, rest = os.environ["MC_HOST_avf"].partition("://")
    login, _, host = rest.rpartition("@")
    arguments = sys.argv[1:]
    if "--policy" in arguments:
        place = arguments.index("--policy") + 1
        with open(arguments[place], encoding="utf-8") as file:
            arguments[place] = file.read()
    body = {"login": login.split(":"), "arguments": arguments, "environment": sorted(os.environ)}
    try:
        answer = build_opener(ProxyHandler({})).open(Request(f"{scheme}://{host}/stand-in/mc", json.dumps(body).encode(), method="POST"), timeout=20)
        print(answer.read().decode(), end="")
    except HTTPError as exc:
        reason = {"Code": exc.read().decode(), "Message": "server text", "RequestID": "1"}
        print(json.dumps({"status": "error", "error": {"message": "Unable.", "cause": {"message": "server text", "error": reason}, "type": "fatal"}}))
        sys.exit(1)
    except (URLError, OSError):
        print(json.dumps({"status": "error", "error": {"message": "Unable.", "cause": {"message": "no answer", "error": {"Op": "Get"}}, "type": "fatal"}}))
        sys.exit(1)
