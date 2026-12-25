import datetime

import pytest

from app.fake_tms import FakeTMS
from app.tms_client import (TMSClient, TMSClientError, TokenBucket,
                            deterministic_key, shared_bucket)
from tests.conftest import make_ndr


def make_client(fake, sleeps=None, key="k", **kw):
    sleeps = sleeps if sleeps is not None else []
    return TMSClient(
        base_url="http://fake-tms",
        api_key=key,
        rate_per_min=100000,
        max_retries=kw.pop("max_retries", 4),
        _transport=fake.transport,
        _sleep=sleeps.append,
        shared_bucket_enabled=False,
        **kw,
    )


def test_deterministic_key_is_stable_and_payload_sensitive():
    k1 = deterministic_key("AWB1", "reattempt", {"date": "2026-12-18", "slot": "morning"})
    k2 = deterministic_key("AWB1", "reattempt", {"slot": "morning", "date": "2026-12-18"})
    k3 = deterministic_key("AWB1", "reattempt", {"date": "2026-12-18", "slot": "evening"})
    assert k1 == k2
    assert k1 != k3
    assert k1.startswith("reattempt-")


def test_retries_500_with_backoff_then_succeeds():
    fake = FakeTMS(today=datetime.date(2026, 12, 16))
    fake.register_ndr(make_ndr())
    fake.inject({"method": "GET", "path_contains": "/v1/ndr", "status": 500, "times": 2})
    sleeps = []
    client = make_client(fake, sleeps)
    ndr = client.get_ndr_for_awb("AWB0001")
    assert ndr["awb"] == "AWB0001"
    assert client.stats["retries"] == 2
    assert len(sleeps) == 2
    assert 0 < sleeps[0] < 1 and 0 < sleeps[1] < 1.5


def test_429_honours_retry_after_header():
    fake = FakeTMS(today=datetime.date(2026, 12, 16))
    fake.register_ndr(make_ndr())
    fake.inject({"method": "GET", "path_contains": "/v1/ndr", "status": 429,
                 "headers": {"retry-after": "1.5"}, "times": 1})
    sleeps = []
    client = make_client(fake, sleeps)
    assert client.get_ndr_for_awb("AWB0001")["awb"] == "AWB0001"
    assert sleeps == [1.5]
    assert client.stats["rate_limited"] == 1


def test_4xx_validation_error_is_not_retried():
    fake = FakeTMS(today=datetime.date(2026, 12, 16))
    fake.register_ndr(make_ndr())
    sleeps = []
    client = make_client(fake, sleeps)
    with pytest.raises(TMSClientError) as e:
        client.schedule_reattempt("AWB0001", "2026-12-01", "morning", "n",
                                  deterministic_key("AWB0001", "reattempt", {}))
    assert e.value.status == 422
    assert e.value.code == "BAD_DATE"
    assert sleeps == []
    assert client.stats["retries"] == 0


def test_pagination_follows_next_page_until_null():
    fake = FakeTMS(today=datetime.date(2026, 12, 16))
    for i in range(5):
        fake.register_ndr(make_ndr(awb=f"AWB{i:04d}"))
    client = make_client(fake)
    rows = list(client.iter_all_ndr(status="open", per_page=2))
    assert [r["awb"] for r in rows] == [f"AWB{i:04d}" for i in range(5)]
    assert sum(1 for m, p in fake.calls if p.startswith("/v1/ndr?")) == 3


def test_lost_response_retried_with_same_key_does_not_double_reschedule():
    fake = FakeTMS(today=datetime.date(2026, 12, 16))
    fake.register_ndr(make_ndr())
    fake.inject({"method": "POST", "path_contains": "/reattempt", "lose_after_write": True, "times": 1})
    client = make_client(fake)
    key = deterministic_key("AWB0001", "reattempt", {"date": "2026-12-18", "slot": "morning"})
    resp = client.schedule_reattempt("AWB0001", "2026-12-18", "morning", "test", key)
    assert resp["status"] == "REATTEMPT_SCHEDULED"
    ship = fake.shipment("AWB0001")
    assert ship["next_attempt"] == {"date": "2026-12-18", "slot": "morning"}
    assert len(fake.timeline_events("AWB0001", "REATTEMPT_SCHEDULED")) == 1
    assert len(fake.writes_for("AWB0001")) == 1
    keys = [w["key"] for w in fake.write_calls if "/reattempt" in w["path"]]
    assert len(keys) == 2 and keys[0] == keys[1]
    assert client.stats["retries"] == 1


def test_network_failure_gives_up_after_max_retries():
    fake = FakeTMS(today=datetime.date(2026, 12, 16))
    fake.register_ndr(make_ndr())
    fake.inject({"method": "GET", "path_contains": "/v1/ndr", "lose_after_write": True, "times": 10})
    client = make_client(fake, max_retries=2)
    with pytest.raises(TMSClientError) as e:
        client.get_ndr_for_awb("AWB0001")
    assert e.value.code == "NETWORK"
    assert client.stats["retries"] == 2


def test_token_bucket_is_shared_per_base_url_and_key():
    b1 = shared_bucket("http://x", "key-a", 30)
    b2 = shared_bucket("http://x", "key-a", 30)
    b3 = shared_bucket("http://x", "key-b", 30)
    assert b1 is b2
    assert b1 is not b3
    assert isinstance(TokenBucket(30), TokenBucket)


def test_pincode_check_uses_cache():
    fake = FakeTMS(today=datetime.date(2026, 12, 16))
    client = make_client(fake)
    r1 = client.check_pincode("560038")
    r2 = client.check_pincode("560038")
    assert r1["serviceable"] is True and r2["serviceable"] is True
    assert len([1 for m, p in fake.calls if p.startswith("/v1/pincodes/")]) == 1
    assert client.check_pincode("999999")["serviceable"] is False
