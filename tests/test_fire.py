"""fire_risk.py, on made-up answers in the shapes that the real services gave on Dec 28, 2026."""

import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

import fire_risk as fire

NOW = datetime(2026, 9, 1, 20, 30, tzinfo=timezone.utc).timestamp()
CRAG = (34.343, -117.975)
ANF = "Angeles National Forest"
HIGH = {ANF: ("high", NOW - 3600)}


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


class World:
    """The services, as they'd answer."""

    def __init__(self):
        self.now, self.down, self.asked = NOW, set(), []
        self.temp, self.rh, self.wind, self.gust = 25.0, 30, 15.0, 25.0  # km/h, as the service gives it
        self.forest, self.alerts, self.erc, self.years = ANF, [], 40.0, "2005"
        self.before = lambda days_ago: self.erc
        self.at = [(1, 34.332, -118.030, 5450)]  # id, lat, lng, feet

    def fetch(self, url, body=None, timeout=0):
        q = (body or {}).get("query", "")
        kind = next(k for k in ("alerts", "points", "gridpoints", "MapServer", "stationMetaData", "nfdrMinMax", "percentileLevels") if f"/{k}" in url or k in q)
        self.asked.append(kind)
        if kind in self.down:
            raise urllib.error.URLError("down")
        span = iso(NOW - 7200) + "/P2DT1H"

        def f(v, uom="wmoUnit:percent"):
            return {"uom": uom, "values": [{"validTime": span, "value": v}]}

        def fems(rows):
            return {"data": {kind: {"data": rows}}}

        return {
            "alerts": lambda: {"features": [{"properties": a} for a in self.alerts]},
            "points": lambda: {"properties": {"forecastGridData": "https://api.weather.gov/gridpoints/LOX/166,56"}},
            "gridpoints": lambda: {"properties": {"elevation": {"value": 1718.0}, "temperature": f(self.temp, "wmoUnit:degC"), "relativeHumidity": f(self.rh), "windSpeed": f(self.wind, "wmoUnit:km_h-1"), "windGust": f(self.gust, "wmoUnit:km_h-1")}},
            "MapServer": lambda: {"features": [{"attributes": {"forestname": self.forest}}] if self.forest else []},
            "stationMetaData": lambda: fems([{"station_id": i, "station_name": f"STATION {i}", "latitude": a, "longitude": b, "elevation": h, "station_status": "A", "first_observation": self.years} for i, a, b, h in self.at]),
            "nfdrMinMax": lambda: fems([{"station_id": i, "summary_date": f"{datetime(2026, 9, 1) - timedelta(days=n):%Y-%m-%d}", "energy_release_component_max": self.before(n) if n else self.erc, "burning_index_max": None} for i, *_ in self.at for n in range(130)]),
            "percentileLevels": lambda: fems([{"station_id": 1, **{k: {"50th": "44.9", "60th": "48.9", "70th": "53.7", "80th": "59.0", "90th": "63.9", "97th": "68.2"} for k in ("energy_release_component_max", "burning_index_max")}}]),
        }[kind]()

    def alert(self, event, start=NOW - 60, end=NOW + 36000, **more):
        self.alerts.append({"event": event, "status": "Actual", "messageType": "Alert", "onset": iso(start), "effective": iso(NOW - 60), "ends": iso(end), "expires": iso(NOW + 600), "areaDesc": "", **more})

    def judge(self, levels=HIGH, places=(CRAG,), stand_in=False):
        w = fire.Watcher(self.fetch, lambda: self.now)
        return fire.judge(w.look(list(places)), levels, self.now, stand_in)


@pytest.fixture
def world():
    return World()


def test_a_mild_day_with_high_posted_has_nothing_against_it(world):
    v = world.judge()
    assert v["no"] == [] and v["levels"][0]["name"] == ANF


def test_alerts(world):
    world.alert("Flood Watch")
    world.alert("Red Flag Warning", messageType="Cancel")
    world.alert("Red Flag Warning", status="Test")
    world.alert("Red Flag Warning", start=NOW - 9000, end=NOW - 60)
    world.alert("Fire Weather Watch", start=NOW + 30 * 3600, end=NOW + 40 * 3600)
    v = world.judge()
    assert v["no"] == [] and "Fire Weather Watch" in v["notes"][0]
    world.alert("Fire Weather Watch", start=NOW + 20 * 3600, end=NOW + 40 * 3600)
    world.alert("Red Flag Warning", start=NOW + 20 * 3600, end=NOW + 40 * 3600)  # issued, not begun: still a no
    assert len(world.judge()["no"]) == 2


@pytest.mark.parametrize("level, no", [("low", 0), ("high", 0), ("very high", 1), ("extreme", 1), ("critical", 1)])
def test_the_forests_level(world, level, no):
    assert len(world.judge({ANF: (level, NOW)})["no"]) == no


def test_a_level_counts_for_a_day_when_dry_and_two_weeks_when_not(world):
    day = 86400
    assert world.judge({ANF: ("low", NOW - 13 * day)})["no"] == []
    assert "in the last two weeks" in world.judge({ANF: ("low", NOW - 15 * day)})["no"][0]
    assert world.judge({ANF: ("extreme", NOW - 13 * day)})["no"]
    assert "nobody has entered" in world.judge({"San Bernardino National Forest": ("low", NOW)})["no"][0]
    world.erc = 57.0  # the 76th percentile, all week
    assert world.judge({ANF: ("low", NOW - 0.9 * day)})["no"] == []
    assert "today's" in world.judge({ANF: ("low", NOW - 1.1 * day)})["no"][0]
    world.erc, world.down = 40.0, {"nfdrMinMax"}  # not known how dry it is
    assert "today's" in world.judge({ANF: ("low", NOW - 1.1 * day)})["no"][0]


