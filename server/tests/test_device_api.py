"""Device API: the Kindle's "Frame content" page (/api/settings) and Claude Code usage (/api/usage)."""

import json
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from kindaframe import boards, usage
from kindaframe.app import create_app
from kindaframe.boards.base import BoardContext, SourceCache
from kindaframe.public import create_public_app, dispatch, sign
from kindaframe.settings_store import ConfigStore

from .conftest import H, W

KEY = "k" * 64
TZ = ZoneInfo("Asia/Ho_Chi_Minh")
JSON = {"content-type": "application/json"}


@pytest.fixture
def apps(tmp_path):
    base = tmp_path / "config.toml"
    base.write_text('mode = "art"\n[boards.daily]\ncalendars = ["https://cal.example/secret.ics"]\n')
    store = ConfigStore(base, tmp_path / "state")
    lan = create_app(store=store)
    return lan, create_public_app(lan, KEY), store


@pytest.fixture
def lan(apps):
    return TestClient(dispatch(apps[0], apps[1]), base_url="http://testserver:8787")


@pytest.fixture
def public(apps):
    return TestClient(dispatch(apps[0], apps[1]), base_url="http://testserver:8788")


def signed(method, path, body=b"", key=KEY, ts=None):
    ts = str(int(time.time()) if ts is None else ts)
    return {"X-KF-Time": ts, "X-KF-Sig": sign(key, method, path, "", ts, body), **JSON}


# ---------------------------------------------------------------- settings


def test_get_settings_shows_choices_but_no_private_values(lan):
    r = lan.get("/api/settings")
    assert r.status_code == 200
    d = r.json()
    assert d["mode"] == "art" and "dashboard" in d["modes"]
    assert set(d["art"]["all"]) >= set(d["art"]["generators"])
    assert d["mixed"]["schedule"][0] == ["06:00", "dashboard"]
    assert "secret" not in r.text and "calendar" not in r.text


def test_patch_saves_and_keeps_other_overrides(lan, apps):
    store = apps[2]
    r = lan.post("/api/settings", json={"mode": "dashboard", "art": {"generators": ["ridgelines"]}})
    assert r.status_code == 200 and r.json()["mode"] == "dashboard"
    assert store.current.mode == "dashboard" and store.current.art.generators == ("ridgelines",)
    lan.post("/api/settings", json={"photo": {"fit": "pad"}})
    assert store.current.art.generators == ("ridgelines",) and store.current.photo.fit == "pad"
    assert store.current.boards["daily"]["calendars"] == ["https://cal.example/secret.ics"], "untouched"


@pytest.mark.parametrize("patch", [
    {"mode": "tv"},                                  # invalid value
    {"art": {"generators": []}},                     # empty list
    {"art": {"generators": "ridgelines"}},               # not a list
    {"boards": {"daily": {"calendars": []}}},        # not editable from the Kindle
    {"timezone": "UTC"},
    {"photo": {"dir": "/etc"}},
    {}, [], "art",
])
def test_bad_patches_are_400_and_change_nothing(lan, apps, patch):
    before = apps[2].overrides()
    r = lan.post("/api/settings", content=json.dumps(patch), headers=JSON)
    assert r.status_code == 400 and "error" in r.json()
    assert apps[2].overrides() == before


def test_lan_post_must_be_json(lan):
    # A form on another website can post urlencoded/plain text cross-site, but not application/json.
    assert lan.post("/api/settings", content=b'{"mode":"photo"}', headers={"content-type": "text/plain"}).status_code == 415
    assert lan.post("/api/usage", data={"source": "x"}).status_code == 415


def test_settings_change_clears_prepared_frames(lan, apps):
    lan.get("/frame.png", params={"w": W, "h": H})
    assert apps[0].state.cache.last is not None
    lan.post("/api/settings", json={"art": {"order": "cycle"}})
    assert apps[2].current.art.order == "cycle"


