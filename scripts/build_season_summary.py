"""Full-season team stats for the website's off-season standings page.

    python3 scripts/build_season_summary.py 2026 ../fbp-hub/content/season-2026.json

Reads data/historical/yahoo_records_data.json (every weekly matchup) and adds each team's weeks
up twice: the regular season and the playoffs (consolation games included, since every team
plays them). Counting stats are plain sums. AVG, ERA and K/9 are worked out from the summed
hits, at-bats, earned runs, strikeouts and innings. Yahoo does not give the pieces behind OPS,
H/9 and BB/9, so those are the weekly figures averaged by at-bats (OPS) or innings (H/9, BB/9):
within a point or two of Yahoo's own season number.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def outs(ip):
    whole, _, part = str(ip or "0").partition(".")
    return int(whole or 0) * 3 + int(part or 0)


def num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def build(season):
    data = next(s for s in json.loads((ROOT / "data/historical/yahoo_records_data.json").read_text()) if s["season"] == season)
    teams_cfg = json.loads((ROOT / "config/managers.json").read_text())["teams"]
    abbr_of = {str(info["yahoo_team_id"]): abbr for abbr, info in teams_cfg.items()}
    ids = {(c["name"], c["group"]): c["stat_id"] for c in data["categories"]}
    hab, ip_id = ids[("H/AB", "B")], ids[("IP", "P")]
    rates = {ids[(n, g)] for n, g in (("AVG", "B"), ("OPS", "B"), ("ERA", "P"), ("K/9", "P"), ("H/9", "P"), ("BB/9", "P"))}
    counting = [c["stat_id"] for c in data["categories"] if c["stat_id"] not in rates | {hab, ip_id}]

    def summary(playoffs):
        rows = []
        for team in data["teams"]:
            key = team["team_key"]
            weeks = [(side, other) for m in data["matchups"] if m["playoffs"] == playoffs and len(m["teams"]) == 2
                     for side, other in (m["teams"], m["teams"][::-1]) if side["team_key"] == key]
            if not weeks:
                continue
            total = {sid: sum(int(num(side["stats"].get(sid))) for side, _ in weeks) for sid in counting}
            hits = sum(int((side["stats"].get(hab) or "0/0").split("/")[0]) for side, _ in weeks)
            at_bats = sum(int((side["stats"].get(hab) or "0/0").split("/")[1]) for side, _ in weeks)
            n_outs = sum(outs(side["stats"].get(ip_id)) for side, _ in weeks)
            innings = n_outs / 3

            def weighted(stat, weight):
                pairs = [(num(side["stats"].get(ids[stat])), weight(side)) for side, _ in weeks]
                return sum(v * w for v, w in pairs) / max(1e-9, sum(w for _, w in pairs))

            by_ab = lambda side: int((side["stats"].get(hab) or "0/0").split("/")[1])  # noqa: E731
            by_ip = lambda side: outs(side["stats"].get(ip_id))  # noqa: E731
            cats = {sid: str(value) for sid, value in total.items()}
            cats[hab] = f"{hits}/{at_bats}"
            cats[ip_id] = f"{n_outs // 3}.{n_outs % 3}"
            cats[ids[("AVG", "B")]] = f"{hits / max(1, at_bats):.3f}".lstrip("0")
            cats[ids[("OPS", "B")]] = f"{weighted(('OPS', 'B'), by_ab):.3f}".lstrip("0")
            cats[ids[("ERA", "P")]] = f"{total[ids[('ER', 'P')]] * 9 / max(1e-9, innings):.2f}"
            cats[ids[("K/9", "P")]] = f"{total[ids[('K', 'P')]] * 9 / max(1e-9, innings):.2f}"
            cats[ids[("H/9", "P")]] = f"{weighted(('H/9', 'P'), by_ip):.2f}"
            cats[ids[("BB/9", "P")]] = f"{weighted(('BB/9', 'P'), by_ip):.2f}"
            won = sum(int(num(side["score"])) for side, _ in weeks)
            lost = sum(int(num(other["score"])) for _, other in weeks)
            tied = sum(len([c for c in data["categories"] if not c["display_only"]]) for _ in weeks) - won - lost
            rows.append({"team": abbr_of[key.rsplit(".", 1)[-1]], "team_name": team["team_name"], "finish": int(team["rank"]),
                         "record": f"{won}-{lost}-{tied}", "weeks": len(weeks), "categories_by_id": cats})
        return rows

    return {"season": season, "regular": summary(False), "playoffs": summary(True)}


if __name__ == "__main__":
    season, out = int(sys.argv[1]), Path(sys.argv[2])
    result = build(season)
    out.write_text(json.dumps(result, indent=1) + "\n")
    print(f"{season}: {len(result['regular'])} teams, regular season and playoffs, written to {out}")
