"""League rules change only through a second admin, and loudly (migration 0014; Zach, 2026-11-28
and 2026-12-07). Needs the local Postgres via DATABASE_URL; every test rolls back.
"""

import psycopg
import pytest

from league import actions as A
from league.actions import NotAdmin, RuleError
from tests.league.test_actions import S, utc

NOW = utc(2027, 5, 11)
SP_MAX = ("roster_limits", "sp_max", {"season": S})


def sp_max(conn):
    return conn.execute("select sp_max from roster_limits where season = %s", (S,)).fetchone()[0]


def notices(conn):
    cur = conn.execute("select team_abbr, payload from notifications where kind = 'rule_change' order by team_abbr")
    return cur.fetchall()


def propose(conn, new=7, by="WAR", reason="Fewer starters, more relievers"):
    return A.propose_rule_change(conn, *SP_MAX, new, reason, proposed_by=by, now=NOW)["id"]


# ------------------------------------------------------------ the listing

def test_the_admin_page_lists_every_rule_with_its_value(conn):
    rules = {(r["table"], r["column"], tuple(r["key"].values())): r for r in A.list_rules(conn, S)}
    assert rules[("roster_limits", "sp_max", (S,))]["value"] == 8
    assert rules[("roster_limits", "sp_max", (S,))]["label"] == f"SP maximum, {S}"
    assert rules[("wb_prices", "amount", (S, "debut_fee"))]["value"] == 5
    assert rules[("contract_tiers", "keeper_cost", ("VC-1",))]["label"] == "VC-1 keeper cost"
    assert ("contract_tiers", "il_discount", ("TC-R",)) not in rules           # no IL discount on that tier: not a rule
    assert {r["group"] for r in rules.values()} >= {"Roster limits", "Prices", "Installments", "Keeper contracts"}


# -------------------------------------------------------- the second admin

def test_a_rule_changes_only_when_a_second_admin_approves(conn):
    cid = propose(conn)
    assert sp_max(conn) == 8 and notices(conn) == []                           # proposing changes nothing
    assert [c["id"] for c in A.rule_changes(conn, status="proposed")] == [cid]

    with pytest.raises(RuleError, match="needs a second admin"):
        A.decide_rule_change(conn, cid, True, decided_by="WAR", now=NOW)
    assert sp_max(conn) == 8

    out = A.decide_rule_change(conn, cid, True, decided_by="WIZ", now=NOW)
    assert sp_max(conn) == 7
    assert out["message"].startswith(f"Rule change: SP maximum, {S} is now 7 (was 8).")
    with pytest.raises(RuleError, match="already approved"):
        A.decide_rule_change(conn, cid, True, decided_by="SAD", now=NOW)


def test_the_database_refuses_an_approval_by_the_proposer(conn):
    cid = propose(conn)
    with pytest.raises(psycopg.errors.CheckViolation, match="rule_changes_second_admin"):
        with conn.transaction():
            conn.execute("""update rule_changes set status = 'approved', decided_by = 'WAR', decided_at = now()
                             where id = %s""", (cid,))


def test_only_admins_propose_and_decide(conn):
    with pytest.raises(NotAdmin):
        propose(conn, by="HAM")
    cid = propose(conn)
    with pytest.raises(NotAdmin):
        A.decide_rule_change(conn, cid, True, decided_by="HAM", now=NOW)


def test_the_proposer_can_withdraw_and_propose_again(conn):
    cid = propose(conn)
    with pytest.raises(RuleError, match="already an open proposal"):
        propose(conn, new=6, by="WIZ")
    A.decide_rule_change(conn, cid, False, decided_by="WAR", now=NOW)
    assert sp_max(conn) == 8 and notices(conn) == []
    propose(conn, new=6, by="WIZ")


