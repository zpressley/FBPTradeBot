"""Which UPID is each 2026 minor leaguer? A report; it writes nothing.

Reads the season lines pulled for the minor league game (branch milb-data) and asks the registry
(league/identity.py) about every player who appeared in AAA, AA, High-A or Single-A, the way any
feed would: by MLB id first, then by name, team and position. A name match is then checked
against what the matched record already holds, because a name alone is not proof.
"""
import gzip
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from league import identity  # noqa: E402
from scripts.db.common import connect  # noqa: E402

API = "https://statsapi.mlb.com/api/v1"
SEASON = 2026


def parent_orgs():
    majors = {t["id"]: t["abbreviation"] for t in requests.get(f"{API}/teams", params={"sportId": 1, "season": SEASON}, timeout=30).json()["teams"]}
    minors = requests.get(f"{API}/teams", params={"sportIds": "11,12,13,14", "season": SEASON}, timeout=30).json()["teams"]
    return {t["name"]: majors.get(t.get("parentOrgId"), "") for t in minors}


def pool(data_dir, orgs):
    players = {}
    for kind in ("hitting", "pitching"):
        with gzip.open(Path(data_dir) / f"season_{kind}.jsonl.gz", "rt") as f:
            for line in f:
                r = json.loads(line)
                if r["season"] != SEASON:
                    continue
                p = players.setdefault(str(r["player_id"]), {"name": r["name"], "pos": set(), "orgs": [], "levels": set()})
                p["pos"].add(r.get("pos") or ("P" if kind == "pitching" else ""))
                p["levels"].add(r["level"])
                org = orgs.get(r["team"], "")
                if org and org not in p["orgs"]:
                    p["orgs"].append(org)
    return players


def main(data_dir):
    orgs = parent_orgs()
    players = pool(data_dir, orgs)
    counts, lists = Counter(), defaultdict(list)
    with connect() as conn:
        canon = {o: conn.execute("select mlb_abbr(%s)", (o,)).fetchone()[0] for o in set(orgs.values()) if o}
        for mlb_id, p in sorted(players.items(), key=lambda kv: kv[1]["name"]):
            position = ",".join(sorted(x for x in p["pos"] if x))
            team = p["orgs"][-1] if p["orgs"] else None
            how, hit = identity._find(conn, name=p["name"], team=team, position=position, ids={"mlb": mlb_id})
            who = f"{p['name']} ({position}, {'/'.join(p['orgs']) or '?'}, {'/'.join(sorted(p['levels']))}, MLB {mlb_id})"
            if how == "id":
                counts["1. already has a UPID with this MLB id"] += 1
            elif how == "unknown":
                counts["5. not in the registry: would get a new UPID"] += 1
            elif how == "ambiguous":
                counts["4. several records share the name: admin to pick"] += 1
                lists["4"].append(who + " -> " + "; ".join(f"UPID {c['upid']} {c['name']} {c['team']} {c['positions']}" for c in hit))
            else:
                ours = conn.execute("""select p.upid, p.name, mlb_abbr(p.mlb_team), p.positions,
                                              (select string_agg(external_id, ',') from player_external_ids e
                                                where e.upid = p.upid and e.source = 'mlb')
                                         from players p where p.upid = %s""", (hit,)).fetchone()
                _, our_name, our_team, our_pos, our_mlb = ours
                card = f"UPID {hit} {our_name} {our_team} {our_pos}"
                same_team = our_team in {canon[o] for o in p["orgs"]}
                same_pos = bool(identity._position_groups(position) & identity._position_groups(our_pos))
                if our_mlb:
                    counts["3. same name, but that record holds another MLB id: a different man, new UPID unless an admin says otherwise"] += 1
                    lists["3"].append(f"{who} -> {card} holds MLB {our_mlb}")
                elif same_team and same_pos:
                    counts["2a. name, team and position agree with a record that has no MLB id: fill the id in"] += 1
                    lists["2a"].append(f"{who} -> {card}")
                else:
                    counts["2b. name matches a record with no MLB id, but team or position differs: admin to confirm"] += 1
                    lists["2b"].append(f"{who} -> {card}")
    print(f"{len(players)} players appeared in AAA, AA, High-A or Single-A in {SEASON}\n")
    for label, n in sorted(counts.items()):
        print(f"{n:6d}  {label}")
    for key in ("2a", "2b", "3", "4"):
        print(f"\n== {key} ({len(lists[key])}) ==")
        for row in lists[key]:
            print(row)


if __name__ == "__main__":
    main(sys.argv[1])
