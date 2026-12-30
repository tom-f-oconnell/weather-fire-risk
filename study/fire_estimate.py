"""How well our own estimate of a forest's fire danger level (fire_risk.py) agrees with what forests have posted.

    python3 -m study.fire_estimate

The posted levels are in fire_levels.csv, from news and forest pages. A level with no known end counts for its first day only; one with an
end is taken to have held all the while. The stations' days come from FEMS. Each year is ranked against the years before it only.
"Wrong yes": the forest posted Very High or worse and the estimate didn't. "Needless no": the other way round.
The rule was picked on the forests and years marked fitted: of those with no wrong yes there, the one with fewest needless noes.
"""

from __future__ import annotations

import csv
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import numpy as np

import fire_risk as fire

STATIONS = {  # for Angeles, the three the flight check uses for Horse Flats
    "Angeles": (45436, 45435, 45401), "Bitterroot": (242914, 242907, 242905, 242902), "Lolo": (241513, 241507, 242904),
    "Teton": (480708, 480707, 480709), "Willamette": (352554, 352552, 352553), "Siuslaw": (351811, 351604, 352547)}
DAY0, END, FIRST = date(2005, 1, 1), date(2026, 12, 28), 2015


def held_out(forest: str, d: date) -> bool:
    return forest in ("Willamette", "Siuslaw") or forest == "Angeles" and d.year >= 2024


def erc(sid: int) -> np.ndarray:
    out = np.full((END - DAY0).days + 1, np.nan)
    for r in fire.Watcher()._fems(f'nfdrMinMax(stationIds:"{sid}",fuelModels:"Y",startDate:"{DAY0}",endDate:"{END}",hasHistoricData:ALL,per_page:40000){{data{{summary_date energy_release_component_max}}}}'):
        v = r["energy_release_component_max"]
        out[(date.fromisoformat(r["summary_date"][:10]) - DAY0).days] = np.nan if v is None else v
    return out


def trailing(x: np.ndarray, n: int, least: int, how) -> np.ndarray:
    w = np.lib.stride_tricks.sliding_window_view(np.concatenate([np.full(n - 1, np.nan), x]), n)
    ok = (~np.isnan(w)).sum(1) >= least
    out = np.full(len(x), np.nan)
    out[ok] = how(w[ok], axis=1)
    return out


def week_rank(x: np.ndarray) -> np.ndarray:
    """Where the last seven days' mean stands among all single days of the years before, in percent."""
    mean, out = trailing(x, 7, 4, np.nanmean), np.full(len(x), np.nan)
    for y in range(FIRST, END.year + 1):
        a, b = (date(y, 1, 1) - DAY0).days, min(len(x), (date(y + 1, 1, 1) - DAY0).days)
        past = np.sort(x[:a][~np.isnan(x[:a])])
        if len(past) > 1500:
            out[a:b] = np.where(np.isnan(mean[a:b]), np.nan, 100 * np.searchsorted(past, mean[a:b]) / len(past))
    return out


def main():
    ids = [s for v in STATIONS.values() for s in v]
    with ThreadPoolExecutor(6) as pool:
        ranks = dict(zip(ids, map(week_rank, pool.map(erc, ids))))
    week = {f: np.fmax.reduce([ranks[s] for s in v]) for f, v in STATIONS.items()}

    spells, raises = [], []
    rows = list(csv.DictReader((Path(__file__).parent / "fire_levels.csv").open()))
    for i, r in enumerate(rows):
        a = date.fromisoformat(r["date"])
        n = (date.fromisoformat(r["until"]) - a).days if r["until"] else 1
        bad = fire.LEVELS.index(r["level"]) >= fire.TOO_HIGH
        k = (a - DAY0).days
        spells.append((r["forest"], a, r["level"], bad, held_out(r["forest"], a), slice(k, k + n)))
        last = rows[i - 1] if i and rows[i - 1]["forest"] == r["forest"] and rows[i - 1]["until"] == r["date"] else {}
        before = r["before"] or last.get("level")
        if bad and before and fire.LEVELS.index(before) < fire.TOO_HIGH:
            raises.append((r["forest"], a, week[r["forest"]][k - 1]))

    def score(days: int, bar: float) -> list[str]:
        peak = {f: trailing(w, days, days * 5 // 6, np.nanmax) for f, w in week.items()}
        out = []
        for part in (False, True):
            for bad in (True, False):
                v = np.concatenate([peak[f][s] for f, _, _, b, h, s in spells if (b, h) == (bad, part)])
                out.append(f"{100 * np.mean((v < bar) if bad else (v >= bar)):4.0f}% of {len(v)}")
        return out

    print(f"{'days  bar':10}  fitted: wrong yes, needless no   held out: wrong yes, needless no")
    for days in (30, 60, 90, 120, 150):
        for bar in (80, 85, 90, 95):
            print(f"{days:4} {bar:4}  ", "   ".join(score(days, bar)), " <- used" if (days, bar) == (fire.PEAK_DAYS, fire.PEAK_RANK) else "")

    peak = {f: trailing(w, fire.PEAK_DAYS, fire.PEAK_DAYS * 5 // 6, np.nanmax) for f, w in week.items()}
    high = [x for x in spells if x[3]]
    print(f"\n{len(high)} spells of Very High or worse; days the estimate missed:")
    for f, a, level, _, _, s in high:
        m = np.flatnonzero(peak[f][s] < fire.PEAK_RANK)
        if len(m):
            print(f"  {f} {level} from {a}: {len(m)} of {s.stop - s.start} days, {a + timedelta(days=int(m[0]))} to {a + timedelta(days=int(m[-1]))}")
    k = slice((date(2025, 3, 14) - DAY0).days, (date(2026, 11, 11) - DAY0).days)
    posted = np.concatenate([np.full(s.stop - s.start, b) for f, a, _, b, _, s in spells if f == "Angeles" and date(2025, 3, 14) <= a < date(2026, 11, 11)])
    print(f"Angeles, 2025-03-14 to 2026-11-10: Very High or worse on {100 * posted.mean():.0f}% of days, the estimate says so on {100 * np.mean(peak['Angeles'][k] >= fire.PEAK_RANK):.0f}%")
    print(f"\nThe last week's rank on the day before each raise to Very High (a typed-in level holds for two weeks below {fire.HOLD_RANK:.0f}):")
    for f, a, w in raises:
        print(f"  {f} {a}: {w:.0f}")


if __name__ == "__main__":
    main()
