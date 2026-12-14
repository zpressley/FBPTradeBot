"""Which UPID is each 2026 minor leaguer? A report; it writes nothing unless told to.

Reads the season lines pulled for the minor league game (branch milb-data) and asks the registry
(league/identity.py) about every player who appeared in AAA, AA, High-A or Single-A, the way any
feed would: by MLB id first, then by name, team and position. A name match is then checked
against what the matched record already holds, because a name alone is not proof.

--apply writes the MLB id onto the records in groups 2a and 2b only (name, team and position
agree). --merge 8003:8299,... merges those pairs first, as the named admin; the older UPID survives.
"""
import gzip
import json
import re
import sys
import unicodedata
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
    """(season, minor league team name) -> parent club abbreviation, for every season in the data."""
    out = {}
    for season in range(2021, SEASON + 1):
        clubs = requests.get(f"{API}/teams", params={"sportId": 1, "season": season}, timeout=30).json()["teams"]
        majors = {t["id"]: t["abbreviation"] for t in clubs}
        out.update({(season, t["name"]): t["abbreviation"] for t in clubs})
        minors = requests.get(f"{API}/teams", params={"sportIds": "11,12,13,14", "season": season}, timeout=30).json()["teams"]
        out.update({(season, t["name"]): majors.get(t.get("parentOrgId"), "") for t in minors})
    return out


def plain(name):
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    name = re.sub(r"[^a-z ]", "", name)
    return re.sub(r"\s+(jr|sr|ii|iii|iv)$", "", " ".join(name.split()))


def pool(data_dir, orgs):
    """2026 players, each with every club he has played for since 2021, and how many men share each name."""
    players, past, names = {}, defaultdict(set), defaultdict(set)
    for kind in ("hitting", "pitching"):
        for prefix in ("season", "mlb"):
            path = Path(data_dir) / f"{prefix}_{kind}.jsonl.gz"
            if not path.exists():
                continue
            with gzip.open(path, "rt") as f:
                for line in f:
                    r = json.loads(line)
                    pid = str(r["player_id"])
                    names[plain(r["name"])].add(pid)
                    org = orgs.get((r["season"], r.get("team")), "")
                    if org:
                        past[pid].add(org)
                    if prefix != "season" or r["season"] != SEASON:
                        continue
                    p = players.setdefault(pid, {"name": r["name"], "pos": set(), "orgs": [], "levels": set()})
                    p["pos"].add(r.get("pos") or ("P" if kind == "pitching" else ""))
                    p["levels"].add(r["level"])
                    if org and org not in p["orgs"]:
                        p["orgs"].append(org)
    for pid, p in players.items():
        p["past"] = past[pid]
        p["namesakes"] = len(names[plain(p["name"])])
    return players


