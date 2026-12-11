"""Expose the SMART failure bit and ATA attribute 5 from the Scrutiny API."""

import json
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import urlopen
from uuid import UUID

API = "http://127.0.0.1:8080/api"


def get_data(path):
    with urlopen(f"{API}/{path}", timeout=3) as response:
        payload = json.load(response)
    if not payload["success"]:
        raise ValueError(f"Scrutiny API returned failure for {path}")
    return payload["data"]


def collect():
    lines = [
        "# HELP scrutiny_device_smart_failed Manufacturer-reported SMART failure.",
        "# TYPE scrutiny_device_smart_failed gauge",
        "# HELP scrutiny_device_reallocated_sectors Raw ATA reallocated-sector count.",
        "# TYPE scrutiny_device_reallocated_sectors gauge",
        "# HELP scrutiny_device_smart_last_collected_timestamp_seconds Last SMART collection time, or zero if unavailable.",
        "# TYPE scrutiny_device_smart_last_collected_timestamp_seconds gauge",
    ]
    for device_id, entry in get_data("summary")["summary"].items():
        device = entry["device"]
        if device["archived"]:
            continue

        host = device["host_id"].replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')
        labels = f'device="{UUID(device_id)}",host="{host}"'
        smart = entry.get("smart") or {}
        date = smart.get("collector_date")
        timestamp = datetime.fromisoformat(date.replace("Z", "+00:00")) if date else None
        if timestamp is not None and timestamp.utcoffset() is None:
            raise ValueError("SMART collection date has no timezone")
        lines.append(f"scrutiny_device_smart_last_collected_timestamp_seconds{{{labels}}} "
                     f"{int(timestamp.timestamp()) if timestamp else 0}")
        if not smart:
            continue
        # Bit 0 is the manufacturer's SMART failure flag. Bit 1 is Scrutiny's own assessment.
        lines.append(f"scrutiny_device_smart_failed{{{labels}}} {device['device_status'] & 1}")

        if device["device_protocol"] == "ATA":
            results = get_data(f"device/{UUID(device_id)}/details?duration_key=week")["smart_results"]
            # The details endpoint returns the newest daily bucket first.
            if results and (attribute := results[0]["attrs"].get("5")) is not None:
                lines.append(f"scrutiny_device_reallocated_sectors{{{labels}}} {attribute['raw_value']}")

    return ("\n".join(lines) + "\n").encode()


class MetricsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return

        try:
            response = collect()
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.log_error("SMART metrics collection failed: %s", error)
            self.send_error(503)
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.end_headers()
        self.wfile.write(response)

    def log_request(self, code="-", size="-"):
        if code != 200:
            super().log_request(code, size)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 9090), MetricsHandler).serve_forever()
