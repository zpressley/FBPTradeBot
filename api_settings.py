from __future__ import annotations

import base64
import binascii
import json
import os
import re
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel

import fbp_db
from team_utils import load_managers_config, normalize_team_abbr


router = APIRouter(prefix="/api/settings", tags=["settings"])

API_KEY = os.getenv("BOT_API_KEY", "")
TEAM_COLORS_PATH = "data/team_colors.json"
SITE_THEME_PATH = "data/site_theme.json"
VALID_THEMES = {
    "pennant", "pennant-dark",
    # Throwback looks by season (fbp-hub js/main.js THROWBACK_THEMES)
    "2019", "2020", "2021", "2021-23", "2022", "2024", "2024-hb", "2023-26", "2026",
    "red-gold", "diamond-dusk", "turf-green", "ballpark-cream", "steel-cyan",
}

# With FBP_SETTINGS_DB on, a save is one row in team_settings (migration 0015) and the website
# reads it straight back: no file, no git commit. With it off, colours and theme keep the JSON
# path below, and the logo and the read routes answer 503.

# Logos arrive from the hub already scaled to a 256px square, as a data URL.
MAX_LOGO_BYTES = 300 * 1024
_LOGO_DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/]+={0,2})$")
_LOGO_MAGIC = {
    "png": lambda b: b.startswith(b"\x89PNG\r\n\x1a\n"),
    "jpeg": lambda b: b.startswith(b"\xff\xd8\xff"),
    "webp": lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP",
}

_commit_fn = None


def set_settings_commit_fn(fn) -> None:
    """Inject health.py's commit queue function (best-effort)."""

    global _commit_fn
    _commit_fn = fn


def verify_key(x_api_key: Optional[str] = Header(None)) -> bool:
    if API_KEY and x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid API key")
    return True


def require_manager_team(x_manager_team: Optional[str] = Header(None)) -> str:
    if not x_manager_team:
        raise HTTPException(status_code=401, detail="Missing X-Manager-Team")

    team = normalize_team_abbr(str(x_manager_team).strip())
    if not team:
        raise HTTPException(status_code=401, detail="Missing X-Manager-Team")

    cfg = load_managers_config()
    teams = cfg.get("teams") if isinstance(cfg.get("teams"), dict) else {}
    if team not in teams:
        raise HTTPException(status_code=400, detail=f"Unknown team: {team}")

    return team


_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _validate_hex_required(value: str, field: str) -> str:
    raw = str(value or "").strip()
    if not _HEX_COLOR_RE.match(raw):
        raise HTTPException(status_code=400, detail=f"Invalid {field} (expected #RRGGBB)")
    return raw.upper()


def _validate_hex_optional(value: Optional[str], field: str) -> Optional[str]:
    if value is None:
        return None

    raw = str(value).strip()
    if raw == "":
        return None

    if not _HEX_COLOR_RE.match(raw):
        raise HTTPException(status_code=400, detail=f"Invalid {field} (expected #RRGGBB or null)")

    return raw.upper()


def _load_json(path: str, default):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")


def _validate_logo(value: Optional[str]):
    """(bytes, mime) for a PNG, JPEG or WebP data URL of at most 300 KB; (None, None) to remove the logo."""
    if value is None or str(value).strip() == "":
        return None, None

    raw = str(value).strip()
    if len(raw) > MAX_LOGO_BYTES * 2:
        raise HTTPException(status_code=413, detail="Logo is too large (300 KB max)")

    match = _LOGO_DATA_URL_RE.match(raw)
    if not match:
        raise HTTPException(status_code=400, detail="Invalid image (expected a PNG, JPEG or WebP data URL)")

    kind, encoded = match.group(1), match.group(2)
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="Invalid image (bad base64)")

    if len(decoded) > MAX_LOGO_BYTES:
        raise HTTPException(status_code=413, detail="Logo is too large (300 KB max)")
    if not _LOGO_MAGIC[kind](decoded):
        raise HTTPException(status_code=400, detail=f"Invalid image (not a {kind.upper()} file)")

    return decoded, f"image/{kind}"


def _require_settings_db() -> None:
    if not fbp_db.settings_enabled():
        raise HTTPException(status_code=503, detail="Team settings are not in the database yet")


class TeamLogoPayload(BaseModel):
    image: Optional[str] = None


@router.get("/teams")
def get_team_settings():
    """Every team's colours, theme and logo version. Public: this is what every page is painted with."""
    _require_settings_db()
    from league import team_settings

    with fbp_db.connection() as conn:
        return team_settings.all_teams(conn)


@router.get("/team-logo/{team}")
def get_team_logo(team: str):
    """The logo image. The hub adds ?v=<logo_version>, so a given URL never changes and can be cached hard."""
    _require_settings_db()
    from league import team_settings

    with fbp_db.connection() as conn:
        found = team_settings.get_logo(conn, team.strip().upper())
    if not found:
        raise HTTPException(status_code=404, detail="No logo")
    return Response(content=found[0], media_type=found[1],
                    headers={"Cache-Control": "public, max-age=31536000, immutable"})


