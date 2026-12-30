"""Whether fire danger says no to flying, anywhere in the United States. Standard library only. The rules are in README.md.

    python3 -m fire_risk 34.206,-118.130 34.342,-118.009 --level "Angeles National Forest=High"

Gathers, for each place (and every few km between them):
- alerts and the hourly forecast from the National Weather Service (api.weather.gov);
- which national forest it's in, from the Forest Service's map. The forest's own posted level has to be typed in by a person,
  as the forests' web pages refuse programs;
- fire danger worked out by the nearest fire weather stations (FEMS), each against its own past, today and over the last four
  months. From the four months comes our own estimate of what the forest has posted: study/fire_estimate.py tests it.

Only no can come of the forecast and the stations: neither ever outweighs an alert or a posted level. What isn't known is a no as well.
The estimate is only reported, unless --estimate lets it stand in for a level nobody has typed in.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

LEVELS = ("low", "moderate", "high", "very high", "extreme", "critical")
TOO_HIGH = LEVELS.index("very high")
LEVEL_S = 24 * 3600  # a typed-in level counts for a day,
HOLD_S = 14 * 86400  # or for this long while the stations stay below HOLD_RANK: forests raise theirs when it's drier than that
HOLD_RANK = 75.0  # percentile of the last week's mean energy release component. At all 8 raises to Very High on record it was above
PEAK_DAYS, PEAK_RANK = 120, 90.0  # our estimate says Very High or worse when any week in this many days got this high
AHEAD_S = 6 * 3600  # of the forecast
WATCH_S = 24 * 3600  # a Fire Weather Watch that starts within this is a no
ALERTS_S, FORECAST_S, STATIONS_S = 1800, 6 * 3600, 24 * 3600  # older than this isn't known any more
OTHER = "Land outside the national forests"
STOPS = {"Red Flag Warning", "Extreme Fire Danger", "Fire Warning"}
FOSBERG_NO = 50  # where the Storm Prediction Center's maps begin
STEP_KM = 8.0  # between the places looked at along a route
HOME_KM = 2.0  # round home it's streets, with a fire station near: not looked at, if home is given
# Stations: how far one is counts its height too, since 500 m up or down is other weather. These are judgement, not anyone's standard.
NEAR_KM, FAR_KM, M_PER_KM = 15.0, 50.0, 50.0
RANK_NEAR, RANK_FAR = 90.0, 97.0  # percentiles that fire managers commonly divide the top classes at
RANKS = (50, 60, 70, 80, 90, 97)
OLD_ENOUGH_YEARS = 5  # of record, before a station's own past means anything


# --- sums ---


def km(a: tuple[float, float], b: tuple[float, float]) -> float:
    p, q = math.radians(a[0]), math.radians(b[0])
    h = math.sin((q - p) / 2) ** 2 + math.cos(p) * math.cos(q) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2
    return 12742 * math.asin(min(1.0, math.sqrt(h)))


def along(places: list[tuple[float, float]], step_km: float = STEP_KM) -> list[tuple[float, float]]:
    """The places, and points between them no further apart than step_km."""
    out = list(places[:1])
    for a, b in zip(places, places[1:]):
        n = max(1, math.ceil(km(a, b) / step_km))
        out += [(a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(1, n + 1)]
    return list(dict.fromkeys((round(x, 3), round(y, 3)) for x, y in out))


def fosberg(temp_c: float, rh: float, wind_ms: float) -> float:
    """The Fosberg fire weather index: how readily fine dead grass and twigs would carry fire in this air. 0 to 100, or a little over."""
    t, u = temp_c * 1.8 + 32, wind_ms * 2.23694
    if rh < 10:
        m = 0.03229 + 0.281073 * rh - 0.000578 * rh * t
    elif rh <= 50:
        m = 2.22749 + 0.160107 * rh - 0.014784 * t
    else:
        m = 21.0606 + 0.005565 * rh * rh - 0.00035 * rh * t - 0.483199 * rh
    r = min(max(m, 0.0), 30.0) / 30
    return (1 - 2 * r + 1.5 * r * r - 0.5 * r**3) * math.sqrt(1 + u * u) / 0.3002


def red_flag_weather(rh: float, wind_ms: float, gust_ms: float) -> bool:
    """The weather in the Los Angeles office's red flag rule (weather.gov/media/lox/LOX-Red-Flag-Criteria.pdf). The rule wants six hours
    of it and dry plants; here any hour is enough."""
    w, g = wind_ms * 2.23694, gust_ms * 2.23694
    return rh <= 15 and (w >= 25 or g >= 35) or rh <= 10 and (w >= 15 or g >= 25)


def rank(value: float, levels: dict[int, float]) -> float:
    """Where a value stands among a station's past days: a percentile, between the levels known. 50 means 50 or lower."""
    ps = sorted(levels)
    if value <= levels[ps[0]]:
        return float(ps[0])
    for p, q in zip(ps, ps[1:]):
        if value < levels[q]:
            return p + (q - p) * (value - levels[p]) / (levels[q] - levels[p])
    return float(ps[-1])


