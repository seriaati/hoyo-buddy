import json
import subprocess
import time
import urllib.error
import urllib.request

HEALTH_TIMEOUT = 300


def pm2_processes() -> list[dict]:
    result = subprocess.run(["pm2", "jlist"], check=True, capture_output=True, text=True)
    return json.loads(result.stdout)


def run(command: list[str]) -> None:
    subprocess.run(command, check=True)


def is_healthy(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


def wait_for_health(url: str, process_name: str) -> bool:
    deadline = time.time() + HEALTH_TIMEOUT
    while time.time() < deadline:
        proc = next((p for p in pm2_processes() if p["name"] == process_name), None)
        if proc is None or proc["pm2_env"]["status"] == "errored":
            return False

        if is_healthy(url):
            return True
        time.sleep(2)

    return False