@router.post("/team-logo")
def set_team_logo(
    payload: TeamLogoPayload,
    _: bool = Depends(verify_key),
    manager_team: str = Depends(require_manager_team),
):
    _require_settings_db()
    image, mime = _validate_logo(payload.image)
    from league import team_settings

    with fbp_db.connection() as conn:
        version = team_settings.set_logo(conn, manager_team, image, mime)
    return {"success": True, "team": manager_team, "logo_version": version}


class TeamColorsPayload(BaseModel):
    primary: str
    secondary: str
    accent1: Optional[str] = None
    accent2: Optional[str] = None
    accent3: Optional[str] = None


class SiteThemePayload(BaseModel):
    theme: str


@router.post("/team-colors")
def set_team_colors(
    payload: TeamColorsPayload,
    _: bool = Depends(verify_key),
    manager_team: str = Depends(require_manager_team),
):
    colors = {
        "primary": _validate_hex_required(payload.primary, "primary"),
        "secondary": _validate_hex_required(payload.secondary, "secondary"),
        "accent1": _validate_hex_optional(payload.accent1, "accent1"),
        "accent2": _validate_hex_optional(payload.accent2, "accent2"),
        "accent3": _validate_hex_optional(payload.accent3, "accent3"),
    }

    if fbp_db.settings_enabled():
        from league import team_settings

        with fbp_db.connection() as conn:
            team_settings.set_colors(conn, manager_team, colors)
        return {"success": True, "team": manager_team, "colors": colors}

    # Load original data for rollback
    original_data = _load_json(TEAM_COLORS_PATH, {}) or {}
    if not isinstance(original_data, dict):
        original_data = {}
    
    # Make a copy and update it
    data = dict(original_data)
    data[manager_team] = colors
    
    # Save changes
    _save_json(TEAM_COLORS_PATH, data)
    print(f"💾 Saved team colors for {manager_team}")

    # CRITICAL: Commit to git (not optional!)
    try:
        if _commit_fn is None:
            # Rollback and fail
            _save_json(TEAM_COLORS_PATH, original_data)
            print("❌ Git commit system not initialized, rolled back")
            raise HTTPException(
                status_code=500,
                detail="Git commit system not initialized. Team colors NOT saved. Please contact admin."
            )
        
        _commit_fn([TEAM_COLORS_PATH], f"Team colors: {manager_team}")
        print(f"✅ Team colors committed to git for {manager_team}")
        
    except HTTPException:
        raise  # Re-raise formatted errors
    except Exception as exc:
        # Rollback on failure
        print(f"❌ Git commit failed: {exc}")
        print("🔄 Rolling back team colors...")
        _save_json(TEAM_COLORS_PATH, original_data)
        print("✅ Rollback complete")
        
        raise HTTPException(
            status_code=500,
            detail=f"Failed to save team colors: {exc}. Changes NOT saved. Please try again."
        )

    return {"success": True, "team": manager_team, "colors": colors}


@router.post("/site-theme")
def set_site_theme(
    payload: SiteThemePayload,
    _: bool = Depends(verify_key),
    manager_team: str = Depends(require_manager_team),
):
    theme = str(payload.theme or "").strip()
    if theme not in VALID_THEMES:
        raise HTTPException(status_code=400, detail=f"Invalid theme (expected one of {sorted(VALID_THEMES)})")

    if fbp_db.settings_enabled():
        from league import team_settings

        with fbp_db.connection() as conn:
            team_settings.set_theme(conn, manager_team, theme)
        return {"success": True, "team": manager_team, "theme": theme}

    # Load original data for rollback
    original_data = _load_json(SITE_THEME_PATH, {}) or {}
    if not isinstance(original_data, dict):
        original_data = {}

    # Make a copy and update it
    data = dict(original_data)
    data[manager_team] = theme

    # Save changes
    _save_json(SITE_THEME_PATH, data)
    print(f"💾 Saved site theme for {manager_team}: {theme}")

    # CRITICAL: Commit to git (not optional!)
    try:
        if _commit_fn is None:
            # Rollback and fail
            _save_json(SITE_THEME_PATH, original_data)
            print("❌ Git commit system not initialized, rolled back")
            raise HTTPException(
                status_code=500,
                detail="Git commit system not initialized. Theme NOT saved. Please contact admin."
            )

        _commit_fn([SITE_THEME_PATH], f"Site theme: {manager_team} -> {theme}")
        print(f"✅ Site theme committed to git for {manager_team}")

    except HTTPException:
        raise  # Re-raise formatted errors
    except Exception as exc:
        # Rollback on failure
        print(f"❌ Git commit failed: {exc}")
        print("🔄 Rolling back site theme...")
        _save_json(SITE_THEME_PATH, original_data)
        print("✅ Rollback complete")

        raise HTTPException(
            status_code=500,
            detail=f"Failed to save site theme: {exc}. Changes NOT saved. Please try again."
        )

    return {"success": True, "team": manager_team, "theme": theme}