def test_our_estimate_remembers_a_dry_spell_but_only_counts_when_asked(world):
    assert world.judge({}, stand_in=True)["no"] == [] and world.judge({})["no"]
    world.before = lambda n: 67.0 if 80 <= n < 90 else 40.0
    v = world.judge()
    assert v["no"] == [] and "Very High or worse" in v["notes"][-1]  # the forest's own level comes first
    assert "our own estimate" in world.judge({}, stand_in=True)["no"][0]
    world.before = lambda n: 67.0 if n == 80 else 40.0  # one day isn't a week
    assert world.judge({}, stand_in=True)["no"] == []
    assert "said extreme" in world.judge({ANF: ("extreme", NOW - 30 * 86400)}, stand_in=True)["no"][0]
    world.before = lambda n: None if n > 60 else 40.0  # too little known to go by
    assert "nobody has entered" in world.judge({}, stand_in=True)["no"][0]


def test_the_streets_round_home_arent_looked_at(world):
    home = (34.0, -118.0)
    ps = fire.outside([home, CRAG], home, 2.0)
    assert all(fire.km(p, home) > 2 for p in ps) and min(fire.km(p, home) for p in ps) < 2.4 and CRAG in ps
    assert fire.outside([home], home, 2.0) == [home] and fire.outside([home, CRAG], None, 2.0) == fire.along([home, CRAG])


def test_dry_wind_in_the_forecast(world):
    world.rh, world.wind, world.gust = 14, 30, 57  # gusts of 35 mph
    assert "red flag weather" in world.judge()["no"][0]
    world.rh, world.wind, world.gust, world.temp = 11, 34, 35, 38
    assert "spread fast" in world.judge()["no"][0]


def test_our_own_estimate_never_says_yes(world):
    world.temp, world.rh, world.erc = 2.0, 95, 0.0  # as wet as it gets
    world.alert("Red Flag Warning")
    assert "Red Flag Warning" in world.judge()["no"]
    world.alerts.clear()
    assert world.judge({ANF: ("very high", NOW)})["no"] and world.judge({})["no"]


@pytest.mark.parametrize("down", ["alerts", "points", "gridpoints", "MapServer"])
def test_what_cant_be_read_is_a_no(world, down):
    world.down = {down}
    assert world.judge()["no"]


def test_old_answers_stop_counting(world):
    w = fire.Watcher(world.fetch, lambda: world.now)
    facts = w.look([CRAG])
    world.down = {"alerts"}
    world.now += 1000
    assert fire.judge(w.look([CRAG]), HIGH, world.now)["no"] == []  # kept a while
    world.now += 1000
    assert "alerts couldn't be read" in fire.judge(w.look([CRAG]), HIGH, world.now)["no"][0]
    assert "alerts couldn't be read" in fire.judge(facts, HIGH, world.now)["no"][0]  # and if nobody looks again at all


def test_a_forecast_that_ends_too_soon_is_a_no(world):
    facts = fire.Watcher(world.fetch, lambda: NOW).look([CRAG])
    later = NOW + 44 * 3600
    for f in facts:
        f["alerts"]["at"] = f["forecast"]["at"] = later
    assert "forecast couldn't be read" in fire.judge(facts, {ANF: ("low", later)}, later)["no"][0]


def test_a_dry_station_says_no_the_further_off_the_less_readily(world):
    world.erc = 66.0  # the 93rd percentile
    assert "STATION".title() in world.judge()["no"][0]
    world.at = [(1, 34.343 + 40 / 111.2, -117.975, 5636)]  # 40 km off
    v = world.judge()
    assert v["no"] == [] and "too far off" in v["notes"][0]
    world.erc = 69.0
    assert world.judge()["no"]
    world.at = [(1, 34.343 + 60 / 111.2, -117.975, 5636)]
    v = world.judge()
    assert v["no"] == [] and "no fire weather station near enough" in v["notes"][0]


def test_height_counts_as_distance_and_new_stations_dont_count(world):
    s = {"latitude": CRAG[0], "longitude": CRAG[1], "elevation": 0}
    assert fire.apart(CRAG, 1000, s) == pytest.approx(20)
    world.erc, world.years = 90.0, "2024-05-01"
    assert world.judge()["no"] == []


def test_outside_a_forest_a_station_or_a_person_must_say_how_dry_it_is(world):
    world.forest = None
    assert world.judge({})["no"] == []
    world.down = {"stationMetaData"}
    assert "outside the national forests" in world.judge({})["no"][0]
    assert world.judge({fire.OTHER: ("moderate", NOW)})["no"] == []


def test_a_route_is_looked_at_all_along(world):
    ps = fire.along([(34.20, -118.13), CRAG])
    assert ps[0] == (34.2, -118.13) and ps[-1] == CRAG
    assert max(fire.km(a, b) for a, b in zip(ps, ps[1:])) <= fire.STEP_KM + 0.2
    assert fire.along([CRAG]) == [CRAG]


def test_fosberg_is_100_at_its_own_yardstick():
    # no moisture and 30 mph is where the index is set to 100; damp air gives almost nothing
    assert fire.fosberg(15, 0, 30 / 2.23694) == pytest.approx(100, abs=0.6)
    assert fire.fosberg(10, 100, 5) < 5