def apart(place: tuple[float, float], height_m: float | None, s: dict) -> float:
    """How far a station is, in km, with its difference in height counted."""
    d = km(place, (s["latitude"], s["longitude"]))
    return d + (abs(s["elevation"] * 0.3048 - height_m) / M_PER_KM if height_m is not None and s.get("elevation") is not None else 0.0)


def weeks(days: dict[str, float], today: str) -> list[float | None]:
    """The mean of each seven days, for the last PEAK_DAYS days up to today, oldest first. None where fewer than four are known."""
    t = datetime.fromisoformat(today)
    v = [days.get(f"{(t - timedelta(days=i)).date()}") for i in range(PEAK_DAYS + 6, -1, -1)]
    return [sum(k) / len(k) if len(k := [x for x in v[i : i + 7] if x is not None]) >= 4 else None for i in range(PEAK_DAYS)]


def outside(places: list[tuple[float, float]], home: tuple[float, float] | None, home_km: float) -> list[tuple[float, float]]:
    """Where to look along a route: nothing within home_km of home, but the spots where the route leaves and enters that circle are.
    All of it if there's nothing else, since a check of nowhere would say nothing."""
    pts = along(places)
    if home is None:
        return pts
    out, was = [p for p in pts if km(p, home) > home_km], None
    for p in along(places, 0.25):
        far = km(p, home) > home_km
        if was and far != was[1]:
            out.append(p if far else was[0])
        was = p, far
    return list(dict.fromkeys(out)) or pts


def bar(apart_km: float) -> float:
    """The percentile at which a station says no: the further off, the more extreme it has to be."""
    return RANK_NEAR + (RANK_FAR - RANK_NEAR) * min(1.0, max(0.0, (apart_km - NEAR_KM) / (FAR_KM - NEAR_KM)))


def when(s: str) -> float:
    return datetime.fromisoformat(s).timestamp()


_SPAN = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?$")


def series(field: dict, start: float, end: float) -> list[tuple[float, float, float]]:
    """(from, to, value) of a forecast field that touch the time asked for. Speeds come in km/h, and leave in m/s."""
    k = 1 / 3.6 if (field.get("uom") or "").endswith("km_h-1") else 1.0
    out = []
    for v in field.get("values", []):
        t, span = v["validTime"].split("/")
        d, h, m = (int(x or 0) for x in _SPAN.match(span).groups())
        a = when(t)
        b = a + 86400 * d + 3600 * h + 60 * m
        if v["value"] is not None and a < end and b > start:
            out.append((a, b, v["value"] * k))
    return out