def main(data_dir, apply=False, merges=(), by=None, likely=False, create=False):
    orgs = parent_orgs()
    players = pool(data_dir, orgs)
    counts, lists = Counter(), defaultdict(list)
    with connect() as conn:
        canon = {o: conn.execute("select mlb_abbr(%s)", (o,)).fetchone()[0] for o in set(orgs.values()) if o}
        for a, b in merges:
            print(identity.merge(conn, a, b, by=by)["message"])
        held = {r[0] for r in conn.execute("select external_id from player_external_ids where source = 'mlb'")}
        write, new, failed = [], [], []
        for mlb_id, p in sorted(players.items(), key=lambda kv: kv[1]["name"]):
            position = ",".join(sorted(x for x in p["pos"] if x))
            team = p["orgs"][-1] if p["orgs"] else None  # noqa
            if mlb_id in held:
                counts["1. already has a UPID with this MLB id"] += 1
                continue
            how, hit = identity._find(conn, name=p["name"], team=team, position=position, ids={"mlb": mlb_id})
            who = f"{p['name']} ({position}, {'/'.join(p['orgs']) or '?'}, {'/'.join(sorted(p['levels']))}, MLB {mlb_id})"
            if how == "id":
                counts["1. already has a UPID with this MLB id"] += 1
            elif how == "unknown":
                counts["5. not in the registry: would get a new UPID"] += 1
                new.append((mlb_id, p["name"], team, position, False))
            elif how == "ambiguous":
                counts["4. several records share the name: admin to pick"] += 1
                lists["4"].append(who + " -> " + "; ".join(f"UPID {c['upid']} {c['name']} {c['team']} {c['positions']}" for c in hit))
                if len({(" ".join(c["name"].split()), c["team"]) for c in hit}) == 1:
                    lists["dup"].append("; ".join(f"UPID {c['upid']} '{c['name']}' {c['team']} {c['positions']}" for c in hit))
            else:
                ours = conn.execute("""select p.upid, p.name, mlb_abbr(p.mlb_team), p.positions,
                                              (select string_agg(external_id, ',') from player_external_ids e
                                                where e.upid = p.upid and e.source = 'mlb')
                                         from players p where p.upid = %s""", (hit,)).fetchone()
                _, our_name, our_team, our_pos, our_mlb = ours
                card = f"UPID {hit} {our_name} {our_team} {our_pos}"
                same_team = our_team in {canon[o] for o in p["orgs"]}
                was_there = our_team in {canon[o] for o in p["past"]}
                same_pos = bool(identity._position_groups(position) & identity._position_groups(our_pos))
                only_one = p["namesakes"] == 1
                if our_mlb:
                    counts["3. same name, but that record holds another MLB id: a different man, new UPID unless an admin says otherwise"] += 1
                    lists["3"].append(f"{who} -> {card} holds MLB {our_mlb}")
                    new.append((mlb_id, p["name"], team, position, True))
                elif same_team and same_pos:
                    counts["2a. name, team and position agree with a record that has no MLB id: fill the id in"] += 1
                    lists["2a"].append(f"{who} -> {card}")
                    write.append((hit, p["name"], mlb_id))
                elif was_there and same_pos:
                    counts["2b. name and position agree, and he played for the record's club before 2026 (he moved): fill the id in"] += 1
                    lists["2b"].append(f"{who} -> {card}")
                    write.append((hit, p["name"], mlb_id))
                elif only_one and (same_pos or not our_pos) and (same_team or was_there or not our_team):
                    counts["2c. the only pro player of that name since 2021, and nothing on the record disagrees (blank team or position): likely"] += 1
                    lists["2c"].append(f"{who} -> {card}")
                    if likely:
                        write.append((hit, p["name"], mlb_id))
                else:
                    counts["2d. name matches a record with no MLB id, but team or position disagrees: admin to confirm"] += 1
                    lists["2d"].append(f"{who} -> {card} [{p['namesakes']} pro player(s) of that name]")
        if apply:
            for upid, name, mlb_id in write:
                with conn.transaction():
                    identity._learn(conn, upid, name=name, ids={"mlb": mlb_id}, source="milb_pool", by="milb_pool")
                    identity._audit(conn, "milb_pool", "ids_added", upid, ids={"mlb": mlb_id})
            conn.execute("""update players p set mlb_id = e.external_id::int from player_external_ids e
                             where e.upid = p.upid and e.source = 'mlb' and p.mlb_id is null and p.upid = any(%s)
                               and not exists (select 1 from players q where q.mlb_id = e.external_id::int)""",
                         ([w[0] for w in write],))
        made = 0
        if create:
            # A different MLB id is a different man, so a namesake is confirmed as one. The registry
            # still refuses when nothing on record would tell the two apart; those go to an admin.
            for mlb_id, name, team, position, namesake in new:
                for different in ((True,) if namesake else (False, True)):
                    try:
                        made += identity.create_player(conn, name=name, team=team, position=position, by=by,
                                                       request_id=f"milb{SEASON}:{mlb_id}", player_type="Farm",
                                                       different_player=different, mlb_id=mlb_id)["created"]
                        break
                    except identity.RuleError as e:
                        error = str(e)
                else:
                    failed.append(f"{name} ({position}, {team}, MLB {mlb_id}): {error}")
    print(f"MLB ids {'WRITTEN' if apply else 'that would be written'}: {len(write)}")
    print(f"New UPIDs {'CREATED: ' + str(made) if create else 'that would be created: ' + str(len(new))}")
    print(f"\n== could not be created, admin to sort out ({len(failed)}) ==")
    for row in failed:
        print(row)
    print(f"{len(players)} players appeared in AAA, AA, High-A or Single-A in {SEASON}\n")
    for label, n in sorted(counts.items()):
        print(f"{n:6d}  {label}")
    for key in ("2a", "2b", "2c", "2d", "3", "4", "dup"):
        print(f"\n== {key} ({len(lists[key])}) ==")
        for row in lists[key]:
            print(row)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("data_dir")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--merge", default="")
    ap.add_argument("--by", default=None)
    ap.add_argument("--likely", action="store_true", help="with --apply, also write group 2c")
    ap.add_argument("--create", action="store_true", help="give groups 3 and 5 new UPIDs")
    a = ap.parse_args()
    main(a.data_dir, apply=a.apply, merges=[tuple(x.split(":")) for x in a.merge.split(",") if x], by=a.by,
         likely=a.likely, create=a.create)