def test_away_settings_need_a_signature_covering_the_body(public, apps):
    assert public.get("/api/settings").status_code == 401
    r = public.get("/api/settings", headers=signed("GET", "/api/settings"))
    assert r.status_code == 200 and r.json()["mode"] == "art"

    body = json.dumps({"mode": "photo"}).encode()
    tampered = json.dumps({"mode": "dashboard"}).encode()
    assert public.post("/api/settings", content=tampered, headers=signed("POST", "/api/settings", body)).status_code == 401
    assert public.post("/api/settings", content=body, headers=signed("POST", "/api/settings")).status_code == 401
    h = signed("POST", "/api/settings", body)
    assert public.post("/api/settings", content=body, headers=h).status_code == 200
    assert apps[2].current.mode == "photo"
    assert public.post("/api/settings", content=body, headers=h).status_code == 401, "replay"


def test_away_still_exposes_nothing_else(public):
    for path in ("/settings", "/healthz", "/preview.png", "/photos/thumb"):
        assert public.get(path, headers=signed("GET", path)).status_code == 404


def test_get_signature_without_body_is_unchanged():
    # The frame signature the Kindle already sends must stay valid.
    assert sign(KEY, "GET", "/frame.png", "w=1", "1") == sign(KEY, "GET", "/frame.png", "w=1", "1", b"")


# ---------------------------------------------------------------- usage

NOW = datetime(2026, 11, 28, 15, 30, tzinfo=TZ)
T = NOW.timestamp()


def payload(**over):
    p = {
        "source": "think-arch",
        "model": {"display_name": "Opus 5.5"},
        "rate_limits": {"five_hour": {"used_percentage": 23.46, "resets_at": int(T + 2.5 * 3600)},
                        "seven_day": {"used_percentage": 41.2, "resets_at": int(T + 3 * 86400)}},
        "context_window": {"used_percentage": 37, "context_window_size": 200000},
        "cost": {"total_cost_usd": 1.234},
        "transcript_path": "/home/someone/secret.jsonl",
        "workspace": {"current_dir": "/home/someone/private"},
    }
    p.update(over)
    return p


def test_normalize_keeps_only_what_the_board_shows():
    s = usage.normalize(payload(), T)
    assert s["five_hour"] == {"pct": 23.5, "resets_at": int(T + 2.5 * 3600)}
    assert s["context"] == {"pct": 37.0, "size": 200000} and s["session_usd"] == 1.23
    assert "secret" not in json.dumps(s) and "private" not in json.dumps(s)


@pytest.mark.parametrize("bad", [[], {"source": "a b"}, {"source": "x" * 41}, {"source": 3}])
def test_normalize_rejects_bad_payloads(bad):
    with pytest.raises(usage.UsageError):
        usage.normalize(bad, T)


def test_summary_limits_from_newest_snapshot_that_has_them(tmp_path):
    usage.record(tmp_path, usage.normalize(payload(), T - 600))
    # A newer snapshot from another machine without limits (e.g. before its first API response).
    usage.record(tmp_path, usage.normalize({"source": "laptop", "context_window": {"used_percentage": 5}}, T - 60))
    s = usage.summary(tmp_path, NOW)
    assert s["five_hour"]["pct"] == 23.5 and s["five_hour"]["reset"] == "resets 18:00"
    assert s["seven_day"]["reset"] == "resets Tue 15:30"
    assert s["context"]["pct"] == 5.0 and s["source"] == "laptop" and s["updated"] == "1 min ago"


def test_summary_handles_passed_resets_and_staleness(tmp_path):
    p = payload()
    p["rate_limits"]["five_hour"]["resets_at"] = int(T - 60)
    usage.record(tmp_path, usage.normalize(p, T - 3 * 3600))
    s = usage.summary(tmp_path, NOW)
    assert s["five_hour"]["pct"] is None and "reset since" in s["five_hour"]["reset"]
    assert usage.summary(tmp_path, datetime.fromtimestamp(T + 7 * 3600, TZ)) is None
    assert usage.summary(tmp_path / "nothing", NOW) is None


