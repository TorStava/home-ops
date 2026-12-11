import json
import os
import ssl
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen
from uuid import UUID

SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")


def last_success():
    namespace = (SERVICE_ACCOUNT / "namespace").read_text().strip()
    token = (SERVICE_ACCOUNT / "token").read_text().strip()
    request = Request(
        "https://kubernetes.default.svc/apis/volsync.backube/v1alpha1"
        f"/namespaces/{namespace}/replicationsources/healthchecks-remote",
        headers={"Authorization": f"Bearer {token}"},
    )
    ca = ssl.create_default_context(cafile=str(SERVICE_ACCOUNT / "ca.crt"))
    with urlopen(request, context=ca, timeout=10) as response:
        return json.load(response).get("status", {}).get("lastSyncTime")


def main():
    ping_uuid = os.getenv("PING_UUID")
    if not ping_uuid:
        print("VolSync heartbeat is awaiting configuration.")
        return

    completed = last_success()
    if not completed:
        return
    age = datetime.now(timezone.utc) - datetime.fromisoformat(completed)
    if not timedelta(0) <= age < timedelta(minutes=10):
        return

    request = Request(
        f"{os.environ['HEALTHCHECKS_ROOT']}/ping/{UUID(ping_uuid)}",
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            if response.status != 200:
                raise SystemExit(f"Healthchecks returned HTTP {response.status}.")
    except (URLError, TimeoutError):
        raise SystemExit("Healthchecks ping failed.") from None


if __name__ == "__main__":
    main()
