-- 0015_team_settings.sql
-- Team colours, website theme and logo move out of git (Zach, 2026-12-10).
--
-- Today a manager's save rewrites data/team_colors.json or data/site_theme.json, commits it,
-- and the website waits for a sync and a rebuild. Here a save is one row write and the
-- website reads it straight back (api_settings.py, behind FBP_SETTINGS_DB).
--
-- One row per team. A team may have a theme or a logo before it has picked colours, so the
-- colours are nullable, but primary and secondary come as a pair. Seeded from the two JSON
-- files by scripts/db/seed_team_settings.py when the flag is switched on.

create table team_settings (
  team_abbr       text primary key references teams,
  primary_color   text check (primary_color   ~ '^#[0-9A-F]{6}$'),
  secondary_color text check (secondary_color ~ '^#[0-9A-F]{6}$'),
  accent1         text check (accent1 ~ '^#[0-9A-F]{6}$'),
  accent2         text check (accent2 ~ '^#[0-9A-F]{6}$'),
  accent3         text check (accent3 ~ '^#[0-9A-F]{6}$'),
  site_theme      text,
  logo            bytea,
  logo_mime       text check (logo_mime in ('image/png', 'image/jpeg', 'image/webp')),
  logo_updated_at timestamptz,
  updated_at      timestamptz not null default now(),
  check ((primary_color is null) = (secondary_color is null)),
  check ((logo is null) = (logo_mime is null)),
  check (logo is null or octet_length(logo) <= 307200)      -- 300 KB
);