def hours(grid: dict, start: float, end: float) -> list[dict] | None:
    """Hour by hour. None when any hour of it is missing."""
    f = {n: series(grid.get(k) or {}, start, end) for n, k in (("tempC", "temperature"), ("rh", "relativeHumidity"), ("windMs", "windSpeed"), ("gustMs", "windGust"))}
    out, t = [], start
    while t < end:
        h = {n: next((v for a, b, v in s if a <= t < b), None) for n, s in f.items()}
        h["gustMs"] = h["windMs"] if h["gustMs"] is None else h["gustMs"]
        if None in h.values():
            return None
        out.append({"at": t, **h})
        t += 3600
    return out


# --- asking ---


class Kept:
    """Answers kept for a while, and used a while longer if asking again fails."""

    def __init__(self, clock=time.time):
        self.clock, self.had = clock, {}

    def get(self, key, fresh_s: float, keep_s: float, ask) -> tuple[float, object]:
        now, old = self.clock(), self.had.get(key)
        if old and now - old[0] < fresh_s:
            return old
        try:
            self.had[key] = (now, ask())
        except (OSError, ValueError, KeyError, TypeError, AttributeError):  # no answer, or not the answer it used to be
            if not old or now - old[0] > keep_s:
                raise
            return old
        return self.had[key]


def fetch(url: str, body: dict | None = None, timeout: float = 60):
    q = urllib.request.Request(url, json.dumps(body).encode() if body else None, {"User-Agent": "(weather-fire-risk)", "Accept": "application/geo+json, application/json", **({"Content-Type": "application/json"} if body else {})})
    with urllib.request.urlopen(q, timeout=timeout) as r:
        return json.load(r)


NWS = "https://api.weather.gov"
FOREST_MAP = "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_ForestSystemBoundaries_01/MapServer/0/query"
FEMS = "https://fems.fs2c.usda.gov/api/climatology/graphql"
DAY = 86400


