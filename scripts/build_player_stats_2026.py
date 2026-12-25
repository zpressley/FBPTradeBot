"""Add 2026 season lines to data/player_stats.json.

Source: the season pulls saved on the milb-data branch (MLB Stats API):
    milb_data/mlb_hitting.jsonl.gz, mlb_pitching.jsonl.gz      (majors)
    milb_data/season_hitting.jsonl.gz, season_pitching.jsonl.gz (A, A+, AA, AAA)

Rows match the shape of the 2025 rows already in the file. Players are joined
by MLB id to the UPID in data/combined_players.json; an MLB id held by two
UPIDs is used only when exactly one of them is on an FBP team, otherwise the
player is reported and left out. A minor league row (all levels added
together) is written only for a player on an FBP team who has no 2026 major
league row of that kind, so no player has two rows for one season and kind.

Safe to run twice: existing 2026 rows are replaced.

    python3 scripts/build_player_stats_2026.py --data DIR [--write]
"""
import argparse
import collections
import gzip
import json

SEASON = 2026
SOURCE = "mlb_api_2026"
BAT_MLB = ["gamesPlayed", "atBats", "runs", "hits", "doubles", "triples", "homeRuns", "rbi",
           "stolenBases", "caughtStealing", "baseOnBalls", "strikeOuts", "avg", "obp", "slg", "ops",
           "plateAppearances", "totalBases", "hitByPitch", "sacFlies", "sacBunts",
           "groundIntoDoublePlay", "leftOnBase", "intentionalWalks", "babip"]
PIT_MLB = ["gamesPlayed", "gamesStarted", "wins", "losses", "saves", "holds", "blownSaves",
           "saveOpportunities", "inningsPitched", "hits", "runs", "earnedRuns", "homeRuns",
           "baseOnBalls", "strikeOuts", "battersFaced", "outs", "completeGames", "shutouts", "era",
           "whip", "numberOfPitches", "strikes", "strikePercentage", "hitBatsmen", "balks",
           "wildPitches", "pickoffs", "inheritedRunners", "inheritedRunnersScored", "gamesFinished"]
BAT_SUM = ["atBats", "plateAppearances", "runs", "hits", "doubles", "triples", "homeRuns", "rbi",
           "stolenBases", "caughtStealing", "baseOnBalls", "strikeOuts", "totalBases", "leftOnBase",
           "hitByPitch", "sacFlies"]
PIT_SUM = ["gamesStarted", "hits", "runs", "earnedRuns", "baseOnBalls", "strikeOuts", "homeRuns",
           "wins", "losses", "saves", "holds", "blownSaves", "battersFaced", "completeGames",
           "shutouts", "outs"]


def read(path):
    with gzip.open(path, "rt") as f:
        return [json.loads(line) for line in f]


def upid_index(players):
    by_id = collections.defaultdict(list)
    for p in players:
        if p.get("mlb_id"):
            by_id[int(p["mlb_id"])].append(p)
    index, ambiguous = {}, []
    for mlb_id, recs in by_id.items():
        if len(recs) == 1:
            index[mlb_id] = recs[0]
            continue
        owned = [r for r in recs if r.get("FBP_Team")]
        if len(owned) == 1:
            index[mlb_id] = owned[0]
        else:
            ambiguous.append((mlb_id, [r["upid"] for r in recs]))
    return index, ambiguous


def base(p, src, stat_type, level):
    return {
        "upid": str(p["upid"]), "player_name": p["name"], "season": SEASON,
        "mlb_team": (src.get("team") or "").lower(), "mlb_id": int(p["mlb_id"]),
        "fbp_name": p["name"], "fbp_manager": p.get("manager") or "",
        "fbp_contract": p.get("contract_type") or "", "fbp_player_type": p.get("player_type") or "",
        "age": src["stat"].get("age"), "position": p.get("position"),
        "stat_type": stat_type, "level": level, "source": SOURCE,
    }


def rate(n, d, places=3):
    return round(n / d, places) if d else None


def build(data_dir, players):
    index, ambiguous = upid_index(players)
    rows, have = [], set()

    for fname, stat_type, keys in (("mlb_hitting", "batting", BAT_MLB), ("mlb_pitching", "pitching", PIT_MLB)):
        for r in read(f"{data_dir}/{fname}.jsonl.gz"):
            p = index.get(r["player_id"])
            if not p or r["season"] != SEASON:
                continue
            st = r["stat"]
            if stat_type == "batting" and not st.get("plateAppearances"):
                continue
            row = base(p, r, stat_type, "MLB")
            row.update({k: st.get(k) for k in keys})
            if stat_type == "batting":
                row.update({"inningsPitched": None, "era": None, "whip": None})
            else:
                row.update({"atBats": None, "avg": None, "ops": None})
            rows.append(row)
            have.add((row["upid"], stat_type))

    for fname, stat_type, keys in (("season_hitting", "batting", BAT_SUM), ("season_pitching", "pitching", PIT_SUM)):
        totals, last = {}, {}
        for r in read(f"{data_dir}/{fname}.jsonl.gz"):
            p = index.get(r["player_id"])
            if not p or r["season"] != SEASON or not p.get("FBP_Team"):
                continue
            if (str(p["upid"]), stat_type) in have:
                continue
            t = totals.setdefault(p["upid"], collections.Counter())
            for k in keys + ["gamesPlayed"]:
                t[k] += r["stat"].get(k) or 0
            last[p["upid"]] = (p, r)
        for upid, t in totals.items():
            p, r = last[upid]
            if stat_type == "batting" and not t["plateAppearances"]:
                continue
            row = base(p, r, stat_type, "MiLB")
            row["games"] = t["gamesPlayed"]
            if stat_type == "batting":
                row.update({k: t[k] for k in BAT_SUM})
                ob = t["hits"] + t["baseOnBalls"] + t["hitByPitch"]
                row["avg"] = rate(t["hits"], t["atBats"])
                row["obp"] = rate(ob, t["atBats"] + t["baseOnBalls"] + t["hitByPitch"] + t["sacFlies"])
                row["slg"] = rate(t["totalBases"], t["atBats"])
                row["ops"] = None if row["obp"] is None or row["slg"] is None else round(row["obp"] + row["slg"], 3)
            else:
                row.update({k: t[k] for k in PIT_SUM})
                outs = t["outs"]
                row["inningsPitched"] = float(f"{outs // 3}.{outs % 3}")
                row["era"] = rate(27 * t["earnedRuns"], outs, 2)
                row["whip"] = rate(3 * (t["hits"] + t["baseOnBalls"]), outs, 2)
            rows.append(row)
    return rows, ambiguous


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="directory holding the milb_data/*.jsonl.gz files")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()

    with open("data/combined_players.json") as f:
        players = json.load(f)
    with open("data/player_stats.json") as f:
        stats = json.load(f)

    rows, ambiguous = build(args.data, players)
    kept = [r for r in stats if r.get("season") != SEASON]
    counts = collections.Counter((r["level"], r["stat_type"]) for r in rows)
    print(f"{len(rows)} rows for {SEASON}: {dict(counts)}")
    print(f"replacing {len(stats) - len(kept)} existing {SEASON} rows")
    print(f"{len(ambiguous)} MLB ids held by more than one UPID, left out: {ambiguous}")
    if args.write:
        with open("data/player_stats.json", "w") as f:
            json.dump(kept + rows, f, indent=2)
        print("written")


if __name__ == "__main__":
    main()
