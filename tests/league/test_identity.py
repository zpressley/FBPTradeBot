"""Spec 09 (draft), the UPID registry: league/identity.py. Numbers match the spec's test list.
Needs the local Postgres via DATABASE_URL; every test rolls back.
"""

import threading

import psycopg
import pytest

from league import identity as I
from league.actions import NotAdmin, RuleError


def player(conn, upid, name, team="", positions="", **ids):
    conn.execute("insert into players (upid, name, mlb_team, positions, player_type) values (%s, %s, %s, %s, 'MLB')",
                 (upid, name, team or None, positions or None))
    conn.execute("insert into player_aliases (alias_normalized, upid) values (draft_norm(%s), %s)", (name, upid))
    for source, value in ids.items():
        conn.execute("insert into player_external_ids (source, external_id, upid) values (%s, %s, %s)",
                     (source, str(value), upid))
    return upid


def count(conn, sql, *params):
    return conn.execute(sql, params).fetchone()[0]


def create(conn, name="Zed Qwerty", team="NYY", position="SS", request_id="req-1", by="WAR", **kw):
    return I.create_player(conn, name=name, team=team, position=position, by=by, request_id=request_id, **kw)


# 1
def test_an_outside_id_finds_the_player_however_the_name_is_spelled(conn):
    player(conn, "t1", "Zed Qwerty", "NYY", "SS", yahoo="990001")
    assert I.resolve(conn, source="yahoo", name="Z. Kwerty", yahoo_id="990001") == {"upid": "t1", "by": "id"}
    assert I.resolve(conn, source="yahoo", name="z kwerty")["upid"] == "t1"          # the new spelling was learned


# 2
@pytest.mark.parametrize("spelling", ["Zéd Qwérty", "zed qwerty", "ZED QWERTY JR.", "Zed  Qwerty II"])
def test_accents_case_and_suffixes_do_not_matter(conn, spelling):
    player(conn, "t1", "Zed Qwerty")
    assert I.resolve(conn, source="mlb", name=spelling) == {"upid": "t1", "by": "name"}


# 3
def test_same_name_is_settled_by_team_then_position_and_never_guessed(conn):
    player(conn, "t1", "Zed Qwerty", "NYY", "SS")
    player(conn, "t2", "Zed Qwerty", "WSN", "RP")
    player(conn, "t3", "Zed Qwerty", "WSH", "C")
    conn.execute("update players set approved_duplicate = true where upid in ('t1', 't2', 't3')")
    assert I.resolve(conn, source="x", name="Zed Qwerty", team="NYY")["upid"] == "t1"
    assert I.resolve(conn, source="x", name="Zed Qwerty", team="WSH", position="SP")["upid"] == "t2"   # WSN = WSH, SP ~ RP
    assert I.resolve(conn, source="x", name="Zed Qwerty", position="C")["upid"] == "t3"
    unsure = I.resolve(conn, source="x", name="Zed Qwerty", team="WSH")
    assert unsure["upid"] is None and unsure["candidates"] == ["t1", "t2", "t3"]


# 4, 5
def test_an_unknown_player_is_queued_once_and_never_created(conn):
    before = count(conn, "select count(*) from players")
    first = I.resolve(conn, source="yahoo", name="Nobody Atall", team="SEA", position="OF", yahoo_id="990002")
    again = I.resolve(conn, source="yahoo", name="NOBODY ATALL", team="SEA", position="OF")
    assert first["upid"] is None and again["queue_id"] == first["queue_id"]
    assert conn.execute("select seen_count, external_ids from player_review_queue where id = %s",
                        (first["queue_id"],)).fetchone() == (2, {"yahoo": "990002"})
    assert count(conn, "select count(*) from players") == before


# 6
def test_a_player_already_on_record_cannot_be_created_again(conn):
    player(conn, "t1", "Zed Qwerty", "NYY", "SS", mlb=990003)
    with pytest.raises(RuleError, match="already on record: Zed Qwerty \\(UPID t1"):
        create(conn, name="Zéd Qwerty Jr.")
    with pytest.raises(RuleError, match="UPID t1 already has one of those outside IDs"):
        create(conn, name="Somebody Else", mlb_id=990003)


# 7
def test_the_same_request_sent_twice_makes_one_upid(conn):
    first = create(conn)
    again = create(conn)
    assert first["created"] and not again["created"] and again["upid"] == first["upid"]
    assert count(conn, "select count(*) from players where name = 'Zed Qwerty'") == 1


