"""Rank players for the draft room: a z-score over the league's scoring categories, with Yahoo's rank
filling in for players who did not play enough to be scored.

For each player with enough 2026 playing time, every category is turned into a z-score against the pool of
qualified players of his kind (hitters or pitchers), and the z-scores are added up. Rate categories are
weighted by playing time first (a .300 average over 600 at-bats counts for more than over 300), and
categories where low is good are flipped. `plus` puts the total on a 100 scale: 100 is the average
qualified player of that kind and every 15 points is one standard deviation.

A player below the playing-time line (injured, a rookie, never played) takes his rank from
data/yahoo_player_ranks.json instead. The two lists are merged by rank number, a scored player first on a tie.
A player with neither is left out; the draft room finds him by search.

Categories (the league's 20, minus quality starts, which the MLB season line does not carry):
  hitters:  R H HR RBI SB BB TB AVG OPS, and K (low is good)
  pitchers: APP K K/9, and ER HR TB ERA H/9 BB/9 (low is good)

    python3 scripts/build_player_rankings.py --data DIR [--write]

DIR holds mlb_hitting.jsonl.gz and mlb_pitching.jsonl.gz from the milb-data branch.
"""
import argparse
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_player_stats_2026 import SEASON, read, upid_index  # noqa: E402

MIN_PA = 300          # hitters below this take Yahoo's rank
MIN_IP = 40           # pitchers below this take Yahoo's rank
OUT = "data/player_rankings.json"


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def hitter(st):
    ab, pa = st.get("atBats") or 0, st.get("plateAppearances") or 0
    return {"pa": pa, "ab": ab, "R": st["runs"], "H": st["hits"], "HR": st["homeRuns"], "RBI": st["rbi"],
            "SB": st["stolenBases"], "BB": st["baseOnBalls"], "TB": st["totalBases"], "K": st["strikeOuts"],
            "avg": _f(st.get("avg")), "ops": _f(st.get("ops"))}


def pitcher(st):
    outs = st.get("outs") or 0
    tb = st["hits"] + st["doubles"] + 2 * st["triples"] + 3 * st["homeRuns"]
    return {"outs": outs, "ip": outs / 3, "APP": st.get("gamesPitched") or st["gamesPlayed"], "K": st["strikeOuts"],
            "ER": st["earnedRuns"], "HR": st["homeRuns"], "TB": tb, "H": st["hits"], "BBp": st["baseOnBalls"]}


def zscores(rows, cats):
    """Add z per category and their sum to each row. cats = {name: (value function, +1 or -1)}."""
    for name, (value, sign) in cats.items():
        xs = [value(r) for r in rows]
        mean, sd = statistics.mean(xs), statistics.pstdev(xs) or 1.0
        for r, x in zip(rows, xs):
            r["z"][name] = round(sign * (x - mean) / sd, 2)
    totals = [sum(r["z"].values()) for r in rows]
    mean, sd = statistics.mean(totals), statistics.pstdev(totals) or 1.0
    for r, t in zip(rows, totals):
        r["z_total"] = round(t, 2)
        r["plus"] = round(100 + 15 * (t - mean) / sd)


