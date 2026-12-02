"""Timed refresh while asleep: the X-Frame-Wake schedule."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from kindaframe import config, wake
from kindaframe.app import create_app

from .conftest import H, W

TZ = ZoneInfo("Asia/Tokyo")


def test_next_wakes_counts_from_now_and_rolls_over_days():
    now = datetime(2026, 11, 29, 17, 0, tzinfo=TZ)
    s = wake.next_wakes((360, 1080), now)  # 06:00, 18:00
    assert s[:3] == [3600, 13 * 3600, 25 * 3600]
    assert len(s) == wake.AHEAD and s == sorted(s)


def test_exactly_at_a_wake_time_means_the_next_one():
    now = datetime(2026, 11, 29, 18, 0, tzinfo=TZ)
    assert wake.next_wakes((360, 1080), now)[0] == 12 * 3600


def test_off_and_header_format():
    now = datetime(2026, 11, 29, 17, 0, tzinfo=TZ)
    assert wake.header((), now) == "none"
    assert wake.header((1080,), now).split(",")[:2] == ["3600", str(25 * 3600)]


def test_dst_change_uses_real_instants():
    # Berlin, 2026-10-25 03:00 -> 02:00: from 18:00 the day before to 06:00 is 13 real hours, not 12.
    now = datetime(2026, 10, 24, 18, 0, tzinfo=ZoneInfo("Europe/Berlin"))
    assert wake.next_wakes((360,), now)[0] == 13 * 3600


def test_config_accepts_list_or_string_and_validates():
    assert config.parse({"wake_at": ["18:00", "06:00"]}).wake_at == (360, 1080)
    assert config.parse({"wake_at": "06:00, 18:00"}).wake_at == (360, 1080)
    assert config.parse({}).wake_at == ()
    with pytest.raises(config.ConfigError):
        config.parse({"wake_at": ["6pm"]})


def test_frame_response_carries_the_wake_header(tmp_path):
    c = TestClient(create_app(config.parse({"wake_at": ["06:00", "18:00"]}, state_dir=tmp_path)))
    r = c.get("/frame.png", params={"w": W, "h": H})
    secs = [int(x) for x in r.headers["x-frame-wake"].split(",")]
    assert len(secs) == wake.AHEAD and 0 < secs[0] <= 12 * 3600
    off = TestClient(create_app(config.parse({}, state_dir=tmp_path)))
    assert off.get("/frame.png", params={"w": W, "h": H}).headers["x-frame-wake"] == "none"
