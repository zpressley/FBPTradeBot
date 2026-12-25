"""Open a "would you rather" player rater, or load its result into a draft's ranking.

    python3 scripts/draft/create_rater_pool.py --pool keeper-2027 --label "Keeper Draft" --top 200 --by WAR
        Opens a rater for the best `--top` players in data/player_rankings.json who are on no team (no open
        contract): the players likely to be drafted. Run it after the keeper deadline, when the players who
        were not kept have been released. --include-owned takes owned players too (for a trial run).

    python3 scripts/draft/create_rater_pool.py --pool keeper-2027 --apply-to-draft keeper-2027 --by WAR
        Makes the rater's order the draft's ranking: the rated players first, in the rater's order, then the
        rest of data/player_rankings.json in its own order. Replaces any ranking the draft already has.

Uses DATABASE_URL. --dry-run prints what it would do and writes nothing.
"""
import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from draft import service as ds  # noqa: E402
from league import actions, rater  # noqa: E402
from scripts.db.common import connect  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pool", required=True)
    ap.add_argument("--by", required=True, help="the admin team doing this")
    ap.add_argument("--label")
    ap.add_argument("--top", type=int, default=200)
    ap.add_argument("--target", type=int, default=20)
    ap.add_argument("--include-owned", action="store_true")
    ap.add_argument("--apply-to-draft")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    ranked = json.loads((REPO_ROOT / "data" / "player_rankings.json").read_text(encoding="utf-8"))["players"]
    with connect() as conn:
        conn.autocommit = True
        known = {r[0] for r in conn.execute("select upid from players where merged_into is null")}
        if args.apply_to_draft:
            order = [r["upid"] for r in rater.ranking(conn, args.pool)]
            rated = set(order)
            order += [r["upid"] for r in ranked if r["upid"] not in rated and r["upid"] in known]
            rows = [{"upid": u, "rank": n} for n, u in enumerate(order, start=1)]
            out = ds.upload_rankings(conn, args.apply_to_draft, rows, source=f"rater:{args.pool}", dry_run=args.dry_run, actor=args.by)
            print(f"{len(rated)} rated players first, {len(rows)} in all. matched {out['matched']}, "
                  f"unmatched {len(out['unmatched'])}, saved {out['saved']}")
            for u in out["unmatched"][:10]:
                print("  unmatched:", u)
            return
        owned = set() if args.include_owned else {r[0] for r in conn.execute("select upid from contracts where valid_to is null")}
        upids = [r["upid"] for r in ranked if r["upid"] in known and r["upid"] not in owned][:args.top]
        names = {r["upid"]: r["name"] for r in ranked}
        print(f"{len(upids)} players. First ten: {[names[u] for u in upids[:10]]}")
        if args.dry_run:
            return
        season = actions._season(conn, None)
        print(rater.create_pool(conn, args.pool, season, args.label or args.pool, upids, args.by, target=args.target))


if __name__ == "__main__":
    main()