def build(data_dir, players, yahoo):
    index, _ = upid_index(players)
    hit, pit, seen = [], [], set()
    for r in read(f"{data_dir}/mlb_hitting.jsonl.gz"):
        p = index.get(r["player_id"])
        if p and r["season"] == SEASON and (r["stat"].get("plateAppearances") or 0) >= MIN_PA:
            hit.append({"upid": str(p["upid"]), "name": p["name"], "mlb_id": r["player_id"], "kind": "hitter",
                        "s": hitter(r["stat"]), "z": {}})
    for r in read(f"{data_dir}/mlb_pitching.jsonl.gz"):
        p = index.get(r["player_id"])
        if p and r["season"] == SEASON and (r["stat"].get("outs") or 0) >= MIN_IP * 3:
            pit.append({"upid": str(p["upid"]), "name": p["name"], "mlb_id": r["player_id"], "kind": "pitcher",
                        "s": pitcher(r["stat"]), "z": {}})

    # league rates over the qualified pool, for weighting the rate categories by playing time
    ab = sum(r["s"]["ab"] for r in hit)
    lg_avg = sum(r["s"]["H"] for r in hit) / ab
    lg_ops = sum(r["s"]["ops"] * r["s"]["pa"] for r in hit) / sum(r["s"]["pa"] for r in hit)
    ip = sum(r["s"]["ip"] for r in pit)
    lg = {k: sum(r["s"][k] for r in pit) / ip for k in ("ER", "K", "H", "BBp")}      # per inning

    zscores(hit, {
        "R": (lambda r: r["s"]["R"], 1), "H": (lambda r: r["s"]["H"], 1), "HR": (lambda r: r["s"]["HR"], 1),
        "RBI": (lambda r: r["s"]["RBI"], 1), "SB": (lambda r: r["s"]["SB"], 1), "BB": (lambda r: r["s"]["BB"], 1),
        "TB": (lambda r: r["s"]["TB"], 1), "K": (lambda r: r["s"]["K"], -1),
        "AVG": (lambda r: r["s"]["H"] - lg_avg * r["s"]["ab"], 1),
        "OPS": (lambda r: (r["s"]["ops"] - lg_ops) * r["s"]["pa"], 1),
    })
    zscores(pit, {
        "APP": (lambda r: r["s"]["APP"], 1), "K": (lambda r: r["s"]["K"], 1),
        "ER": (lambda r: r["s"]["ER"], -1), "HR": (lambda r: r["s"]["HR"], -1), "TB": (lambda r: r["s"]["TB"], -1),
        "ERA": (lambda r: r["s"]["ER"] - lg["ER"] * r["s"]["ip"], -1),
        "K/9": (lambda r: r["s"]["K"] - lg["K"] * r["s"]["ip"], 1),
        "H/9": (lambda r: r["s"]["H"] - lg["H"] * r["s"]["ip"], -1),
        "BB/9": (lambda r: r["s"]["BBp"] - lg["BBp"] * r["s"]["ip"], -1),
    })

    # one row per player: a two-way player keeps his better side
    scored = {}
    for r in sorted(hit + pit, key=lambda r: -r["plus"]):
        scored.setdefault(r["upid"], r)
    ranked = sorted(scored.values(), key=lambda r: (-r["plus"], -r["z_total"], r["name"]))
    rows = []
    for n, r in enumerate(ranked, start=1):
        played = f"{r['s']['pa']} PA" if r["kind"] == "hitter" else f"{r['s']['ip']:.0f} IP"
        rows.append({"sort": (n, 0), "upid": r["upid"], "name": r["name"], "mlb_id": r["mlb_id"], "kind": r["kind"],
                     "source": "z", "plus": r["plus"], "z_total": r["z_total"], "z": r["z"], "played": played,
                     "yahoo_rank": None})
        seen.add(r["upid"])
    yahoo_by_upid = {y["upid"]: y["rank"] for y in yahoo if y.get("upid")}
    for row in rows:
        row["yahoo_rank"] = yahoo_by_upid.get(row["upid"])
    for y in yahoo:
        if y.get("upid") and y["upid"] not in seen:
            seen.add(y["upid"])
            rows.append({"sort": (y["rank"], 1), "upid": y["upid"], "name": y["name"], "mlb_id": y.get("mlb_id"),
                         "kind": "pitcher" if y.get("position") in ("SP", "RP", "P", "SP,RP") else "hitter",
                         "source": "yahoo", "plus": None, "z_total": None, "z": None, "played": None,
                         "yahoo_rank": y["rank"]})
    rows.sort(key=lambda r: r.pop("sort"))
    for n, r in enumerate(rows, start=1):
        r["rank"] = n
    return rows, len(hit), len(pit)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    with open("data/combined_players.json", encoding="utf-8") as f:
        players = json.load(f)
    with open("data/yahoo_player_ranks.json", encoding="utf-8") as f:
        yahoo = json.load(f)["players"]
    rows, n_hit, n_pit = build(args.data, players, yahoo)
    by = {s: sum(1 for r in rows if r["source"] == s) for s in ("z", "yahoo")}
    print(f"{len(rows)} ranked: {by['z']} by z-score ({n_hit} hitters with {MIN_PA}+ PA, {n_pit} pitchers with {MIN_IP}+ IP), "
          f"{by['yahoo']} by Yahoo rank")
    for r in rows[:25]:
        print(f"{r['rank']:4} {r['name']:24} {r['kind']:7} {r['source']:5} plus {r['plus']}  yahoo {r['yahoo_rank']}  {r['played'] or ''}")
    if args.write:
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump({"season": SEASON, "min_pa": MIN_PA, "min_ip": MIN_IP, "count": len(rows), "players": rows},
                      f, indent=2, ensure_ascii=False)
        print("written", OUT)


if __name__ == "__main__":
    main()