def test_a_proposal_has_to_be_a_real_change_with_a_reason(conn):
    with pytest.raises(RuleError, match="needs a reason"):
        propose(conn, reason="  ")
    with pytest.raises(RuleError, match="already the value"):
        propose(conn, new=8)
    with pytest.raises(RuleError, match="whole number"):
        propose(conn, new=7.5)
    with pytest.raises(RuleError, match="whole number"):
        propose(conn, new=-1)
    with pytest.raises(RuleError, match="not a rule that can be changed"):
        A.propose_rule_change(conn, "teams", "role", {"abbr": "HAM"}, 1, "x", proposed_by="WAR", now=NOW)
    with pytest.raises(RuleError, match="not a rule that can be changed"):
        A.propose_rule_change(conn, "roster_limits", "season", {"season": S}, 2028, "x", proposed_by="WAR", now=NOW)
    with pytest.raises(RuleError, match="no such rule"):
        A.propose_rule_change(conn, "wb_prices", "amount", {"season": S, "item": "nope"}, 1, "x", proposed_by="WAR", now=NOW)
    # innings is the one rule that is not a whole number
    A.propose_rule_change(conn, "prospect_limits", "ip", {"season": S}, 45.5, "x", proposed_by="WAR", now=NOW)


# ------------------------------------------------------------------- loud

def test_an_approved_change_tells_every_team_and_shows_for_the_banner(conn):
    cid = propose(conn)
    A.decide_rule_change(conn, cid, True, decided_by="WIZ", now=NOW)
    sent = notices(conn)
    active = [r[0] for r in conn.execute("select abbr from teams where active order by abbr").fetchall()]
    assert [t for t, _ in sent] == active and len(active) == 12
    assert sent[0][1] == {"rule_change_id": cid, "label": f"SP maximum, {S}", "old_value": 8, "new_value": 7,
                          "reason": "Fewer starters, more relievers"}

    week = A.rule_changes(conn, status="approved", since=utc(2027, 5, 4))
    assert [(c["label"], c["old_value"], c["new_value"], c["proposed_by"], c["decided_by"]) for c in week] == \
        [(f"SP maximum, {S}", 8, 7, "WAR", "WIZ")]
    assert A.rule_changes(conn, status="approved", since=utc(2027, 5, 12)) == []    # a week later it is gone


# ------------------------------------------------------- no quiet edits

@pytest.mark.parametrize("statement", [
    "update roster_limits set sp_max = 9 where season = 2027",
    "update wb_prices set amount = 1 where season = 2027 and item = 'rat'",
    "delete from wb_prices where season = 2027 and item = 'rat'",
    "update contract_tiers set keeper_cost = 1 where tier = 'FC-2'",
    "update wb_installments set amount = 999 where season = 2027",
    "update prospect_limits set pa = 1 where season = 2027",
])
def test_a_rules_table_cannot_be_edited_directly(conn, statement):
    with pytest.raises(psycopg.errors.RaiseException, match="change only through an approved rule change"):
        with conn.transaction():
            conn.execute(statement)


def test_the_approval_does_not_leave_the_door_open(conn):
    A.decide_rule_change(conn, propose(conn), True, decided_by="WIZ", now=NOW)
    with pytest.raises(psycopg.errors.RaiseException, match="approved rule change"):
        with conn.transaction():
            conn.execute("update roster_limits set sp_max = 9 where season = 2027")


def test_a_stale_proposal_is_not_applied(conn):
    """Two proposals can't be open on one rule, but a migration can correct a value under an open one."""
    cid = propose(conn)
    conn.execute("set local fbp.rule_change = 'on'")
    conn.execute("update roster_limits set sp_max = 9 where season = 2027")
    conn.execute("set local fbp.rule_change = 'off'")
    with pytest.raises(RuleError, match="is 9 now, not the 8"):
        A.decide_rule_change(conn, cid, True, decided_by="WIZ", now=NOW)


def test_lowering_a_roster_limit_in_season_starts_the_clock_for_teams_now_over_it(conn):
    from tests.league.test_roster_legality import DUE, open_rows, roster

    A.open_window(conn, S, "SEASON", utc(2027, 3, 25), utc(2027, 9, 14), "WAR")
    roster(conn, "HAM")                                                        # 8 SP: legal at 8
    A.decide_rule_change(conn, propose(conn), True, decided_by="WIZ", now=NOW)   # SP maximum 8 -> 7
    assert open_rows(conn, "HAM") == [("sp_max", 1, DUE)]
    kinds = [r[0] for r in conn.execute("select kind from notifications where team_abbr = 'HAM' order by id").fetchall()]
    assert kinds == ["rule_change", "roster_illegal"]