# 8
def test_two_creates_of_one_name_wait_for_each_other(conn, db_url):
    done = threading.Event()

    def second():
        with psycopg.connect(db_url) as other:
            other.execute("select 1")               # open the outer transaction, so nothing here commits
            try:
                create(other, request_id="req-2")
            finally:
                other.rollback()
                done.set()

    create(conn)                                    # holds the name's lock until this test's transaction ends
    worker = threading.Thread(target=second)
    worker.start()
    assert not done.wait(1.0), "the second create ran while the first was still open"
    conn.rollback()
    assert done.wait(10.0)
    worker.join()


# 9
def test_a_second_player_with_the_same_name_needs_saying_so_and_something_to_tell_them_apart(conn):
    player(conn, "t1", "Zed Qwerty", "NYY", "SS")
    with pytest.raises(RuleError, match="same name, team and position"):
        create(conn, different_player=True)
    with pytest.raises(RuleError, match="needs a team and a position"):
        create(conn, team="", different_player=True)
    made = create(conn, team="SEA", position="SP", different_player=True)
    assert conn.execute("select bool_and(approved_duplicate) from players where upid in ('t1', %s)",
                        (made["upid"],)).fetchone()[0]
    player(conn, "t9", "Other Guy")
    with pytest.raises(RuleError, match="already belongs to UPID"):
        I.add_alias(conn, "t9", "Zed Qwerty", by="WAR")


# 10
def test_an_outside_id_stays_with_the_upid_that_has_it(conn):
    player(conn, "t1", "Zed Qwerty", yahoo="990004")
    player(conn, "t2", "Other Guy")
    with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
        conn.execute("insert into player_external_ids (source, external_id, upid) values ('yahoo', '990004', 't2')")
    I.resolve(conn, source="x", name="Other Guy", mlb_id=990005)
    assert count(conn, "select upid from player_external_ids where source = 'mlb' and external_id = '990005'") == "t2"


def _two_records(conn):
    player(conn, "t1", "Zed Qwerty", "NYY", "SS", mlb=990006)
    player(conn, "t2", "Zedd Qwerty", "NYY", "SS", yahoo="990007")
    conn.execute("""insert into contracts (upid, team_abbr, kind, prospect_type, acquired_via, valid_from)
                    values ('t2', 'WAR', 'prospect', 'PC', 'auction', now())""")
    conn.execute("insert into prospect_status (upid, pa, updated_at) values ('t1', 10, now()), ('t2', 99, now())")
    conn.execute("insert into player_events (id, season, ts, update_type, event, source_file, upid) "
                 "values ('ev-t2', 2027, now(), 'Admin', 'x', 'league_actions', 't2')")


# 11, 13, 14, 15
def test_merge_moves_everything_and_retires_the_other_upid(conn):
    _two_records(conn)
    out = I.merge(conn, "t1", "t2", by="WAR")                          # in either order, the older UPID survives
    assert out["survivor"] == "t1"
    for table, column in I._upid_columns(conn):                       # 14: nothing is left behind anywhere
        if (table, column) not in I.MERGE_LEAVES:
            assert count(conn, f"select count(*) from {table} where {column} = 't2'") == 0, (table, column)
    assert count(conn, "select team_abbr from contracts where upid = 't1' and valid_to is null") == "WAR"
    assert count(conn, "select pa from prospect_status where upid = 't1'") == 10      # the survivor's own row is kept
    assert count(conn, "select upid from player_events where id = 'ev-t2'") == "t1"
    assert count(conn, "select merged_into from players where upid = 't2'") == "t1"
    # 13: the retired UPID and both spellings and both outside IDs now mean the survivor
    assert I._survivor(conn, "t2") == "t1"
    assert I.resolve(conn, source="x", name="Zedd Qwerty")["upid"] == "t1"
    assert I.resolve(conn, source="x", name="whoever", yahoo_id="990007")["upid"] == "t1"
    with pytest.raises(psycopg.errors.RaiseException, match="cannot hold a contract"), conn.transaction():
        conn.execute("""insert into contracts (upid, team_abbr, kind, prospect_type, acquired_via, valid_from)
                        values ('t2', 'WAR', 'prospect', 'PC', 'auction', now())""")
    with pytest.raises(RuleError, match="already merged"):
        I.merge(conn, "t2", "t1", by="WAR")
    # 15: written down, and the record cannot be changed
    assert [r[0] for r in conn.execute("select action from upid_audit where upid in ('t1', 't2') order by id")] \
        == ["merge", "merged_into"]
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"), conn.transaction():
        conn.execute("delete from upid_audit where upid = 't1'")


