"""Read-only: does each player's mlb_id point at the same person in MLB's records?

Compares name and birth date for every record in data/combined_players.json that has
an mlb_id, and prints the ones that disagree, owned players first.
"""
import json
import unicodedata

import requests


def norm(name):
    plain = "".join(c for c in unicodedata.normalize("NFD", name or "") if unicodedata.category(c) != "Mn")
    plain = plain.lower().replace(".", "").replace(",", "").replace("-", " ")
    for extra in (" (batter)", " (pitcher)", " jr", " sr", " iii", " ii"):
        plain = plain.replace(extra, "")
    return " ".join(plain.split())


players = [p for p in json.load(open("data/combined_players.json")) if p.get("mlb_id")]
ids = sorted({int(p["mlb_id"]) for p in players})
people = {}
for i in range(0, len(ids), 200):
    r = requests.get("https://statsapi.mlb.com/api/v1/people",
                     params={"personIds": ",".join(map(str, ids[i:i + 200]))}, timeout=60)
    r.raise_for_status()
    people.update({x["id"]: x for x in r.json().get("people", [])})

rows = []
for p in players:
    m = people.get(int(p["mlb_id"]))
    if m is None:
        rows.append((p, "MLB has no person with this id", ""))
        continue
    ours, theirs = norm(p.get("name")), norm(m.get("fullName"))
    names = {theirs, norm(m.get("useName", "") + " " + m.get("lastName", "")),
             norm(m.get("firstName", "") + " " + m.get("lastName", "")), norm(m.get("nameFirstLast"))}
    last_ok = ours.split()[-1:] == theirs.split()[-1:]
    birth = p.get("birth_date")
    birth_bad = bool(birth and m.get("birthDate") and birth != m["birthDate"])
    if ours in names and not birth_bad:
        continue
    why = "different name" if not last_ok else ("birth date differs" if birth_bad else "first name differs")
    rows.append((p, why, f"MLB: {m.get('fullName')}, born {m.get('birthDate')}, {m.get('primaryPosition', {}).get('abbreviation')}"))

order = {"different name": 0, "MLB has no person with this id": 1, "birth date differs": 2, "first name differs": 3}
rows.sort(key=lambda r: (not r[0].get("FBP_Team"), order[r[1]], r[0].get("name") or ""))
print(f"checked {len(players)} records with an mlb_id; {len(rows)} disagree")
for p, why, theirs in rows:
    print(f"{(p.get('FBP_Team') or 'FA'):4} upid {str(p.get('upid')):>5} {p.get('name'):28} mlb_id {p['mlb_id']:<7} "
          f"born {p.get('birth_date')} | {why} | {theirs}")

# For a record that points at a different person, show who MLB has under our name.
print("\n== who MLB lists under the names that pointed at someone else ==")
for p, why, _ in rows:
    if why != "different name" or norm(p["name"]).split()[-1][:4] == norm(people[int(p["mlb_id"])]["fullName"]).split()[-1][:4]:
        continue
    try:
        r = requests.get("https://statsapi.mlb.com/api/v1/people/search",
                         params={"names": p["name"], "sportIds": "1,11,12,13,14,16,17", "active": "true"}, timeout=60)
        found = r.json().get("people", []) if r.ok else []
    except requests.RequestException as exc:
        found = []
        print(f"  search failed for {p['name']}: {exc}")
    hits = "; ".join(f"{x.get('fullName')} id {x.get('id')} born {x.get('birthDate')} {x.get('primaryPosition', {}).get('abbreviation')}"
                     for x in found) or "nobody"
    print(f"  upid {p.get('upid')} {p['name']}: {hits}")