def test_usage_endpoint_lan_and_away(lan, public, apps):
    assert lan.post("/api/usage", json=payload()).status_code == 200
    body = json.dumps(payload(source="laptop")).encode()
    assert public.post("/api/usage", content=body).status_code == 401
    assert public.post("/api/usage", content=body, headers=signed("POST", "/api/usage", body)).status_code == 200
    assert set(usage.load(apps[2].current.state_dir)) == {"think-arch", "laptop"}
    assert lan.post("/api/usage", json={"source": "bad name"}).status_code == 400


def test_board_shows_the_usage_block_only_when_there_is_data():
    def html(u, landscape=False):
        w, h = (H, W) if landscape else (W, H)
        ctx = BoardContext(now=NOW, tz=TZ, cache=SourceCache(), battery=50, w=w, h=h,
                           orient="left" if landscape else "portrait", http=lambda url: b"", usage=u)
        return boards.render_html("daily", {}, ctx)

    assert "Claude Code" not in html(None)
    u = {"updated": "2 min ago", "source": "think-arch", "session_usd": 1.2,
                "five_hour": {"label": "5-hour limit", "short": "5-hour", "pct": 23.5, "reset": "resets 18:00"},
                "seven_day": {"label": "Weekly limit", "short": "Week", "pct": None, "reset": "reset since last update"},
                "context": {"label": "Context", "short": "Context", "pct": 37.0, "reset": "Opus 5.5 of 200k"}}
    out = html(u, landscape=True)
    assert "Claude Code" in out and "24%" in out and "width: 23.5%" in out and "—" in out
    assert 'class="ig-tex ig-hatch"' in out, "an unknown value is hatched, never a grey fill"
    assert "resets 18:00" in out and "Opus 5.5 of 200k" in out and "2 min ago · think-arch" in out
    portrait = html(u)
    assert "resets 18:00" in portrait and "Opus 5.5 of 200k" not in portrait, "portrait: account limits only"


# ---------------------------------------------------------------- ccusage costs

