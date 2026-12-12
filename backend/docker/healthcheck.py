"""Container health check: GET /health on the local app port.

Production allows only the API host names in TRUSTED_HOSTS, so the request carries the
first of them as its Host header (falls back to localhost in development images).
Exit 0 = healthy, 1 = unhealthy. Standard library only.
"""

import http.client
import os
import sys


def main() -> int:
    port = int(os.environ.get("PORT") or "10000")
    hosts = [h.strip() for h in (os.environ.get("TRUSTED_HOSTS") or "").split(",") if h.strip()]
    host_header = hosts[0] if hosts else "localhost"
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/health", headers={"Host": host_header})
        ok = conn.getresponse().status == 200
        conn.close()
        return 0 if ok else 1
    except OSError:
        return 1


if __name__ == "__main__":
    sys.exit(main())