class Watcher:
    """Gathers the facts. Slow the first time (a minute or so); afterwards most of it is kept."""

    def __init__(self, fetch=fetch, clock=time.time):
        self.fetch, self.clock, self.kept = fetch, clock, Kept(clock)

    def _fems(self, query: str) -> list[dict]:
        a = self.fetch(FEMS, {"query": "{" + query + "}"})
        (got,) = a["data"].values()
        return got["data"]

    def forest(self, p) -> str | None:
        q = urllib.parse.urlencode({"geometry": f"{p[1]},{p[0]}", "geometryType": "esriGeometryPoint", "inSR": 4326, "spatialRel": "esriSpatialRelIntersects", "outFields": "forestname", "returnGeometry": "false", "f": "json"})
        f = self.fetch(f"{FOREST_MAP}?{q}")["features"]  # an error comes as 200 with no "features"
        return f[0]["attributes"]["forestname"] if f else None

    def stations(self) -> list[dict]:
        return [s for s in self._fems("stationMetaData(returnAll:true,hasHistoricData:ALL,per_page:20000){data{station_id station_name latitude longitude elevation station_status first_observation}}")
                if s["station_status"] in ("A", "ACTIVE") and s["latitude"] and s["longitude"]]

    def past(self, sid: int) -> dict:
        year = datetime.fromtimestamp(self.clock(), timezone.utc).year
        d = self._fems(f'percentileLevels(stationIds:"{sid}",fuelModel:Y,climatology:{{startYear:"2005",endYear:"{year - 1}",startMonthDay:"01-01",endMonthDay:"12-31",startHour:"0",endHour:"24",dateTimeFormat:LocalStationTime}},percentileLevels:"{",".join(map(str, RANKS))}",page:0,per_page:10){{data{{station_id energy_release_component_max burning_index_max}}}}')
        return {k: {int(p[:-2]): float(v) for p, v in d[0][f"{k}_max"].items()} for k in ("energy_release_component", "burning_index")} if d else {}

    def today(self, sids: list[int]) -> dict:
        """The worst of today and tomorrow at each station, and each day's energy release component for our estimate. Days are the station's own, so look from yesterday's date by UTC and drop what's over."""
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        first, last = (now - timedelta(hours=10)).date(), (now + timedelta(hours=14)).date()  # by local time in the US
        out: dict[int, dict] = {}
        begin = first - timedelta(days=PEAK_DAYS + 6)
        for r in self._fems(f'nfdrMinMax(stationIds:"{",".join(map(str, sids))}",fuelModels:"Y",startDate:"{begin}",endDate:"{last}",hasHistoricData:ALL,per_page:5000){{data{{station_id summary_date energy_release_component_max burning_index_max}}}}'):
            d, day = out.setdefault(int(r["station_id"]), {"days": {}}), r["summary_date"][:10]
            if r["energy_release_component_max"] is not None:
                d["days"][day] = r["energy_release_component_max"]
            for k in ("energy_release_component", "burning_index"):
                v = r[f"{k}_max"]
                if v is not None and day >= f"{first}":
                    d[k] = max(v, d.get(k, 0.0))
        return out

    def near(self, p, height_m) -> list[dict]:
        """Up to three stations near enough to say anything, nearest first, each with where today stands in its past."""
        now, get = self.clock(), self.kept.get
        old = f"{datetime.fromtimestamp(now, timezone.utc).year - OLD_ENOUGH_YEARS}"
        c = sorted(((apart(p, height_m, s), s) for s in get("stations", DAY, 30 * DAY, self.stations)[1] if (s.get("first_observation") or "0") < old), key=lambda x: x[0])
        c = [x for x in c if x[0] < FAR_KM][:8]
        if not c:
            return []
        ids = tuple(sorted(s["station_id"] for _, s in c))
        at, today = get(("today", ids), 3600, STATIONS_S, lambda: self.today(ids))
        out = []
        for d, s in c:
            t = today.get(s["station_id"])
            if not t or len(out) == 3:
                continue
            try:
                past = get(("past", s["station_id"]), 7 * DAY, 60 * DAY, lambda: self.past(s["station_id"]))[1]
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
            ranks = [rank(t[k], past[k]) for k in ("energy_release_component", "burning_index") if k in t and past.get(k)]
            if ranks:
                w = weeks(t["days"], f"{(datetime.fromtimestamp(now, timezone.utc) - timedelta(hours=10)).date()}")
                known = [rank(x, past["energy_release_component"]) for x in w if x is not None] if past.get("energy_release_component") else []
                full = w[-1] is not None and len(known) >= PEAK_DAYS * 5 / 6
                out.append({"name": s["station_name"].title(), "km": round(km(p, (s["latitude"], s["longitude"])), 1), "heightM": round((s["elevation"] or 0) * 0.3048), "apart": round(d, 1), "rank": round(max(ranks)), "bar": round(bar(d), 1), "at": at, "week": round(known[-1], 1) if full else None, "peak": round(max(known), 1) if full else None})
        return out

    def place(self, p: tuple[float, float]) -> dict:
        """What's known of one place. Each part is there only if it was heard, with the time it was."""
        get, f, tries = self.kept.get, {"place": p, "failed": []}, (OSError, ValueError, KeyError, TypeError, AttributeError)
        at = f"{p[0]:.3f},{p[1]:.3f}"
        height = None

        def part(name, what):
            try:
                f[name] = what()
            except tries as e:
                f["failed"].append(f"{name}: {type(e).__name__} {e}")

        def alerts():
            t, a = get(("alerts", p), 240, ALERTS_S, lambda: [{k: x["properties"].get(k) for k in ("event", "status", "messageType", "onset", "effective", "ends", "expires", "areaDesc")} for x in self.fetch(f"{NWS}/alerts/active?point={at}")["features"]])
            return {"at": t, "list": a}

        def forecast():
            url = get(("grid", p), 7 * DAY, 60 * DAY, lambda: self.fetch(f"{NWS}/points/{at}")["properties"]["forecastGridData"])[1]
            t, g = get(url, 1800, FORECAST_S, lambda: self.fetch(url)["properties"])
            return {"at": t, "grid": g}

        part("alerts", alerts)
        part("forecast", forecast)
        if "forecast" in f:
            height = (f["forecast"]["grid"].get("elevation") or {}).get("value")
        part("forest", lambda: {"name": get(("forest", p), 30 * DAY, 365 * DAY, lambda: self.forest(p))[1]})
        part("stations", lambda: {"list": self.near(p, height)})
        return f

    def look(self, places: list[tuple[float, float]], home: tuple[float, float] | None = None, home_km: float = HOME_KM) -> list[dict]:
        return [self.place(p) for p in outside(places, home, home_km)]