def cc(today, week, block, tokens=2_000_000, ends=None):
    return {"today": {"cost_usd": today, "tokens": tokens}, "week": {"cost_usd": week, "tokens": tokens * 5},
            "block": {"cost_usd": block, "tokens": tokens // 2, "ends_at": int(ends or T + 3600)}}


def test_costs_add_up_across_machines_and_merge_with_the_status_line(tmp_path):
    usage.record(tmp_path, usage.normalize(payload(source="glorious-arch"), T - 300))
    usage.record(tmp_path, usage.normalize({"source": "glorious-arch", "ccusage": cc(13.78, 135.7, 5.0)}, T - 120))
    usage.record(tmp_path, usage.normalize({"source": "think-arch", "ccusage": cc(1.22, 10.0, 1.0)}, T - 60))
    stored = usage.load(tmp_path)["glorious-arch"]
    assert "five_hour" in stored and "ccusage" in stored, "status line and ccusage fields kept side by side"
    s = usage.summary(tmp_path, NOW)
    assert [(c["label"], c["value"]) for c in s["costs"]] == [
        ("This 5 h", "$6.00 · 2.0M tokens"),
        ("Today", "$15.00 · 4.0M tokens"),
        ("This week", "$145.70 · 20.0M tokens"),
    ]
    assert s["costs"][1]["usd"] == "$15.00" and s["costs"][1]["tokens"] == "4.0M" and s["costs"][1]["short"] == "Today"
    assert s["cost_sources"] == 2
    # Limits/context still come from the status line, even though ccusage pushed more recently.
    assert s["five_hour"]["pct"] == 23.5 and s["context"]["pct"] == 37.0


def test_finished_block_and_old_costs_drop_out(tmp_path):
    usage.record(tmp_path, usage.normalize({"source": "a", "ccusage": cc(2.0, 9.0, 1.0, ends=T - 10)}, T - 60))
    s = usage.summary(tmp_path, NOW)
    assert [c["label"] for c in s["costs"]] == ["Today", "This week"]
    assert usage.summary(tmp_path, datetime.fromtimestamp(T + 7 * 3600, TZ)) is None


@pytest.mark.parametrize("bad", [{"today": {"cost_usd": "1"}}, {"today": {"cost_usd": -1}}, {"week": 5}, []])
def test_bad_ccusage_parts_are_dropped(bad):
    assert "ccusage" not in usage.normalize({"source": "a", "ccusage": bad}, T)


def test_board_lists_costs():
    ctx = BoardContext(now=NOW, tz=TZ, cache=SourceCache(), battery=50, w=W, h=H, orient="portrait",
                       http=lambda url: b"", usage={"updated": "just now", "source": "a",
                                                    "costs": [{"label": "Today", "short": "Today", "usd": "$15.00",
                                                               "dollars": "$15", "tokens": "4.0M", "value": "$15.00 · 4.0M tokens"}]})
    out = boards.render_html("daily", {}, ctx)
    assert "Claude Code" in out and "$15" in out and "kf-costs" in out


def test_month_and_year_come_from_stored_history(tmp_path):
    def months(**m):
        return {"source": "a", "ccusage": {"today": {"cost_usd": 1.0},
                "months": {k.replace("_", "-")[1:]: {"cost_usd": v, "tokens": 1_500_000_000} for k, v in m.items()}}}
    usage.record(tmp_path, usage.normalize(months(_2026_10=1557.1, _2026_11=2905.0, _2025_12=99.0), T - 600))
    # Later the October logs are deleted (cleanupPeriodDays) and November is reported lower by mistake:
    usage.record(tmp_path, usage.normalize(months(_2026_11=2900.0), T - 60))
    usage.record(tmp_path, usage.normalize({"source": "b", "ccusage": {"months": {"2026-11": {"cost_usd": 26.33, "tokens": 79_000_000}}}}, T - 30))
    rows = {c["label"]: c["value"] for c in usage.summary(tmp_path, NOW)["costs"]}
    assert rows["This month"] == "$2,931.33 · 1.58B tokens"
    assert rows["This year"] == "$4,488.43 · 3.08B tokens", "Oct kept, last year's Dec left out"


@pytest.mark.parametrize("bad", [{"2026-13": {"cost_usd": 1}}, {"nov": {"cost_usd": 1}}, {"2026-11": {"cost_usd": "1"}}, {"2026-11": 5}])
def test_bad_months_are_dropped(bad):
    assert "months" not in usage.normalize({"source": "a", "ccusage": {"months": bad}}, T)


def test_settings_page_loads_the_design_system_files(lan):
    page = lan.get("/settings").text
    assert 'class="ig-web"' in page and "/ig/bundle.css" in page
    for path in ("/ig/tokens.css", "/ig/bundle.css", "/ig/fonts/Literata-Variable.woff2"):
        r = lan.get(path)
        assert r.status_code == 200 and len(r.content) > 1000, path
    assert lan.get("/ig/fonts/Literata-Variable.woff2").headers["content-type"] == "font/woff2"
    for bad in ("/ig/icons.html", "/ig/../intaglio.py", "/ig/licenses/OFL-Literata.txt", "/ig/%2e%2e/web.py"):
        assert lan.get(bad).status_code == 404, bad


def test_away_port_does_not_serve_the_design_system_files(public):
    assert public.get("/ig/bundle.css", headers=signed("GET", "/ig/bundle.css")).status_code == 404


def test_event_rows_are_budgeted_when_the_usage_block_is_shown():
    from .test_dashboard import NOW as DAY, SETTINGS, TZ as DTZ, fake_http  # the calendar fixture's day
    u = {"updated": "now", "source": "a", "five_hour": {"label": "5", "short": "5-hour", "pct": 1.0, "reset": ""}}
    def html(w, h, usage):
        ctx = BoardContext(now=DAY, tz=DTZ, cache=SourceCache(), battery=50, w=w, h=h,
                           orient="left" if w > h else "portrait", http=fake_http, usage=usage)
        return boards.render_html("daily", SETTINGS, ctx)
    assert html(H, W, None).count('class="ig-event"') > html(H, W, u).count('class="ig-event"') <= 2
    assert html(W, H, u).count('class="ig-event"') <= 1
