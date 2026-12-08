"""Rolling restart for the web API replicas (hb-api-a and hb-api-b in pm2.json).

Traefik balances the API across both replicas and health-checks them (traefik/hb-api.yml), so
restarting one at a time keeps the API up. pm2's SIGINT makes uvicorn close its socket, then
finish its in-flight requests.

First deploy, replacing the single hb-api process: pm2 start pm2.json --only "hb-api-a,hb-api-b",
point Cloudflare Tunnel at Traefik's api entrypoint (127.0.0.1:9081), then
pm2 delete hb-api && pm2 save
"""

import sys
import time

from deploy_common import run, wait_for_health

REPLICAS = {"hb-api-a": 9200, "hb-api-b": 9201}
# Longer than the proxy's health check interval, so it routes to a restarted replica again before
# the other one stops
PROXY_PICKUP_WAIT = 10


def health_url(port: int) -> str:
    return f"http://127.0.0.1:{port}/api/health"


def main() -> None:
    for name, port in REPLICAS.items():
        other = next(other for other in REPLICAS if other != name)
        # Restarting this replica while the other one is down would take the API offline
        if not wait_for_health(health_url(REPLICAS[other]), other):
            sys.exit(1)

        run(["pm2", "restart", name])
        if not wait_for_health(health_url(port), name):
            sys.exit(1)

        time.sleep(PROXY_PICKUP_WAIT)


if __name__ == "__main__":
    main()
