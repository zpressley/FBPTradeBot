"""Fill in outside IDs (MLB, Yahoo, FanGraphs, Baseball Reference) from an ID map CSV.

Made for the Smart Fantasy Baseball player ID map, which Zach trusts and which is updated
often. Columns read: PLAYERNAME, TEAM, POS, MLBID, YAHOOID, IDFANGRAPHS, BREFID.

For each row it finds the UPID the way every feed does (league/identity.py), by an ID we
already hold and then by name, team and position. It only ever ADDS an ID to a player who is
already on record: it creates no players, queues nobody, and never moves an ID from one UPID
to another. Anything that disagrees with what we hold is listed and left alone.

Dry run by default; --apply writes.
"""
import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from league import identity  # noqa: E402
from scripts.db.common import connect  # noqa: E402

COLUMNS = {"mlb": "MLBID", "yahoo": "YAHOOID", "fangraphs": "IDFANGRAPHS", "bbref": "BREFID"}


def import_rows(conn, rows, *, apply):
    counts, conflicts = Counter(), []
    held = {(r[0], r[1]): r[2] for r in conn.execute("select source, external_id, upid from player_external_ids")}
    for row in rows:
        ids = {source: (row.get(col) or "").strip() for source, col in COLUMNS.items()}
        ids = {source: value for source, value in ids.items() if value and value.upper() not in ("N/A", "NA", "0")}
        name = (row.get("PLAYERNAME") or "").strip()
        if not ids or not name:
            continue
        how, hit = identity._find(conn, name=name, team=row.get("TEAM"), position=row.get("POS"), ids=ids)
        if how not in ("id", "name"):
            counts["not one of our players, or not sure which"] += 1
            continue
        if how == "name":
            # A name alone is not proof: the map is full of other men called Jose Ramirez. Take a
            # name match only when the team agrees too.
            ours = conn.execute("select mlb_abbr(mlb_team) = mlb_abbr(%s) from players where upid = %s",
                                ((row.get("TEAM") or "").strip().upper(), hit)).fetchone()[0]
            if not ours:
                counts["same name, different team: left alone"] += 1
                continue
        wrong = [f"{source} {value} is on UPID {held[(source, value)]}" for source, value in ids.items()
                 if (source, value) in held and identity._survivor(conn, held[(source, value)]) != hit]
        mine = {}
        for source, value in conn.execute("select source, external_id from player_external_ids where upid = %s", (hit,)):
            mine.setdefault(source, set()).add(value)
        # FanGraphs gives a minor leaguer an "sa" ID and a new number when he debuts. Both are his.
        graduated = ("fangraphs" in ids and not ids["fangraphs"].startswith("sa")
                     and all(v.startswith("sa") for v in mine.get("fangraphs", ())))
        wrong += [f"we hold {source} {', '.join(sorted(mine[source]))}, the map says {value}" for source, value in ids.items()
                  if source in mine and value not in mine[source] and not (source == "fangraphs" and graduated)]
        if wrong:
            conflicts.append(f"UPID {hit} {name}: " + "; ".join(wrong))
            continue
        new = {source: value for source, value in ids.items()
               if source not in mine or (source == "fangraphs" and graduated and value not in mine[source])}
        if not new:
            counts["already complete"] += 1
            continue
        counts[f"matched by {how}"] += 1
        counts["ids added"] += len(new)
        if apply:
            with conn.transaction():
                identity._learn(conn, hit, name=name, ids=new, source="id_map", by="id_map")
                identity._audit(conn, "id_map", "ids_added", hit, ids=new)
            held.update({(source, value): hit for source, value in new.items()})
    return counts, conflicts


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("csv_path")
    ap.add_argument("--apply", action="store_true", help="write the IDs (default: report only)")
    args = ap.parse_args()
    with open(args.csv_path, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    with connect() as conn:
        counts, conflicts = import_rows(conn, rows, apply=args.apply)
    print(f"{len(rows)} rows in the map; {'APPLIED' if args.apply else 'dry run, nothing written'}")
    for what, n in sorted(counts.items()):
        print(f"  {what}: {n}")
    print(f"  disagreements left alone: {len(conflicts)}")
    for line in conflicts:
        print("   ", line)
