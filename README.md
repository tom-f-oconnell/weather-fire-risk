# weather-fire-risk

Whether fire danger says no to doing something outdoors today, for any place or route in the United States: flying a drone, running
a machine, lighting anything. One file, Python's standard library only, no keys or accounts.

    python3 fire_risk.py 44.03,-121.40 --facts                                  # one place
    python3 fire_risk.py 34.206,-118.130 34.342,-118.009 --level "Angeles National Forest=High"   # a route, with the forest's posted level

It prints `Nothing says no`, or `NO` with each reason, and exits with 1 on a no. **It only ever says no.** It can't tell you that a
place is safe, and what it can't find out counts as a no.

| It says no when | From |
|---|---|
| There's a Red Flag Warning, even one that hasn't begun, or a Fire Weather Watch that starts within 24 hours | the [weather service's API](https://www.weather.gov/documentation/services-web-api), by coordinates |
| The national forest there has posted Very High or worse, **or nobody has typed in its level lately**: in the last 14 days, or the last 24 hours when the stations' last week was drier than 75% of their past days | a person (`--level`). The forests' web pages refuse programs, so it can't be read by itself. The coordinates are looked up on the Forest Service's map, so it asks for the right forest |
| Any of the next 6 hours has red flag weather: humidity of 15% or less with wind of 11 m/s (25 mph) or gusts of 16 m/s (35 mph), or 10% or less with 7 m/s (15 mph) or gusts of 11 m/s (25 mph) | the hourly forecast, against [the Los Angeles office's rule](https://www.weather.gov/media/lox/LOX-Red-Flag-Criteria.pdf). The office wants 6 hours of it and dry plants; here one hour is enough. **Other offices' rules differ**, and this uses the one rule everywhere |
| The Fosberg index reaches 50 in any of those hours | the same forecast. 50 is where [the Storm Prediction Center](https://www.spc.noaa.gov/exper/firecomp/INFO/fosbinfo.html) begins to call it significant |
| A nearby fire weather station's worst for today and tomorrow is among the top 10% of its own past days | [FEMS](https://www.wildfire.gov/application/fems), the federal fire danger system: energy release component and burning index, fuel model Y |
| The alerts, the forecast or the map can't be read | |

The last four can only say no. Nothing they find outweighs a warning or the forest's level.

**Which stations count.** Up to three of the nearest that have five years of record. Distance is in km, with 1 km added for every 50 m of
difference in height, because the weather at another height is other weather. Within 15 km a station says no from its 90th percentile.
That rises to the 97th at 50 km, and past 50 km it isn't used. These distances are judgement, not anyone's standard. Each station is
ranked against its own past, so a wet forest and a desert are each judged by what is unusual there.

**A route** is looked at every few km. `--home lat,lng` leaves out everything within 2 km of a launch place in a town (`--home-km`).

**Outside the national forests** nobody's posted level is asked for if a station is near enough. If none is, somebody has to type one in,
from whoever runs the land. State parks, counties and the Bureau of Land Management post their own levels and closures, and this doesn't
know about them.

**What it doesn't know:** forest closures, fires already burning, flight restrictions over them, snow on the ground, and the local
office's own judgement of how dry plants are, except through its warnings.

## Tried across the country

One run each on December 29, 2026 (a winter day, so no place was expected to be dangerous). Every run finished in 3 to 37 seconds and
found its forest and stations.

| Place | Answer | Our estimate of the forest's level |
|---|---|---|
| Boulder, Colorado | nothing says no | |
| Missoula, Montana | nothing says no | |
| Austin, Texas | nothing says no | |
| Fairbanks, Alaska | nothing says no | |
| Oahu, Hawaii | nothing says no | |
| Bend, Oregon (Deschutes NF) | no: nobody has typed in the forest's level | **Very High or worse** |
| White Mountains, New Hampshire | no: nobody has typed in the forest's level | **Very High or worse** |
| Flagstaff, Arizona (Coconino NF) | no: nobody has typed in the forest's level | below Very High |
| Asheville, North Carolina | no: nobody has typed in the forest's level | below Very High |
| Ocala, Florida | no: nobody has typed in the forest's level | below Very High |
| Duluth, Minnesota (Superior NF) | no: nobody has typed in the forest's level | below Very High |
| Chicago, Illinois | no: no forest and no station near enough, so a level has to be typed in | |

So the sources reach everywhere tried, Alaska and Hawaii included. Two things this showed:

- **The estimate is wrong in winter in places with a short fire season.** It called Bend and the White Mountains Very High in late
  December because one week last autumn was among each station's driest. The 120 days of memory were fitted to Southern California,
  where forests keep a level up for months. It is only shown, not used, unless you pass `--estimate`. Don't, outside the places it was tested on.
- **Inside a national forest it always wants a posted level.** That is deliberate, but it means a person in the loop everywhere.

Not yet tried: a summer day, when the warnings and stations would have something to say outside California.

## Our own estimate of the forest's level

It says Very High or worse when, at the driest station near, any week of the last 120 days had a mean energy release component above
90% of that station's past days. `python3 -m study.fire_estimate` (needs numpy) tests it against
[57 dated levels](study/fire_levels.csv) that six forests posted from 2017 to 2026, found in news and forest pages:

| | Forest at Very High or worse, estimate not | Forest lower, estimate at Very High or worse |
|---|---|---|
| Forests and years it was picked on (Montana, Wyoming, Angeles to 2023) | 0% of 312 days | 59% of 133 days |
| Held out (Oregon, Angeles from 2024) | **24% of 404 days** | 36% of 286 days |

All the missed days are one spell: Angeles, March 14 to June 17, 2025, which was posted Very High while the stations were ordinary or
damp. Few of these days are independent: the 690 held-out days come from 17 postings, nearly all of them Angeles. So it isn't as careful
as the forest every time, and doesn't replace its level.

## Use from Python

    import fire_risk, time
    facts = fire_risk.Watcher().look([(44.03, -121.40)])
    verdict = fire_risk.judge(facts, levels={"Deschutes National Forest": ("high", time.time())}, now=time.time())
    verdict["no"], verdict["notes"]

## Tests

    python3 -m pytest -q        # made-up answers in the shapes the real services gave; no network
