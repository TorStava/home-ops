import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest

spec = importlib.util.spec_from_file_location("scrutiny_metrics", Path(__file__).resolve().parents[2] / "kubernetes/apps/observability/scrutiny/app/metrics.py")
metrics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(metrics)


def test_collection_timestamps_and_missing_first_reading():
    devices = {
        "00000000-0000-0000-0000-000000000001": {"device": {"archived": False, "host_id": "test", "device_status": 0, "device_protocol": "NVME"}, "smart": {"collector_date": "2020-01-01T00:00:00Z"}},
        "00000000-0000-0000-0000-000000000002": {"device": {"archived": False, "host_id": "test"}, "smart": None},
        "00000000-0000-0000-0000-000000000003": {"device": {"archived": True, "host_id": "test"}, "smart": None},
    }
    with patch.object(metrics, "get_data", return_value={"summary": devices}):
        output = metrics.collect().decode()
    assert 'scrutiny_device_smart_last_collected_timestamp_seconds{device="00000000-0000-0000-0000-000000000001",host="test"} 1577836800' in output
    assert 'scrutiny_device_smart_last_collected_timestamp_seconds{device="00000000-0000-0000-0000-000000000002",host="test"} 0' in output
    assert 'device="00000000-0000-0000-0000-000000000003"' not in output


@pytest.mark.parametrize("date", ["2020-01-01T01:00:00+01:00", "2020-01-01T00:00:00.123Z"])
def test_collection_date_accepts_timezone_and_fractional_seconds(date):
    entry = {"device": {"archived": False, "host_id": "test", "device_status": 0,
                        "device_protocol": "NVME"}, "smart": {"collector_date": date}}
    with patch.object(metrics, "get_data", return_value={"summary": {"00000000-0000-0000-0000-000000000001": entry}}):
        assert b"} 1577836800\n" in metrics.collect()