# 11
def test_a_merge_that_fails_changes_nothing(conn, monkeypatch):
    _two_records(conn)

    def boom(*a, **k):
        raise RuntimeError("fell over part-way")

    monkeypatch.setattr(I, "_learn", boom)
    with pytest.raises(RuntimeError):
        I.merge(conn, "t2", "t1", by="WAR")
    assert count(conn, "select team_abbr from contracts where upid = 't2' and valid_to is null") == "WAR"
    assert count(conn, "select merged_into from players where upid = 't2'") is None
    assert count(conn, "select count(*) from upid_audit where upid in ('t1', 't2')") == 0


# 12
def test_merge_will_not_choose_between_two_open_contracts(conn):
    _two_records(conn)
    conn.execute("""insert into contracts (upid, team_abbr, kind, prospect_type, acquired_via, valid_from)
                    values ('t1', 'WIZ', 'prospect', 'DC', 'auction', now())""")
    with pytest.raises(RuleError, match="both records hold an open contract"):
        I.merge(conn, "t2", "t1", by="WAR")


def test_a_review_item_is_linked_and_its_spelling_and_ids_are_kept(conn):
    player(conn, "t1", "Zed Qwerty")
    item = I.resolve(conn, source="yahoo", name="Zeddy Q", yahoo_id="990008")
    I.decide_review(conn, item["queue_id"], "linked", upid="t1", by="WAR")
    assert I.resolve(conn, source="yahoo", name="Zeddy Q") == {"upid": "t1", "by": "name"}
    assert I.resolve(conn, source="x", name="?", yahoo_id="990008")["upid"] == "t1"
    with pytest.raises(RuleError, match="already closed"):
        I.decide_review(conn, item["queue_id"], "ignored", by="WAR")


# 16 (the report itself; the job that posts it comes with the admin page)
def test_the_integrity_report_names_each_problem(conn):
    base = {k: len(v) for k, v in I.integrity(conn).items()}
    player(conn, "t1", "Zed Qwerty", "NYY", "SS")
    player(conn, "t2", "Zed Qwerty", "NYY", "SS")                     # same name, not approved
    conn.execute("update players set yahoo_id = '990009' where upid in ('t1', 't2')")
    player(conn, "t3", "Twin Name", "SEA", "C")
    player(conn, "t4", "Twin Name", "SEA", "C")                       # approved, but nothing tells them apart
    conn.execute("update players set approved_duplicate = true where upid in ('t3', 't4')")
    conn.execute("insert into players (upid, name) values ('t5', 'No Alias')")
    conn.execute("""insert into player_review_queue (name_raw, name_key, source, first_seen)
                    values ('Old Item', 'old item', 'x', now() - interval '4 days')""")
    found = I.integrity(conn)
    assert {k: len(v) - base[k] for k, v in found.items()} == {
        "shared_outside_ids": 1, "shared_names": 1, "indistinct_duplicates": 1, "no_alias": 1, "review_waiting": 1}
    assert {"source": "yahoo", "external_id": "990009", "upids": ["t1", "t2"]} in found["shared_outside_ids"]


# 17
def test_only_admins_change_the_registry(conn):
    player(conn, "t1", "Zed Qwerty")
    player(conn, "t2", "Zedd Qwerty")
    for attempt in (lambda: create(conn, name="New Guy", by="HAM"),
                    lambda: I.merge(conn, "t2", "t1", by="HAM"),
                    lambda: I.add_alias(conn, "t1", "ZQ", by="HAM"),
                    lambda: I.set_approved_duplicate(conn, "t1", True, by="HAM")):
        with pytest.raises(NotAdmin):
            attempt()


def test_the_older_upid_survives_whichever_holds_the_contract(conn):
    player(conn, "990101", "Zed Qwerty")
    player(conn, "990020", "Zedd Qwerty")
    conn.execute("""insert into contracts (upid, team_abbr, kind, prospect_type, acquired_via, valid_from)
                    values ('990101', 'WAR', 'prospect', 'PC', 'auction', now())""")
    assert I.merge(conn, "990020", "990101", by="WAR")["survivor"] == "990020"      # 20 is older than 101
    assert count(conn, "select upid from contracts where team_abbr = 'WAR' and valid_to is null and upid like '9900%%'") == "990020"


