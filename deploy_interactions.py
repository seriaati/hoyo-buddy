"""Blue/green deploy for the interactions workers (run_interactions.py).

Both ports are listed in the proxy, which health-checks them and retries the other port when one
refuses connections. A deploy starts the idle color, waits until it is healthy, then stops the old
one; pm2's SIGINT closes the old worker's socket and it drains its in-flight interactions.

First deploy: start one worker by hand, e.g.
pm2 start run_interactions.py --name hb-interactions-blue --interpreter ./.venv/bin/python \
    --interpreter-args -OO --kill-timeout 900000 --no-treekill -- --sentry --search \
    --interactions_port 9100
"""

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

from dotenv import dotenv_values

PROCESS_PREFIX = "hb-interactions"
PORTS = {"blue": 9100, "green": 9101}
HEALTH_TIMEOUT = 300
# Longer than the proxy's health check interval, so it routes to the new worker before the old
# one stops
PROXY_PICKUP_WAIT = 10
# Drain waits up to 15 minutes for in-flight interactions, pm2 must not SIGKILL before that
KILL_TIMEOUT_MS = 16 * 60 * 1000


def pm2_processes() -> list[dict]:
    result = subprocess.run(["pm2", "jlist"], check=True, capture_output=True, text=True)
    return json.loads(result.stdout)


def run(command: list[str]) -> None:
    print(f"$ {' '.join(command)}")
    subprocess.run(command, check=True)


def health_host() -> str:
    host = dotenv_values(".env").get("INTERACTIONS_HOST") or "127.0.0.1"
    return "127.0.0.1" if host == "0.0.0.0" else host


def wait_for_health(port: int, process_name: str) -> bool:
    url = f"http://{health_host()}:{port}/health"
    deadline = time.time() + HEALTH_TIMEOUT
    while time.time() < deadline:
        proc = next((p for p in pm2_processes() if p["name"] == process_name), None)
        if proc is None or proc["pm2_env"]["status"] == "errored":
            print(f"'{process_name}' crashed during startup")
            return False

        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(2)

    print(f"'{process_name}' did not become healthy within {HEALTH_TIMEOUT}s")
    return False


def worker_args(old_env: dict, new_port: int) -> list[str]:
    args: list[str] = list(old_env.get("args") or [])
    if "--interactions_port" in args:
        index = args.index("--interactions_port")
        args[index + 1] = str(new_port)
    else:
        args.extend(["--interactions_port", str(new_port)])
    return args


def main() -> None:
    workers = [
        p
        for p in pm2_processes()
        if p["name"].startswith(PROCESS_PREFIX) and p["pm2_env"]["status"] == "online"
    ]
    if len(workers) != 1:
        names = [p["name"] for p in workers]
        print(f"Expected exactly one online interactions worker, found {names}")
        sys.exit(1)

    old = workers[0]
    old_name = old["name"]
    old_color = old_name.removeprefix(f"{PROCESS_PREFIX}-")
    new_color = "green" if old_color == "blue" else "blue"
    new_name = f"{PROCESS_PREFIX}-{new_color}"
    new_port = PORTS[new_color]
    old_env = old["pm2_env"]

    # A stopped or errored leftover with the new name would make pm2 start fail
    if any(p["name"] == new_name for p in pm2_processes()):
        run(["pm2", "delete", new_name])

    command = [
        "pm2",
        "start",
        old_env["pm_exec_path"],
        "--name",
        new_name,
        "--interpreter",
        old_env["exec_interpreter"],
        "--kill-timeout",
        str(KILL_TIMEOUT_MS),
        # SIGINT must reach only the worker: its process pool keeps drawing cards while it drains
        "--no-treekill",
    ]
    if old_env.get("node_args"):
        command.extend(["--interpreter-args", " ".join(old_env["node_args"])])
    command.extend(["--", *worker_args(old_env, new_port)])

    run(command)
    if not wait_for_health(new_port, new_name):
        run(["pm2", "delete", new_name])
        print(f"Deploy failed, '{old_name}' is still serving")
        sys.exit(1)

    print(f"'{new_name}' is healthy on port {new_port}")
    time.sleep(PROXY_PICKUP_WAIT)

    print(f"Stopping '{old_name}', it drains in-flight interactions first")
    run(["pm2", "delete", old_name])
    run(["pm2", "save"])
    print(f"Deployed: '{new_name}' on port {new_port}")


if __name__ == "__main__":
    main()
