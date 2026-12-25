"""Rank players for the draft room: a z-score over the league's scoring categories, with Yahoo's rank
filling in for players who did not play enough to be scored.

Every category is turned into a z-score against the hitters (or pitchers) who really played, and the z-scores
are added up. Rate categories are weighted by playing time first, and categories where low is good are
flipped. `plus` puts the total on a 100 scale: 100 is the average regular of that kind and every 15 points is
one standard deviation.

A player who missed time is scored on his pace, not his totals, so an injured star is not buried: his own
rates, with a little league-average playing time mixed in so a hot month does not read as a great season,
scaled up to a full season (650 PA; 170 IP for a starter, 65 for a reliever). `paced` marks those rows.

Each player is then placed at the better of that rank and his rank in data/yahoo_player_ranks.json. A star
coming off a bad or lost year is held up by Yahoo's rank; a breakout Yahoo has not caught up with is held up
by his numbers. `source` says which one placed him. A player with too little to pace (under 150 PA or 20 IP)
has only his Yahoo rank. A player with neither is left out; the draft room finds him by search.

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

MIN_PA = 150          # hitters below this take Yahoo's rank
MIN_IP = 20           # pitchers below this take Yahoo's rank
FULL_PA = 650         # a full season, for pacing a hitter who missed time
FULL_IP_SP = 170      # ... a starter
FULL_IP_RP = 65       # ... a reliever
PAD_PA = 100          # league-average playing time mixed in before pacing, so a hot month is not a great season
PAD_IP_SP = 20
PAD_IP_RP = 10
REF_PA = 300          # the pool the averages and spreads come from: players who actually played this much
REF_IP = 40
OUT = "data/player_rankings.json"

HIT_COUNT = ("R", "H", "HR", "RBI", "SB", "BB", "TB", "K", "ab")
PIT_COUNT = ("K", "ER", "HR", "TB", "H", "BBp")


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def hitter(st):
    ab, pa = st.get("atBats") or 0, st.get("plateAppearances") or 0
    return {"pa": pa, "ab": ab, "R": st["runs"], "H": st["hits"], "HR": st["homeRuns"], "RBI": st["rbi"],
            "SB": st["stolenBases"], "BB": st["baseOnBalls"], "TB": st["totalBases"], "K": st["strikeOuts"],
            "ops": _f(st.get("ops"))}


def pitcher(st):
    outs = st.get("outs") or 0
    app = st.get("gamesPitched") or st["gamesPlayed"]
    tb = st["hits"] + st["doubles"] + 2 * st["triples"] + 3 * st["homeRuns"]
    return {"ip": outs / 3, "APP": app, "starter": (st.get("gamesStarted") or 0) * 2 >= app, "K": st["strikeOuts"],
            "ER": st["earnedRuns"], "HR": st["homeRuns"], "TB": tb, "H": st["hits"], "BBp": st["baseOnBalls"]}


def pace_hitter(s, lg):
    """The line at a full season: his own rates, with PAD_PA of a league-average hitter mixed in, scaled up to
    FULL_PA. A hitter who already played a full season keeps his real line."""
    if s["pa"] >= FULL_PA:
        return dict(s), False
    scale = FULL_PA / (s["pa"] + PAD_PA)
    out = {k: (s[k] + lg[k] * PAD_PA) * scale for k in HIT_COUNT}
    out["pa"] = FULL_PA
    out["ops"] = (s["ops"] * s["pa"] + lg["ops"] * PAD_PA) / (s["pa"] + PAD_PA)
    return out, True


def pace_pitcher(s, lg):
    full, pad = (FULL_IP_SP, PAD_IP_SP) if s["starter"] else (FULL_IP_RP, PAD_IP_RP)
    if s["ip"] >= full:
        return dict(s), False
    scale = full / (s["ip"] + pad)
    out = {k: (s[k] + lg[k] * pad) * scale for k in PIT_COUNT}
    out.update(ip=full, starter=s["starter"], APP=s["APP"] * full / s["ip"])
    return out, True


def zscores(rows, cats, is_ref):
    """Add z per category and their sum to each row. cats = {name: (value function, +1 or -1)}. The average and
    spread of each category come from the reference rows only (players who really played that much)."""
    ref = [r for r in rows if is_ref(r)]
    for name, (value, sign) in cats.items():
        xs = [value(r) for r in ref]
        mean, sd = statistics.mean(xs), statistics.pstdev(xs) or 1.0
        for r in rows:
            r["z"][name] = round(sign * (value(r) - mean) / sd, 2)
    totals = [sum(r["z"].values()) for r in ref]
    mean, sd = statistics.mean(totals), statistics.pstdev(totals) or 1.0
    for r in rows:
        t = sum(r["z"].values())
        r["z_total"] = round(t, 2)
        r["plus"] = round(100 + 15 * (t - mean) / sd)


def build(data_dir, players, yahoo):
    index, _ = upid_index(players)
    hit, pit, seen = [], [], set()
    for r in read(f"{data_dir}/mlb_hitting.jsonl.gz"):
        p = index.get(r["player_id"])
        if p and r["season"] == SEASON and (r["stat"].get("plateAppearances") or 0) >= MIN_PA:
            hit.append({"upid": str(p["upid"]), "name": p["name"], "mlb_id": r["player_id"], "kind": "hitter",
                        "raw": hitter(r["stat"]), "z": {}})
    for r in read(f"{data_dir}/mlb_pitching.jsonl.gz"):
        p = index.get(r["player_id"])
        if p and r["season"] == SEASON and (r["stat"].get("outs") or 0) >= MIN_IP * 3:
            pit.append({"upid": str(p["upid"]), "name": p["name"], "mlb_id": r["player_id"], "kind": "pitcher",
                        "raw": pitcher(r["stat"]), "z": {}})

    # league rates, per plate appearance and per inning, from the players who really played
    ref_hit = [r["raw"] for r in hit if r["raw"]["pa"] >= REF_PA]
    ref_pit = [r["raw"] for r in pit if r["raw"]["ip"] >= REF_IP]
    pa, ip = sum(s["pa"] for s in ref_hit), sum(s["ip"] for s in ref_pit)
    lg_hit = {k: sum(s[k] for s in ref_hit) / pa for k in HIT_COUNT}
    lg_hit["ops"] = sum(s["ops"] * s["pa"] for s in ref_hit) / pa
    lg_pit = {k: sum(s[k] for s in ref_pit) / ip for k in PIT_COUNT}
    lg_avg = sum(s["H"] for s in ref_hit) / sum(s["ab"] for s in ref_hit)
    for r in hit:
        r["s"], r["paced"] = pace_hitter(r["raw"], lg_hit)
    for r in pit:
        r["s"], r["paced"] = pace_pitcher(r["raw"], lg_pit)

    zscores(hit, {
        "R": (lambda r: r["s"]["R"], 1), "H": (lambda r: r["s"]["H"], 1), "HR": (lambda r: r["s"]["HR"], 1),
        "RBI": (lambda r: r["s"]["RBI"], 1), "SB": (lambda r: r["s"]["SB"], 1), "BB": (lambda r: r["s"]["BB"], 1),
        "TB": (lambda r: r["s"]["TB"], 1), "K": (lambda r: r["s"]["K"], -1),
        "AVG": (lambda r: r["s"]["H"] - lg_avg * r["s"]["ab"], 1),
        "OPS": (lambda r: (r["s"]["ops"] - lg_hit["ops"]) * r["s"]["pa"], 1),
    }, lambda r: r["raw"]["pa"] >= REF_PA)
    zscores(pit, {
        "APP": (lambda r: r["s"]["APP"], 1), "K": (lambda r: r["s"]["K"], 1),
        "ER": (lambda r: r["s"]["ER"], -1), "HR": (lambda r: r["s"]["HR"], -1), "TB": (lambda r: r["s"]["TB"], -1),
        "ERA": (lambda r: r["s"]["ER"] - lg_pit["ER"] * r["s"]["ip"], -1),
        "K/9": (lambda r: r["s"]["K"] - lg_pit["K"] * r["s"]["ip"], 1),
        "H/9": (lambda r: r["s"]["H"] - lg_pit["H"] * r["s"]["ip"], -1),
        "BB/9": (lambda r: r["s"]["BBp"] - lg_pit["BBp"] * r["s"]["ip"], -1),
    }, lambda r: r["raw"]["ip"] >= REF_IP)

    # one row per player: a two-way player keeps his better side
    scored = {}
    for r in sorted(hit + pit, key=lambda r: -r["plus"]):
        scored.setdefault(r["upid"], r)
    ranked = sorted(scored.values(), key=lambda r: (-r["plus"], -r["z_total"], r["name"]))
    rows = []
    for n, r in enumerate(ranked, start=1):
        played = f"{r['raw']['pa']} PA" if r["kind"] == "hitter" else f"{r['raw']['ip']:.0f} IP"
        rows.append({"sort": (n, 0), "upid": r["upid"], "name": r["name"], "mlb_id": r["mlb_id"], "kind": r["kind"],
                     "source": "z", "paced": r["paced"], "plus": r["plus"], "z_total": r["z_total"], "z": r["z"],
                     "played": played, "yahoo_rank": None, "z_rank": n})
        seen.add(r["upid"])
    yahoo_by_upid = {y["upid"]: y["rank"] for y in yahoo if y.get("upid")}
    for row in rows:
        # the better of the two: a star coming off a bad or lost year is held up by Yahoo's rank, and a
        # breakout Yahoo has not caught up with is held up by his numbers
        row["z_rank"] = row["sort"][0]
        row["yahoo_rank"] = yahoo_by_upid.get(row["upid"])
        if row["yahoo_rank"] is not None and row["yahoo_rank"] < row["z_rank"]:
            row["sort"], row["source"] = (row["yahoo_rank"], 1), "yahoo"
    for y in yahoo:
        if y.get("upid") and y["upid"] not in seen:
            seen.add(y["upid"])
            rows.append({"sort": (y["rank"], 1), "upid": y["upid"], "name": y["name"], "mlb_id": y.get("mlb_id"),
                         "kind": "pitcher" if y.get("position") in ("SP", "RP", "P", "SP,RP") else "hitter",
                         "source": "yahoo", "paced": False, "plus": None, "z_total": None, "z": None, "played": None,
                         "yahoo_rank": y["rank"], "z_rank": None})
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
    paced = sum(1 for r in rows if r["paced"])
    print(f"{len(rows)} ranked: {by['z']} by z-score ({n_hit} hitters with {MIN_PA}+ PA, {n_pit} pitchers with {MIN_IP}+ IP; "
          f"{paced} of them paced to a full season), {by['yahoo']} by Yahoo rank")
    for r in rows[:40]:
        print(f"{r['rank']:4} {r['name']:24} {r['kind']:7} {r['source']:5} plus {r['plus']}  yahoo {r['yahoo_rank']}  "
              f"{r['played'] or ''}{' (paced)' if r['paced'] else ''}")
    if args.write:
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump({"season": SEASON, "min_pa": MIN_PA, "min_ip": MIN_IP, "count": len(rows), "players": rows},
                      f, indent=2, ensure_ascii=False)
        print("written", OUT)


if __name__ == "__main__":
    main()
