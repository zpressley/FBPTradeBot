"""Team colours, website theme and logo in Postgres (migration 0015).

Plain reads and single-row writes; nothing here is a league rule. `api_settings.py` validates the
input and calls these when FBP_SETTINGS_DB is on.
"""

import json
from pathlib import Path

from psycopg.rows import dict_row

COLOR_KEYS = ("primary", "secondary", "accent1", "accent2", "accent3")


def all_teams(conn):
    """{abbr: {primary, secondary, accent1..3, site_theme, logo_version}} for every active team,
    including teams that have saved nothing yet (all nulls)."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("""select t.abbr, s.primary_color, s.secondary_color, s.accent1, s.accent2, s.accent3,
                              s.site_theme, s.logo_updated_at
                         from teams t left join team_settings s on s.team_abbr = t.abbr
                        where t.active order by t.abbr""")
        rows = cur.fetchall()
    return {r["abbr"]: {"primary": r["primary_color"], "secondary": r["secondary_color"],
                        "accent1": r["accent1"], "accent2": r["accent2"], "accent3": r["accent3"],
                        "site_theme": r["site_theme"],
                        "logo_version": r["logo_updated_at"].isoformat() if r["logo_updated_at"] else None}
            for r in rows}


def set_colors(conn, team, colors):
    conn.execute("""insert into team_settings (team_abbr, primary_color, secondary_color, accent1, accent2, accent3)
                    values (%s, %s, %s, %s, %s, %s)
                    on conflict (team_abbr) do update
                      set primary_color = excluded.primary_color, secondary_color = excluded.secondary_color,
                          accent1 = excluded.accent1, accent2 = excluded.accent2, accent3 = excluded.accent3,
                          updated_at = now()""", (team, *(colors[k] for k in COLOR_KEYS)))


def set_theme(conn, team, theme):
    conn.execute("""insert into team_settings (team_abbr, site_theme) values (%s, %s)
                    on conflict (team_abbr) do update set site_theme = excluded.site_theme, updated_at = now()""",
                 (team, theme))


def set_logo(conn, team, image, mime):
    """Store a logo, or remove it when `image` is None. Returns the new logo_version (or None)."""
    row = conn.execute("""insert into team_settings (team_abbr, logo, logo_mime, logo_updated_at)
                          values (%s, %s, %s, case when %s then now() end)
                          on conflict (team_abbr) do update
                            set logo = excluded.logo, logo_mime = excluded.logo_mime,
                                logo_updated_at = excluded.logo_updated_at, updated_at = now()
                          returning logo_updated_at""", (team, image, mime, image is not None)).fetchone()
    return row[0].isoformat() if row[0] else None


def get_logo(conn, team):
    """(bytes, mime) or None."""
    row = conn.execute("select logo, logo_mime from team_settings where team_abbr = %s and logo is not null",
                       (team,)).fetchone()
    return (bytes(row[0]), row[1]) if row else None


def seed_from_json(conn, repo_root):
    """Copy data/team_colors.json and data/site_theme.json into team_settings, overwriting colours and
    themes (the JSON files are the truth until the flag is switched on). Logos are left alone."""
    root = Path(repo_root)
    colors = json.loads((root / "data" / "team_colors.json").read_text(encoding="utf-8"))
    themes = json.loads((root / "data" / "site_theme.json").read_text(encoding="utf-8"))
    known = {r[0] for r in conn.execute("select abbr from teams").fetchall()}
    done = {"colors": 0, "themes": 0, "skipped": sorted((set(colors) | set(themes)) - known)}
    for team, c in colors.items():
        if team in known and c.get("primary") and c.get("secondary"):
            set_colors(conn, team, {k: (c.get(k) or None) and c[k].upper() for k in COLOR_KEYS})
            done["colors"] += 1
    for team, theme in themes.items():
        if team in known and theme:
            set_theme(conn, team, theme)
            done["themes"] += 1
    return done