def test_the_admin_page_can_find_a_player_and_see_what_needs_review(conn):
    player(conn, "t1", "Zed Qwérty", "NYY", "SS", yahoo="990010")
    player(conn, "t2", "Zed Qwerty", "NYY", "SS")
    assert [c["upid"] for c in I.search(conn, "zed qwer")] == ["t1", "t2"]
    assert [c["upid"] for c in I.search(conn, "990010")] == ["t1"]
    assert I.record(conn, "t1")["external_ids"] == [{"source": "yahoo", "external_id": "990010"}]
    group = [g for g in I.suspected_duplicates(conn) if [p["upid"] for p in g["players"]] == ["t1", "t2"]]
    assert len(group) == 1 and "zed qwerty" in group[0]["shares"][0]
    item = I.resolve(conn, source="yahoo", name="Zed Qwert", team="NYY", position="SS")      # ambiguous: two share the name? no, a typo
    queued = [q for q in I.review_queue(conn) if q["id"] == item["queue_id"]][0]
    assert {"t1", "t2"} <= {c["upid"] for c in queued["candidates"]}


def test_an_id_map_only_adds_ids_to_players_we_already_have(conn):
    from scripts.db.import_id_map import import_rows
    from scripts.db.seed_upid_registry import seed

    player(conn, "t1", "Zed Qwerty", "NYY", "SS", mlb=990011)
    player(conn, "t2", "Other Guy", "SEA", "C", yahoo="990012")
    rows = [{"PLAYERNAME": "Zéd Qwerty", "TEAM": "NYY", "POS": "SS", "MLBID": "990011", "YAHOOID": "990013", "IDFANGRAPHS": "fg1", "BREFID": ""},
            {"PLAYERNAME": "Other Guy", "TEAM": "SEA", "POS": "C", "MLBID": "990014", "YAHOOID": "990099", "IDFANGRAPHS": "", "BREFID": ""},
            {"PLAYERNAME": "Total Stranger", "TEAM": "SEA", "POS": "C", "MLBID": "990015", "YAHOOID": "", "IDFANGRAPHS": "", "BREFID": ""}]
    player(conn, "t3", "Minor Leaguer", "SEA", "OF", fangraphs="sa990016")
    player(conn, "t4", "Common Name", "SEA", "OF")
    rows += [{"PLAYERNAME": "Minor Leaguer", "TEAM": "SEA", "POS": "OF", "MLBID": "", "YAHOOID": "", "IDFANGRAPHS": "99017", "BREFID": ""},
             {"PLAYERNAME": "Common Name", "TEAM": "BOS", "POS": "OF", "MLBID": "990018", "YAHOOID": "", "IDFANGRAPHS": "", "BREFID": ""}]
    before = count(conn, "select count(*) from players")
    counts, conflicts = import_rows(conn, rows, apply=True)
    assert count(conn, "select count(*) from player_external_ids where upid = 't3' and source = 'fangraphs'") == 2   # debut: both IDs are his
    assert counts["same name, different team: left alone"] == 1 and count(conn, "select count(*) from player_external_ids where upid = 't4'") == 0
    assert counts["ids added"] == 3 and counts["not one of our players, or not sure which"] == 1
    assert len(conflicts) == 1 and "we hold yahoo 990012, the map says 990099" in conflicts[0]
    assert count(conn, "select count(*) from player_external_ids where upid = 't1'") == 3
    assert count(conn, "select count(*) from player_external_ids where upid = 't2'") == 1      # left alone
    assert count(conn, "select count(*) from players") == before and count(conn, "select count(*) from player_review_queue where name_raw = 'Total Stranger'") == 0
    again, _ = import_rows(conn, rows, apply=True)
    assert again["ids added"] == 0                                    # a second run has nothing left to add
    assert seed(conn, {"by_upid": {"t1": {"approved_dupes": "TRUE"}, "t2": {"approved_dupes": "FALSE"}}}) == 1
    assert seed(conn, {"by_upid": {"t1": {"approved_dupes": "TRUE"}}}) == 0
