"""A stand-in for the gh CLI that tests put first on PATH.

It logs every call's arguments, with the JSON body as a last element when one was sent. Calls to
the stacks API answer from GH_STACKS, a JSON list of stacks; any other call prints GH_OUT.
GH_FAIL refuses every call and GH_STACK_FAIL only those to the stacks API.
"""

import json
import os
from unittest.mock import patch

SCRIPT = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
body = sys.stdin.read() if "--input" in args else ""
with open(os.environ["GH_LOG"], "a") as log:
    log.write(json.dumps(args + ([body] if body else [])) + "\\n")
path = next((arg for arg in args if arg.startswith("repos/")), "")
stacks = "/stacks" in path
if os.environ.get("GH_FAIL") or (stacks and os.environ.get("GH_STACK_FAIL")):
    sys.exit("gh: Validation Failed (HTTP 422)")
if stacks and body:
    print(json.dumps({"number": int(path.split("/")[-2]) if path.endswith("/add") else 5}))
elif stacks:
    number = int(path.rsplit("=", 1)[1])
    held = [stack for stack in json.loads(os.environ.get("GH_STACKS", "[]")) if number in stack["pull_requests"]]
    print(json.dumps([dict(stack, pull_requests=[{"number": each} for each in stack["pull_requests"]]) for stack in held]))
else:
    print(os.environ["GH_OUT"])
"""


def install(test, folder, out=""):
    """Put the stand-in on PATH for one test and return the path of its call log."""
    tools = folder / "bin"
    tools.mkdir()
    (tools / "gh").write_text(SCRIPT)
    (tools / "gh").chmod(0o755)
    log = folder / "gh.log"
    log.write_text("")
    env = patch.dict(os.environ, {"PATH": f"{tools}:{os.environ['PATH']}", "GH_LOG": str(log), "GH_OUT": out})
    env.start()
    test.addCleanup(env.stop)
    return log


def calls(log):
    """Return the logged calls, each a list of arguments."""
    return [json.loads(line) for line in log.read_text().splitlines()]