# --- judging ---


def judge(facts: list[dict] | None, levels: dict[str, tuple[str, float]], now: float, stand_in: bool = False) -> dict:
    """What says no, in sentences; what's worth knowing; and the levels a person has to type in. `levels`: name -> (level, when typed).
    `stand_in`: where no level counts any more, our own estimate does instead."""
    if not facts:
        return {"no": ["the fire check hasn't finished yet"], "notes": [], "levels": []}
    no: dict[str, None] = {}  # in order, once each
    notes: dict[str, None] = {}
    asked: dict[str, list[dict] | None] = {}  # whose level is wanted -> the stations near its places; None if any place has none

    def clock(t: float) -> str:
        return datetime.fromtimestamp(t).strftime("%a %H:%M")

    for f in facts:
        a = f.get("alerts")
        if not a or now - a["at"] > ALERTS_S:
            no["the weather service's alerts couldn't be read"] = None
        for x in (a or {}).get("list", []):
            if x["status"] != "Actual" or x["messageType"] == "Cancel" or (x["ends"] or x["expires"]) and when(x["ends"] or x["expires"]) < now:
                continue
            start = when(x["onset"] or x["effective"])
            if x["event"] in STOPS:
                no[f"{x['event']}" + (f" from {clock(start)}" if start > now else "")] = None
            elif x["event"] == "Fire Weather Watch":
                (no if start < now + WATCH_S else notes)[f"Fire Weather Watch from {clock(start)}"] = None

        w = f.get("forecast")
        hs = hours(w["grid"], now, now + AHEAD_S) if w and now - w["at"] <= FORECAST_S else None
        if not hs:
            no["the hourly forecast couldn't be read"] = None
        for h in hs or []:
            said = f"{h['rh']:.0f}% humidity with wind of {h['windMs']:.0f} m/s ({h['windMs'] * 2.23694:.0f} mph), gusts {h['gustMs']:.0f} ({h['gustMs'] * 2.23694:.0f} mph), at {clock(h['at'])}"
            if red_flag_weather(h["rh"], h["windMs"], h["gustMs"]):
                no[f"red flag weather is forecast: {said}"] = None
                break
            if fosberg(h["tempC"], h["rh"], h["windMs"]) >= FOSBERG_NO:
                no[f"fire would spread fast in the weather forecast: {said}"] = None
                break

        near = [s for s in (f.get("stations") or {}).get("list", []) if now - s["at"] <= STATIONS_S]
        for s in near:
            said = f"{s['name']} station ({s['km']:.0f} km off, at {s['heightM']} m) is drier or windier than on {s['rank']}% of its past days"
            if s["rank"] >= s["bar"]:
                no[said] = None
            elif s["rank"] >= RANK_NEAR:
                notes[f"{said}, but it's too far off to count that against flying"] = None
        if not near:
            notes["no fire weather station near enough" if "stations" in f else "the fire weather stations couldn't be read"] = None

        land = f.get("forest")
        if land is None:
            no["it couldn't be looked up whose land this is"] = None
        elif land["name"]:
            had = asked.get(land["name"], [])
            known = [s for s in near if s["peak"] is not None]
            asked[land["name"]] = had + known if had is not None and known else None
        elif not near:  # nothing else says how dry it is
            asked[OTHER] = None

    rows = []
    for name, near in asked.items():
        level, at = levels.get(name, (None, 0.0))
        week, peak = (max(s[k] for s in near) for k in ("week", "peak")) if near else (None, None)
        good = HOLD_S if week is not None and week < HOLD_RANK else LEVEL_S
        old = level is None or not 0 <= now - at <= good
        rows.append({"name": name, "level": level, "agoS": round(now - at) if level else None, "old": old, "goodForS": round(max(0, at + good - now)) if level else None, "week": week, "peak": peak})
        if peak is not None:
            notes[f"our own estimate for {name} is {'Very High or worse' if peak >= PEAK_RANK else 'below Very High'}: its driest week in {PEAK_DAYS} days was drier than {peak:.0f}% of past days, and the last week than {week:.0f}%"] = None
        if not old:
            if LEVELS.index(level) >= TOO_HIGH:
                no[f"{name} says {level}"] = None
        elif stand_in and peak is not None:
            if level and LEVELS.index(level) >= TOO_HIGH:  # it takes a person to say that's over
                no[f"{name} said {level} when somebody last looked"] = None
            elif peak >= PEAK_RANK:
                no[f"by our own estimate {name} would say very high or worse"] = None
        else:
            no[f"nobody has entered {'a' if good == HOLD_S else "today's"} fire danger level for {name[0].lower() + name[1:] if name == OTHER else name}" + (" in the last two weeks" if good == HOLD_S else "")] = None
    return {"no": list(no), "notes": list(notes), "levels": rows}


def place(s: str) -> tuple[float, float]:
    a, b = map(float, s.split(","))
    if not (-90 <= a <= 90 and -180 <= b <= 180):
        raise ValueError(s)
    return a, b


def add_home(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--home", type=place, default=os.environ.get("FIRE_RISK_HOME") or os.environ.get("CARRIER_HOME") or None, metavar="lat,lng", help="nothing near here is looked at, for a launch place in a town that you don't want counted (the environment's FIRE_RISK_HOME, by default: keep it out of the repository)")
    ap.add_argument("--home-km", type=float, default=HOME_KM, help=f"how near ({HOME_KM:g})")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("places", nargs="+", type=place, metavar="lat,lng", help="one place, or a route")
    ap.add_argument("--level", action="append", default=[], metavar="NAME=LEVEL", help=f"what the forest has posted today: {', '.join(LEVELS)}")
    ap.add_argument("--facts", action="store_true", help="also what was found at each place")
    ap.add_argument("--estimate", action="store_true", help="let our own estimate stand in for a level nobody has typed in")
    add_home(ap)
    a = ap.parse_args()
    now, levels = time.time(), {}
    for x in a.level:
        name, _, level = x.rpartition("=")
        if level.lower() not in LEVELS:
            ap.error(f"{level!r} isn't one of {', '.join(LEVELS)}")
        levels[name] = (level.lower(), now)
    facts = Watcher().look(a.places, a.home, a.home_km)
    v = judge(facts, levels, now, a.estimate)
    if a.facts:
        for f in facts:
            hs = hours(f["forecast"]["grid"], now, now + AHEAD_S) if "forecast" in f else None
            print(f["place"], (f.get("forest") or {}).get("name") or "no forest", "| Fosberg up to", round(max(fosberg(h["tempC"], h["rh"], h["windMs"]) for h in hs)) if hs else "?", "|", [x["event"] for x in (f.get("alerts") or {}).get("list", [])], *f["failed"])
            for s in (f.get("stations") or {}).get("list", []):
                print(f"    {s['name']}: {s['km']} km, {s['heightM']} m, percentile {s['rank']}, says no from {s['bar']}")
    print("NO" if v["no"] else "Nothing says no")
    for x in v["no"]:
        print("  -", x)
    for x in v["notes"]:
        print("  note:", x)
    raise SystemExit(bool(v["no"]))


if __name__ == "__main__":
    main()
