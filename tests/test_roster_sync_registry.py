"""With a database, the Yahoo roster sync asks the UPID registry who a player is and never guesses."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "data_pipeline"))

import roster_sync  # noqa: E402


def _run(monkeypatch, registry):
    files = {
        roster_sync.YAHOO_FILE: {"WAR": [{"name": "Zéd Qwerty Jr.", "position": "SS", "team": "NYY", "yahoo_id": "990001"}]},
        roster_sync.COMBINED_FILE: [
            {"upid": "9001", "name": "Zed Qwerty", "player_type": "MLB", "manager": "", "FBP_Team": "", "yahoo_id": ""},
            {"upid": "9002", "name": "Zéd Qwerty Jr.", "player_type": "MLB", "manager": "", "FBP_Team": "", "yahoo_id": "990001"},
        ],
        roster_sync.PLAYER_LOG_FILE: [],
    }
    monkeypatch.setattr(roster_sync, "_load_json", lambda path: files.get(path))
    monkeypatch.setattr(roster_sync, "_load_managers", lambda: {"WAR": {"name": "Weekend Warriors", "manager": "WAR"}})
    monkeypatch.setattr(roster_sync, "_load_upid_name_index", lambda: {})
    monkeypatch.setattr(roster_sync, "_load_upid_by_upid", lambda: {})
    monkeypatch.setattr(roster_sync, "_load_trade_owner_lock_map", lambda: {})
    monkeypatch.setattr(roster_sync, "_registry_resolver", lambda: registry)
    result = roster_sync.run_sync(dry_run=True)
    return result, files[roster_sync.COMBINED_FILE]


def test_the_registry_decides_which_record_a_yahoo_player_is(monkeypatch):
    # Left to itself the sync would match on the Yahoo ID and pick 9002; the registry says he is 9001.
    result, players = _run(monkeypatch, lambda yp: "9001")
    assert [a["upid"] for a in result.mlb_adds] == ["9001"]
    assert len(players) == 2


def test_a_player_the_registry_will_not_guess_at_is_left_alone(monkeypatch):
    result, players = _run(monkeypatch, lambda yp: "")
    assert result.mlb_adds == [] and len(result.unmatched) == 1
    assert len(players) == 2 and all(not p["FBP_Team"] for p in players)
