"""Mentar pilot web app — minimal Flask, 4 views, localhost-only.

Spec: docs/design/W6.3_pilot_interface.md; SPEC §23.
Views: / (learner question) · /frozen (child-facing handoff during escalation) ·
       /parent (log + escalation ack; typed-URL only, never auto-navigated) ·
       /parent/ack (POST, requires a typed confirm word).

Run:
    MENTAR_LLM_BASE_URL=http://localhost:11434/v1 \
    MENTAR_LLM_MODEL=gemma2:9b \
    python3 -m mentar.web.app

Config via environment (never commit values):
    MENTAR_LLM_BASE_URL   LLM proxy base URL        (default: http://localhost:11434/v1)
    MENTAR_LLM_API_KEY    Bearer token              (default: no-key)
    MENTAR_LLM_MODEL      Model name                (default: gemma2:9b)
    MENTAR_DB_PATH        SQLite path               (default: mentar_pilot.db)
    MENTAR_PROMPT_DIR     prompts/ directory        (default: auto-detected from repo root)
    MENTAR_CURRICULUM     Curriculum YAML           (default: auto-detected pilot fractions.md)
    MENTAR_SESSION_ITEMS  R11 micro-session length  (default: 10 completed items; 0 = uncapped)
    SECRET_KEY            Flask session secret      (default: generated per install and
                        persisted under the data dir -- never a shared public key)
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from flask import (
    Flask,
    Response,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from markupsafe import escape

from mentar import parent_pin
from mentar.db.adapter import _DbStoreAdapter
from mentar.db.store import LearnerStore, checkpoint_of
from mentar.dialogue.controller import (
    RECHECK_PROMPT,
    STOP_WORDS,
    FSMState,
    SessionController,
    alert_while_frozen,
    needs_screening,
)
from mentar.dialogue.persistence import append_escalation_fallback
from mentar.engine.arithmetic_steps import render_steps_grid_lines
from mentar.engine.curriculum import (
    derive_subject_key,
    load_curriculum,
    load_template_meta,
    load_template_subject,
)
from mentar.engine.fringe import DEFAULT_MASTERY_THRESHOLD, is_mastered
from mentar.engine.item_sources import build_registry
from mentar.engine.itembank import load_item_bank
from mentar.engine.itemgen import CompositeItemSource, ItemGenerator
from mentar.engine.naplan_reading import runtime_problems
from mentar.inference import (
    load_inference_config,
    make_llm_call,
    resolve_http_endpoint,
    upsert_dotenv_value,
    write_inference_config,
)
from mentar.naplan.constants import DOMAINS as EXAM_DOMAINS
from mentar.naplan.constants import YEARS as EXAM_YEARS
from mentar.paths import bundle_root, config_path, data_dir, db_path, session_key_path
from mentar.tools.validate_template import validate_or_raise
from mentar.web import speech
from mentar.web.answer_modes import mode_for
from mentar.web.naplan_routes import Hooks as NaplanHooks
from mentar.web.naplan_routes import create_blueprint as create_naplan_blueprint
from mentar.web.naplan_routes import pause_open_exams

app = Flask(__name__, template_folder="templates")
# Nothing here is uploaded; the longest thing a page posts is a piece of writing (8,000
# characters). Refuse anything far bigger before it is read into memory.
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024


def _resolve_session_key(path=None) -> str:
    """The Flask session signing key: the SECRET_KEY environment variable when it
    is set, otherwise a per-install key generated on first run and persisted in a
    0600 file under the data dir (paths.session_key_path()).

    The default used to be a public string committed to the repo, so every
    install -- the packaged binaries included -- signed sessions with a key
    anyone could read from the source: on a LAN bind (`serve --lan`) that let
    any visitor forge a session cookie for any learner. A key generated per
    install closes that; persisting it (instead of re-rolling per process)
    keeps existing session cookies valid across restarts. The file is never
    logged or echoed -- only ever read and written by this function.

    ``path`` exists for tests only: it redirects the key file so a test never
    writes into a checkout's real data dir. Production calls it bare.
    """
    override = os.environ.get("SECRET_KEY")
    if override:
        return override
    key_path = Path(path) if path is not None else session_key_path()
    if key_path.exists():
        key = key_path.read_text(encoding="utf-8").strip()
        if key:
            return key
    key = secrets.token_hex(32)
    # Write the key in one temp-rename step: a plain write_text leaves a
    # 0644 window before the chmod, and this file is the one whose 0600
    # mode is the whole point.
    key_path.parent.mkdir(parents=True, exist_ok=True)
    # A per-process tmp name: a crashed run must not leave a stale
    # session_key.tmp behind that the next first-run then fails to overwrite.
    tmp = key_path.with_name(f".{key_path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        os.chmod(tmp, 0o600)
        f.write(key + "\n")
    os.replace(tmp, key_path)
    try:
        os.chmod(key_path, 0o600)
    except OSError:  # pragma: no cover - filesystem may not support POSIX modes
        pass
    return key


app.secret_key = _resolve_session_key()

# Turnstone 394: the session cookie is SameSite=Lax -- a hostile page that
# opens Mentar in a subframe or via a cross-site navigation never carries the
# cookie, so cross-site requests cannot ride the family's session even before
# the Host/Origin guards kick in. (It was unset: Flask ships no SameSite.)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
# The cookie is what ties a browser to its learner row. A cookie with no expiry goes when
# the browser closes, and the child's progress seems to go with it.
app.permanent_session_lifetime = timedelta(days=365)
# Send the cookie only when it changes (or on the home page, to renew it): re-sending it
# with every reply lets a slow request undo a subject chosen in another tab.
app.config["SESSION_REFRESH_EACH_REQUEST"] = False


@app.after_request
def _keep_the_learner_cookie(response):
    if "learner_uuid" in session and not session.permanent:
        session.permanent = True
    if request.endpoint == "index":
        session.modified = True
    return response

# ── Config ────────────────────────────────────────────────────────────────────

# Read-only shipped assets vs writable family state — the same directory from a
# source checkout, deliberately different inside a packaged binary (paths.py).
_REPO = bundle_root()
_DATA = data_dir()

LLM_BASE_URL = os.environ.get("MENTAR_LLM_BASE_URL", "http://localhost:11434/v1")
LLM_CRED     = os.environ.get("MENTAR_LLM_API_KEY") or "no-key"
LLM_MODEL    = os.environ.get("MENTAR_LLM_MODEL", "gemma2:9b")
DB_PATH      = os.environ.get("MENTAR_DB_PATH", str(db_path()))
PROMPT_DIR   = Path(os.environ.get("MENTAR_PROMPT_DIR", str(_REPO / "prompts")))
SCAFFOLD_DIR = Path(os.environ.get(
    "MENTAR_SCAFFOLD_DIR", str(_REPO / "curriculum" / "visual_scaffolds"),
))
CURRICULUM_PATH = Path(os.environ.get(
    "MENTAR_CURRICULUM",
    str(_REPO / "curriculum" / "templates" / "_pilot" / "fractions.md"),
))
# R11 micro-sessions: end each web session warmly after this many completed items
# (bite-sized by default; set 0 to disable the cap).
SESSION_ITEMS = int(os.environ.get("MENTAR_SESSION_ITEMS", "10") or 0)
ITEMBANK_PATH = Path(os.environ.get(
    "MENTAR_ITEMBANK",
    str(_REPO / "curriculum" / "itembank" / "pilot_fractions.jsonl"),
))

# ── Subjects (R3.1: auto-discovered, not hand-registered) ───────────────────────
# Each subject = a curriculum template + its checkable-item source. The catalog is
# DERIVED by scanning curriculum/templates/**/*.md and reading each template's own
# front matter (label/icon/description/item_source) -- adding a year/subject is
# "drop a .md file in", not a code change here. Generators are code (can't live in
# YAML), so a template names its item source BY NAME (item_source:) and
# engine/item_sources.py's registry resolves the name -> actual generators/bank.
_TEMPLATES_DIR = _REPO / "curriculum" / "templates"
_ITEM_SOURCE_REGISTRY = build_registry(ITEMBANK_PATH)

# R8 (dormant as of R10): content-download for REMOTE packs -- content genuinely
# NOT in this repo. ONE pinned, hardcoded source, never user-supplied. Every
# authored pack now ships in-repo and is toggled locally instead (see R10 below),
# so packs.json is empty today; this machinery stays for a real future need
# (community packs, or a library too large to ship by default). A remote pack, if
# ever added, is fetched into curriculum/templates/<dir>/ (checksum-verified first).
_PACKS_BASE_URL = "https://raw.githubusercontent.com/avps82/mentar/main"
_PACKS_MANIFEST_PATH = _REPO / "curriculum" / "packs.json"

# R10: per-install curriculum enable/disable. A gitignored JSON file holds the
# set of subject keys a family has turned ON -- so every in-repo pack ships
# discoverable (no download step for content already on disk) but only what a
# parent picked is loaded. Disabled packs are simply skipped during startup
# discovery, so a toggle is applied on the next restart (deliberate -- discovery
# is scan-once-at-startup; see R8's same note).
# Env-overridable (like MENTAR_DB_PATH) so a deployment can relocate it and tests
# can point it at a scratch file BEFORE discovery reads it.
_PACK_STATE_PATH = Path(
    os.environ.get("MENTAR_PACK_STATE", str(_DATA / "curriculum" / "pack_state.json"))
)


def _load_pack_state() -> dict[str, set[str]] | None:
    """The family's stored choice, or None when they haven't made one.

    Two shapes, because the default flipped on 2026-08-14 (maintainer: "default
    setting is all toggles disabled for all subjects and grades for each country,
    only the general ones enabled" -- so nobody has to switch off 66 packs for
    countries they don't live in):

    * ``{"enabled": [...]}`` -- current. An explicit allow-list: a pack is on iff
      it is listed, so a country pack shipped by a later release defaults to OFF
      too, rather than appearing uninvited.
    * ``{"disabled": [...]}`` -- legacy (pre-2026-08-14) deny-list. Honoured as
      written so an existing install's choices survive the flip; the next toggle
      rewrites the file in the current shape.

    A corrupt or unreadable file must never break startup: treated as "no choice
    made yet", i.e. the General-only default.
    """
    if not _PACK_STATE_PATH.exists():
        return None
    try:
        data = json.loads(_PACK_STATE_PATH.read_text(encoding="utf-8"))
        countries = set(data["countries"]) if isinstance(data.get("countries"), list) else None
        if isinstance(data.get("enabled"), list):
            out = {"enabled": set(data["enabled"])}
            if countries is not None:
                out["countries"] = countries
            return out
        if isinstance(data.get("disabled"), list):
            out = {"disabled": set(data["disabled"])}
            if countries is not None:
                out["countries"] = countries
            return out
    except Exception:
        pass
    return None


def _pack_is_enabled(state: dict[str, set[str]] | None, key: str, country: str | None) -> bool:
    """Whether one discovered pack should load, under whichever state shape exists.

    Fresh install (state is None): only the country-less General packs (the
    pilot/practice try-out content) are on -- a child can start a lesson
    immediately, and nothing from a country they don't live in is in the way.
    """
    if state is None:
        return country is None
    if "enabled" in state:
        return key in state["enabled"]
    return key not in state["disabled"]


def _save_enabled_packs(enabled: set[str]) -> None:
    # Same empty-data-directory case as upsert_dotenv_value: `curriculum/` exists in
    # a checkout but not in a packaged build's data dir, so the first pack toggle
    # would have raised FileNotFoundError.
    #
    # `countries` is stored SEPARATELY from `enabled` because a country can be
    # switched on with nothing under it chosen yet (2026-08-15) -- that is now the
    # normal state right after a parent opens a country tab, and deriving it from
    # "any pack enabled" would silently flip the switch back off in front of them.
    _PACK_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    _PACK_STATE_PATH.write_text(
        json.dumps(
            {"enabled": sorted(enabled), "countries": sorted(_ACTIVE_COUNTRIES)}, indent=2
        ) + "\n",
        encoding="utf-8",
    )


def _discover_template_paths() -> list[Path]:
    # OKF reserved filenames (index.md, log.md) are bundle metadata, not templates.
    paths = sorted(p for p in _TEMPLATES_DIR.glob("**/*.md") if p.name not in ("index.md", "log.md"))
    # MENTAR_CURRICULUM env override (CLI/tests) replaces whichever discovered
    # path IS the default pilot fractions template -- preserves the existing
    # override point (tests/web/test_startup_validation.py points this at a
    # deliberately cyclic fixture to prove A16 validation still runs).
    default_fractions = (_TEMPLATES_DIR / "_pilot" / "fractions.md").resolve()
    return [CURRICULUM_PATH if p.resolve() == default_fractions else p for p in paths]


_PACK_STATE = _load_pack_state()
# The live enabled set, filled during discovery below (which already parses every
# template's front matter -- the `country` a fresh install's default keys off).
# Toggle routes mutate this and persist it via _save_enabled_packs.
_ENABLED_PACKS: set[str] = set()
# Countries a parent has switched ON. Distinct from _ENABLED_PACKS: switching a
# country on reveals its years/subjects but enables NONE of them, so this cannot
# be derived from the enabled packs (see _save_enabled_packs).
_ACTIVE_COUNTRIES: set[str] = set((_PACK_STATE or {}).get("countries") or ())
# Installs written before the countries key existed have no such list. Seeding it
# from the countries that actually have packs enabled (done after the scan, where
# the countries are known) keeps their tabs looking the way they left them --
# otherwise every country would read as OFF while its packs were plainly on.
_MIGRATE_COUNTRIES = _PACK_STATE is not None and "countries" not in _PACK_STATE
SUBJECTS: dict[str, dict] = {}


def _scan_enabled_templates() -> None:
    """Populate SUBJECTS/_ENABLED_PACKS from the templates a family has turned on.

    Was a module-level loop, so a curriculum toggle only took effect on the NEXT
    RESTART -- the maintainer warned at the time that this would bite, and on
    2026-08-15 it did, on a packaged build a parent cannot restart from a terminal.
    Now a function, so _reload_curricula() below can re-run the whole scan live.

    Mutates in place rather than rebinding: other modules and live controllers hold
    references to these dicts, and rebinding would leave them pointing at the old
    ones -- the sort of half-applied change that looks like it worked.
    """
    global _MIGRATE_COUNTRIES
    _ENABLED_PACKS.clear()
    SUBJECTS.clear()
    for _path in _discover_template_paths():
        _meta = load_template_meta(_path)
        # derive_subject_key: fully automatic (directory = namespace) — no
        # per-template authoring step. See its docstring for the rule.
        _key = derive_subject_key(_path, _meta)
        if not _pack_is_enabled(_PACK_STATE, _key, _meta["country"]):
            continue  # R10: not turned on for this install -- skip it entirely.
        _ENABLED_PACKS.add(_key)
        # A16: validate BEFORE anything else touches this template — a cyclic/bad-
        # prereq template silently produces an empty fringe and a false "you've
        # mastered everything!" completion for the child. Fail loud at startup.
        validate_or_raise(_path)
        _source_name = _meta["item_source"]
        if _source_name not in _ITEM_SOURCE_REGISTRY:
            raise RuntimeError(
                f"template {_path} names item_source={_source_name!r}, which is not "
                f"in the registry ({sorted(_ITEM_SOURCE_REGISTRY)}) — add it to "
                "engine/item_sources.py or fix the template's item_source: field."
            )
        _source = _ITEM_SOURCE_REGISTRY[_source_name]
        # A reading pack is only as good as its passage files: fail here, not on the
        # child's first question. Structural checks only (runtime_problems' docstring):
        # the full authoring validator runs in CI, and its clock-dependent date rule
        # must never be able to stop a family's app from starting.
        _reading = re.fullmatch(r"naplan_y(\d)_reading", _source_name)
        if _reading and (_problems := runtime_problems(int(_reading.group(1)))):
            raise RuntimeError(
                f"template {_path}: the reading passage bank is missing or broken: {_problems[:5]}"
            )
        if _meta["section"] is not None and _meta["section"] not in KNOWN_SECTIONS:
            raise RuntimeError(
                f"template {_path} names section={_meta['section']!r}, which is not in "
                f"KNOWN_SECTIONS ({sorted(KNOWN_SECTIONS)}) — add it in web/app.py or fix the template."
            )
        SUBJECTS[_key] = {
            "section": _meta["section"],
            "naplan_domain": _meta["naplan_domain"],
            "label": _meta["label"] or _key,
            "icon": _meta["icon"] or "",
            "description": _meta["description"] or "",
            "year_level": _meta["year_level"],
            "country": _meta["country"],
            "curriculum": _path,
            "itembank": _source["itembank"],
            "generators": _source["generators"],
        }

    if _MIGRATE_COUNTRIES:
        # See the note where _MIGRATE_COUNTRIES is defined: pre-2026-08-15 state
        # files predate the countries list, so infer it from what is actually on.
        _ACTIVE_COUNTRIES.update(cfg["country"] for cfg in SUBJECTS.values() if cfg["country"])
        _MIGRATE_COUNTRIES = False


DEFAULT_SUBJECT = "fractions"
_SUBJECT_CURRICULA: dict[str, dict] = {}
# A7: each subject's template `subject:` field, fed into the system prompt so a
# science session doesn't inherit the (formerly hardcoded) "fractions" text.
_SUBJECT_NAMES: dict[str, str] = {}
# R6.2: one skill_id -> label lookup across EVERY loaded curriculum (safe to
# merge: R3.1's directory-namespace prefixing guarantees no id collisions
# across subjects). skill_id is a machine key, never shown to a human; every
# human-facing surface renders display_name, computed once via _display_name()
# below, never re-derived per-template (was 4 inconsistent strategies).
_ALL_NODE_LABELS: dict[str, str] = {}


def _display_name(skill_id: str) -> str:
    return _ALL_NODE_LABELS.get(skill_id, skill_id)


def _grade_sort_key(year_level: str | None) -> tuple[int, str, int]:
    """Sort a free-text year_level ("Year 10", "Class 2", "Secondary 3", "pilot").

    BAND first, then the number inside it. Plain string sort put "Year 10/11/12"
    before "Year 2" (lexicographic: "1" < "2") -- the bug a maintainer screenshot
    flagged 2026-08-12. Sorting on the number ALONE then interleaved Singapore's
    two bands -- Secondary 1, Primary 2, Secondary 2, Primary 3... -- which the
    Settings page rendered as 21 grade headings for 31 rows, one every time the
    band flipped back (found in a browser sweep 2026-08-15).

    A non-numeric level (only "pilot" today) sorts after every numbered grade.
    """
    if not year_level:
        return (1, "", 0)
    band = "".join(ch for ch in year_level if not ch.isdigit()).strip()
    digits = "".join(ch for ch in year_level if ch.isdigit())
    return (0, band, int(digits)) if digits else (1, band or year_level, 0)

# Country code -> the name a person would say. ONE definition, served to the JS via
# /settings/curricula rather than duplicated there: 2026-08-15 the settings page and
# the CLI each kept their own copy of a path and quietly disagreed, which is exactly
# how the packaged build shipped broken. Not going to repeat it for country names.
COUNTRY_NAMES: dict[str, str] = {
    "AU": "Australia",
    "IN": "India",
    "SG": "Singapore",
    "US": "United States",
    "General": "General",
}


def country_name(code: str | None) -> str:
    """"AU" -> "Australia". Unknown codes fall back to themselves, so a pack from a
    country added later is still labelled, just tersely."""
    if not code:
        return ""
    return COUNTRY_NAMES.get(code, code)


# Available to every template, so a page that shows a country never has to be
# handed the map separately (2026-09-03: the first-run picker asked a parent to
# choose "AU" because it printed the raw key, while Settings — reached later and
# optionally — spelled out "Australia" from this same map. The maintainer had
# already reported exactly that wording on the Settings page in August).
app.jinja_env.globals["country_name"] = country_name


def _localtime(stamp) -> str:
    """The database stores UTC; a parent reads the clock on their own wall."""
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(stamp or "")


app.jinja_env.filters["localtime"] = _localtime
# Whether this computer can speak for a browser that has no voice (web/speech.py).
app.jinja_env.globals["server_speech"] = lambda: speech.engine() is not None


# Optional template `section:` values -> the group name shown in the child picker.
# A sectioned pack leaves the plain "Year N" groups and forms its own group, so a
# test-style practice section (NAPLAN practice) reads as a separate thing.
KNOWN_SECTIONS: dict[str, str] = {"naplan": "NAPLAN practice"}
# Order of packs inside a section group, from the template's `naplan_domain:` key.
_SECTION_DOMAIN_ORDER = {"numeracy": 0, "conventions": 1, "reading": 2, "writing": 3}
# Shown under a section group's heading in the child picker (subjects.html).
SECTION_NOTES: dict[str, str] = {
    "naplan": ("Practice in the style of Australia's NAPLAN tests. Written by Mentar. "
               "Not official NAPLAN material, and not affiliated with or endorsed by ACARA."),
}
# The target icon marks exams/tests (maintainer request 2026-12-29).
SECTION_ICONS: dict[str, str] = {"naplan": "\U0001F3AF"}
app.jinja_env.globals["section_note_for"] = lambda label: next(
    (SECTION_NOTES[k] for k, v in KNOWN_SECTIONS.items() if label.startswith(v)), "")
app.jinja_env.globals["section_icon_for"] = lambda label: next(
    (SECTION_ICONS.get(k, "") for k, v in KNOWN_SECTIONS.items() if label.startswith(v)), "")


def _subject_groups() -> list[tuple[str, list[str]]]:
    """R3.1: Year > Subject grouping for the picker/progress switcher (R3.2) —
    computed from the scan, not hand-maintained. Real years sort ascending;
    "pilot" (no fixed year level) sorts last as a "Try-out topics" group."""
    by_year: dict[str, list[str]] = {}
    # A pack with a `section:` forms its own group instead of joining its year's.
    by_section: dict[str, list[str]] = {}
    for key, cfg in SUBJECTS.items():
        if cfg.get("section"):
            by_section.setdefault(cfg["section"], []).append(key)
            continue
        by_year.setdefault(cfg["year_level"] or "pilot", []).append(key)

    def _sort_key(year: str) -> tuple[int, str, int]:
        """Band, then NUMBER inside the band. 2026-08-15: this sorted the raw
        string, so the picker read "Class 11, Class 12, Class 2..." and "Year 10,
        Year 11, Year 12, Year 2..." -- the same lexicographic trap _grade_sort_key
        was written for on the Settings page, in the one place that never got it.
        India's Class 11-12 made it impossible to miss."""
        return _grade_sort_key(year)

    groups = []
    for year in sorted(by_year, key=_sort_key):
        keys = by_year[year]
        country = next((SUBJECTS[k]["country"] for k in keys if SUBJECTS[k]["country"]), None)
        # Full country name, not the code (maintainer 2026-08-15: "Year 2 (AU) or
        # Year 2 (IN)... this should be country name as a whole"). A child reading
        # "Year 2 (AU)" has to decode an abbreviation to find their own year.
        label = "Try-out topics" if year == "pilot" else (
            f"{year} ({country_name(country)})" if country else year
        )
        groups.append((label, keys))
    # Section groups come after the numbered years and BEFORE "Try-out topics" (the
    # last group), in KNOWN_SECTIONS order; inside one: grade, then domain.
    tryout = [g for g in groups if g[0] == "Try-out topics"]
    groups = [g for g in groups if g[0] != "Try-out topics"]
    for section in KNOWN_SECTIONS:
        found = by_section.get(section)
        if not found:
            continue
        keys = found
        keys.sort(key=lambda k: (_grade_sort_key(SUBJECTS[k]["year_level"]),
                                 _SECTION_DOMAIN_ORDER.get(SUBJECTS[k].get("naplan_domain") or "", 9), k))
        country = next((SUBJECTS[k]["country"] for k in keys if SUBJECTS[k]["country"]), None)
        label = KNOWN_SECTIONS[section] + (f" ({country_name(country)})" if country else "")
        groups.append((label, keys))
    return groups + tryout


SUBJECT_GROUPS: list[tuple[str, list[str]]] = []


def _reload_curricula() -> None:
    """Re-scan the curriculum after a pack toggle, with NO restart.

    Everything derived from SUBJECTS is rebuilt in place. A newly-enabled pack is
    validated by the scan exactly as it would be at startup, so a broken template
    still fails loudly -- it just fails into the toggle's response now instead of
    into a startup crash a parent cannot read.
    """
    # Re-read the state file FIRST. _scan_enabled_templates() decides what loads from
    # _PACK_STATE, which was a once-at-import snapshot: without this, a reload after a
    # toggle re-applied the OLD state and silently undid the change the parent just
    # made. Caught by tests/web/test_curriculum_toggle.py the moment reload went live.
    global _PACK_STATE
    _PACK_STATE = _load_pack_state()
    _scan_enabled_templates()
    _SUBJECT_CURRICULA.clear()
    _SUBJECT_CURRICULA.update({k: load_curriculum(v["curriculum"]) for k, v in SUBJECTS.items()})
    _SUBJECT_NAMES.clear()
    _SUBJECT_NAMES.update({k: load_template_subject(v["curriculum"]) for k, v in SUBJECTS.items()})
    _ALL_NODE_LABELS.clear()
    _ALL_NODE_LABELS.update({
        nid: node.get("label", nid)
        for curriculum in _SUBJECT_CURRICULA.values()
        for nid, node in curriculum.items()
    })
    # Packs that are turned off too: the parent view still shows their history.
    for path in _discover_template_paths():
        try:
            for nid, node in load_curriculum(path).items():
                _ALL_NODE_LABELS.setdefault(nid, node.get("label", nid))
        except Exception:  # noqa: BLE001 -- a broken unused pack must not stop the app
            app.logger.debug("no labels from %s", path, exc_info=True)
    SUBJECT_GROUPS[:] = _subject_groups()


_reload_curricula()   # first build, at import — the same code path a toggle uses
_learner_subject: dict[str, str] = {}   # learner_uuid -> active subject key

# Inference backend: prefer config/inference.yaml (the canonical, backend-agnostic
# source — llamacpp/vllm/ollama). Fall back to the legacy MENTAR_LLM_* env vars so an
# existing env-only setup keeps working (treated as an OpenAI-compatible endpoint).
_INFERENCE_CONFIG_PATH = config_path()   # shared with the CLI — see paths.py
_INFERENCE_CFG: dict = {}
_GROUNDING_CFG: dict = {}  # ZIM reader config (W7)
# The endpoint the app will ACTUALLY call (yaml or env fallback, local or remote) --
# the settings page's reachability check must test this, never a parallel default.
# None = in-process llamacpp (no HTTP endpoint to probe).
_LLM_STATUS_ENDPOINT: dict | None = None

# Built lazily: an in-process llama.cpp backend loads the GGUF on construction, so we
# defer it until the first turn (keeps `import mentar.web.app` cheap for tests/CLI reuse).
_llm_call_cached = None

# R9: setup gate. A missing OR unreachable backend redirects every route to /setup
# (see _require_setup below) instead of letting a family reach a picker that will
# just fail confusingly once they try to start a lesson. Cached briefly so the
# common (healthy backend) case doesn't add a live network probe to every request.
_SETUP_GATE_BYPASS = False  # tests set this True -- see tests/web/*.py _client()
_SETUP_GATE_CACHE: dict = {"ok": None, "checked_at": 0.0}
_SETUP_GATE_TTL_S = 30.0


def _stop_wait_seconds() -> float:
    """How long a stop waits for an in-flight turn to finish.

    This was a flat 20s, which was right when a turn took seconds. On slow local
    hardware it is not: measured 2026-08-25 on a base M1, one turn runs 166-282s,
    so the stop timed out, fell through to the double-press branch and was
    SILENTLY DROPPED -- precisely what the comment at the call site says we never
    do, and what U-11 ("you can stop anytime") promises we never do.

    Derived from the backend's own timeout so the two cannot drift apart again:
    if generation is allowed to take that long, a stop has to outlast it.
    """
    from mentar.inference.backend import _gen_params

    gen = _gen_params(_INFERENCE_CFG or {})
    # +5s so we lose the race to the turn finishing, not to our own deadline.
    return float(gen["timeout"]) + 5.0


_UNREADABLE = "unreadable-config"   # backend name standing in for a file that will not load


def _reload_inference_config() -> None:
    """(Re-)read config/inference.yaml and reset every cached derivative.
    Called at import time AND after /setup writes a new config -- no
    restart needed either time, because _llm_call below is a stable
    indirection that lazily rebuilds _llm_call_cached from _INFERENCE_CFG
    on its NEXT call, and every session already holds a reference to
    _llm_call itself, never a snapshot of the config."""
    global _INFERENCE_CFG, _GROUNDING_CFG, _LLM_STATUS_ENDPOINT, _llm_call_cached
    # Explicit path, not load_inference_config()'s own no-arg default -- must
    # read the SAME file _setup_is_complete()/write_inference_config() use
    # (_INFERENCE_CONFIG_PATH), not a second, independently-computed default
    # that only coincidentally matches it in production. An explicit path
    # that doesn't exist raises, unlike the no-arg form -- guard it here.
    try:
        loaded = load_inference_config(_INFERENCE_CONFIG_PATH) if _INFERENCE_CONFIG_PATH.exists() else None
        if loaded is not None:
            resolve_http_endpoint(loaded)
    except Exception:  # noqa: BLE001 -- a hand-edited file must not stop the app starting
        app.logger.error("could not read %s", _INFERENCE_CONFIG_PATH, exc_info=True)
        loaded = {"backend": _UNREADABLE}
    _INFERENCE_CFG = loaded if loaded is not None else {
        "backend": "vllm",
        "vllm": {"base_url": LLM_BASE_URL, "api_key": LLM_CRED, "model": LLM_MODEL},
    }
    _GROUNDING_CFG = _INFERENCE_CFG.get("grounding", {})
    _LLM_STATUS_ENDPOINT = resolve_http_endpoint(_INFERENCE_CFG)
    _llm_call_cached = None
    _SETUP_GATE_CACHE["ok"] = None
    _SETUP_GATE_CACHE["checked_at"] = 0.0


_reload_inference_config()


def _llm_call(messages: list[dict]) -> str:
    global _llm_call_cached
    if _llm_call_cached is None:
        _llm_call_cached = make_llm_call(_INFERENCE_CFG)
    return _llm_call_cached(messages)


def _probe_llm_backend(endpoint: dict, deep: bool = False) -> tuple[bool, int, str | None]:
    """Probe an OpenAI-compatible endpoint. Deliberately a much shorter timeout
    than the app's own generation calls (see make_llm_call's config), so an
    unreachable backend can't hang a page load.

    Two depths, because the setup gate and the Settings status line are asking
    genuinely different questions:

    * shallow (default, the setup gate) -- `models.list()`: is there a server
      here at all? A routing decision on every request, so it must stay cheap.
    * deep (/settings/llm-status) -- a 1-token chat completion against the
      CONFIGURED model, exactly the call a lesson makes. 2026-08-14
      (maintainer): with the model unloaded the status line still showed green,
      because a gateway (llama-swap/llama.cpp server/LiteLLM) answers
      `models.list()` from its catalog whether or not anything is loaded. Only
      asking it to generate proves a lesson would work. Longer timeout: this
      request may trigger a cold model load (12-60s on the eval host).
    """
    import time as _time

    from openai import OpenAI

    start = _time.monotonic()
    try:
        client = OpenAI(
            base_url=endpoint["base_url"], api_key=endpoint["api_key"],
            timeout=60.0 if deep else 5.0,
        )
        try:
            client.models.list()
        except Exception as exc:  # noqa: BLE001 — status-code check below
            # Anthropic's OpenAI-compat surface (and other minimal compat
            # servers) may not serve a models catalog at all. A clean HTTP
            # 404/405 means "reachable, endpoint absent" — for the shallow
            # "is there a server here?" question that is a YES. Anything
            # else (conn refused, 401, 5xx) stays a real failure.
            if getattr(exc, "status_code", None) not in (404, 405):
                raise
        if deep:
            resp = client.chat.completions.create(
                model=endpoint["model"],
                messages=[{"role": "user", "content": "Say OK."}],
                max_tokens=1,
            )
            if not resp.choices:
                raise RuntimeError(f"model {endpoint['model']} returned no choices")
        return True, round((_time.monotonic() - start) * 1000), None
    except Exception as exc:
        return False, round((_time.monotonic() - start) * 1000), str(exc)


def _has_cloud_consent_cached(backend: str) -> bool:
    from mentar.consent import has_cloud_consent
    return has_cloud_consent(backend)


@app.context_processor
def _inject_cloud_state():
    """Every page's trust strip must tell the truth: 'no cloud · no accounts'
    over an ACTIVE cloud backend would be a lie on every screen. None when
    local (the default wording stays); the provider's name when cloud is on."""
    backend = ((_INFERENCE_CFG or {}).get("backend") or "").lower()
    # openai_chatgpt MUST be here: it is in _CLOUD_BACKENDS, so omitting it left
    # every page still claiming "no cloud - no accounts" while a child's turns
    # went to OpenAI (measured 2026-08-28). The one lie this function exists to
    # prevent, reintroduced by adding a backend and forgetting this table.
    names = {"openai": "OpenAI", "claude": "Anthropic",
             "openai_chatgpt": "OpenAI (ChatGPT account)"}
    return {"cloud_provider": names.get(backend)}


def _setup_is_complete() -> bool:
    """Whether a working LLM backend is configured. False when
    config/inference.yaml doesn't exist at all (fresh install) OR when it
    exists but the backend fails the SAME reachability probe /settings/
    llm-status uses (an in-process llamacpp backend has no HTTP endpoint to
    probe, so its mere presence counts as configured). Cached for
    _SETUP_GATE_TTL_S -- a fresh install/broken backend is a real,
    persistent state, not something worth re-probing on every request."""
    if _SETUP_GATE_BYPASS:
        return True
    import time as _time
    now = _time.monotonic()
    if _SETUP_GATE_CACHE["ok"] is not None and now - _SETUP_GATE_CACHE["checked_at"] < _SETUP_GATE_TTL_S:
        return _SETUP_GATE_CACHE["ok"]

    ok = False
    backend = ((_INFERENCE_CFG or {}).get("backend") or "").lower()
    if backend == _UNREADABLE:
        ok = False
    elif (backend in ("openai", "claude", "openai_chatgpt")
            and not _has_cloud_consent_cached(backend)):
        # A cloud config with no recorded parent acknowledgment is NOT set up,
        # however reachable the provider is — make_llm_call would refuse it, so
        # green-lighting it here would bounce the child into a broken session.
        # Route the parent back to /setup to complete (or re-do) the consent.
        ok = False
    elif backend == "openai_chatgpt":
        # No OpenAI-compatible endpoint to probe, so the "None means in-process,
        # trust it" branch below would green-light this backend with NO sign-in
        # on the machine -- the child starts a session and every turn fails
        # (measured 2026-08-28). The sign-in IS the credential here, so its
        # presence is the readiness check.
        ok = (_INFERENCE_CONFIG_PATH.exists()
              and _chatgpt_login_status().get("present", False))
    elif _INFERENCE_CONFIG_PATH.exists():
        if _LLM_STATUS_ENDPOINT is None:
            ok = True  # in-process backend -- no HTTP endpoint to probe, trust it
        else:
            ok, _latency, _error = _probe_llm_backend(_LLM_STATUS_ENDPOINT)
    _SETUP_GATE_CACHE["ok"] = ok
    _SETUP_GATE_CACHE["checked_at"] = now
    return ok


# 2026-08-15: ONE turn at a time PER LEARNER. A double-press (the reported UX
# bug -- no busy indicator, so the maintainer pressed twice and a child will
# press more) would otherwise run ctrl.step() twice concurrently on the SAME
# controller, and the FSM holds mutable state that assumes one caller.
#
# Deliberately per-learner, NOT a global lock: several children can use one
# install at once, and serialising them all behind a single mutex would make one
# child's slow LLM turn block everyone else's. The second concurrent press for
# the same learner is DROPPED (their current turn is re-rendered) rather than
# queued, because a request that arrives mid-turn is a race the child cannot
# have intended.
_learner_locks: dict[str, threading.Lock] = {}
_learner_locks_guard = threading.Lock()
# learner -> the text the running turn is handling, so a double press of the
# same words is not screened (and counted) a second time.
_inflight_text: dict[str, str] = {}


def _learner_name(learner_uuid: str) -> str:
    return f"pilot-{learner_uuid[:8]}"


def _turn_lock(learner_uuid: str) -> threading.Lock:
    """Held for every change to this learner's controller, and by a parent release."""
    return _lock_for(_learner_name(learner_uuid))


def _lock_for(learner_name: str) -> threading.Lock:
    with _learner_locks_guard:
        return _learner_locks.setdefault(learner_name, threading.Lock())


# How long a parent release waits for a turn in progress.
_RELEASE_WAIT_SECONDS = 5.0


# ── LAN mode: which pages leave this computer ────────────────────────────────
# `mentar serve --lan` exists so a child can use Mentar on a tablet, which cannot
# host the model itself. That is squarely inside "runs entirely locally" -- nothing
# leaves the family's hardware. But the LAN is not the same trust boundary as the
# keyboard: anything else on that network could otherwise open the PARENT VIEW
# (a child's transcripts and mastery), SETTINGS (turn curricula off, change the
# model) or SETUP (repoint the backend), with no password.
#
# So --lan serves the CHILD surfaces to the network and keeps the grown-up ones on
# the machine running Mentar. That is a real boundary rather than auth theatre: no
# password to guess, share, or forget. `--expose-admin` opts out for anyone who
# decides their home network IS the boundary; it says so loudly at startup.
#
# /progress is deliberately NOT restricted -- it is the child's own progress view,
# linked from their lesson page.
_LAN_MODE = False
_LAN_EXPOSE_ADMIN = False
_GROWN_UP_PREFIXES = ("/parent", "/settings", "/setup")
_LOOPBACK = ("127.0.0.1", "::1", "localhost")
# Turnstone 394: this machine's own LAN addresses -- added to the Host
# allowlist when --lan turns on (a tablet opens the page on one of these).
_LAN_ADDRESSES: tuple[str, ...] = ()


def set_lan_mode(enabled: bool, expose_admin: bool = False) -> None:
    """Called by `mentar serve --lan` before the server starts."""
    global _LAN_MODE, _LAN_EXPOSE_ADMIN, _LAN_ADDRESSES
    _LAN_MODE, _LAN_EXPOSE_ADMIN = enabled, expose_admin
    if enabled:
        _LAN_ADDRESSES = tuple(sorted(_set_lan_addresses()))


# ── Parent PIN gate (docs/design/PARENT_PIN_GATE.md) ──────────────────────────
#
# Releasing a freeze and changing grown-up settings always need the parent's PIN.
# Starting a lesson, starting a test and pausing or stopping one are switches the
# parent sets (parent_pin.DEFAULT_ASKS). A missing or wrong PIN changes nothing. Every pilot learner is parent-mediated (A19), so there is no
# per-learner switch.

_PIN_GATE_BYPASS = False  # tests set this True, like _SETUP_GATE_BYPASS
# Browsers a parent has started a lesson for since this server came up. The
# cookie keeps the subject for days; this is what stops /learn starting a lesson
# from it without a parent.
_parent_started: set[str] = set()
# The same for practice tests, by attempt id (set when /naplan/new gets past the PIN).
_parent_started_exams: set[str] = set()

# Gated endpoints that answer with JSON.
_PIN_JSON_ENDPOINTS = frozenset({
    "curricula_toggle", "curricula_toggle_country",
    "install_curriculum_pack", "uninstall_curriculum_pack",
})
_PIN_PAGE_ENDPOINTS = frozenset({
    "choose", "restart", "naplan.new", "parent_ack", "parent_alert_seen",
    "setup_curriculum", "setup_save", "setup_chatgpt_login",
})
# The gated endpoints the parent can switch off, and which switch does it.
_PIN_SWITCHED = {"choose": "lesson", "restart": "lesson", "naplan.new": "test"}
# Part of a first run, before there is a PIN to ask for.
_PIN_FIRST_RUN_ENDPOINTS = frozenset({"setup_save", "setup_chatgpt_login"})


def _pin_on() -> bool:
    return not _PIN_GATE_BYPASS


def _parent_started_lesson(learner_uuid: str) -> bool:
    """May this browser's lesson run? Only once a parent started (or resumed) it."""
    return not _pin_on() or not parent_pin.asks_for("lesson") or learner_uuid in _parent_started


def _pin_needed(action: str = "") -> bool:
    """For templates: should a form carry a PIN field?"""
    return _pin_on() and parent_pin.has_pin() and (not action or parent_pin.asks_for(action))


app.jinja_env.globals["pin_needed"] = _pin_needed


def _pin_source() -> str:
    """Whose wrong guesses these are, for the rate limit. Every loopback address
    is the same computer: under --lan the server listens on all of 127.0.0.0/8,
    so counting 127.0.0.2 apart from 127.0.0.1 would give a child at the
    keyboard a fresh five guesses per address."""
    addr = request.remote_addr or "unknown"
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return addr
    mapped = getattr(ip, "ipv4_mapped", None)
    if (mapped or ip).is_loopback:
        return "loopback"
    return str(mapped or ip)


def _pin_error_text(outcome: str, minutes: float) -> str:
    if outcome == "locked":
        return (f"Too many wrong tries. Wait about {max(1, round(minutes))} minutes, or a parent "
                "can unlock it now from a terminal: mentar clear-parent-pin-lock")
    return "That PIN is not right, so nothing changed."


def _set_lan_addresses() -> set[str]:
    """The machine's own addresses for the --lan allowlist (``_LAN_ADDRESSES``).

    A function (not a bare call) so the web tests can pin it: a test must
    never let the machine's real network decide a test's allowlist.
    """
    return _own_lan_addresses()


def _own_lan_addresses() -> set[str]:
    """This machine's own NAMES for the --lan Host allowlist: its hostname, that
    name with ``.local`` (how an iPad finds it over mDNS), and its FQDN.

    Deliberately NOT a list of IP addresses. The stdlib cannot enumerate a
    machine's interfaces portably -- on the dev box ``getaddrinfo(hostname)``
    returned only 127.0.1.1 and missed the real LAN address -- and a list taken at
    startup goes stale the moment the router hands out a new lease. IP literals
    are accepted under --lan by ``_host_is_own`` instead, which is safe against
    DNS rebinding (see there). Local-only lookups; a failure only shrinks the set.
    """
    out: set[str] = set()
    try:
        host = socket.gethostname().lower()
        if host:
            out.add(host)
            if "." not in host:
                out.add(host + ".local")
        fqdn = socket.getfqdn().lower()
        if fqdn and fqdn != "localhost":
            out.add(fqdn)
    except (OSError, UnicodeError):
        pass
    return out


@app.before_request
def _keep_grown_up_pages_on_this_computer():
    if not _LAN_MODE or _LAN_EXPOSE_ADMIN:
        return None
    if not request.path.startswith(_GROWN_UP_PREFIXES):
        return None
    if (request.remote_addr or "") in _LOOPBACK:
        return None
    return render_template("not_here.html"), 403


@app.errorhandler(404)
def _page_not_found(_err):
    """A mistyped address is a child's dead end, so it gets the app's own shell
    and a way back rather than Werkzeug's bare "The requested URL was not found
    on the server. If you entered the URL manually please check your spelling."
    (2026-09-03: nothing was registered, so that default is what shipped.)

    Never let the handler itself 500: an error page that errors is worse than
    the plain one it replaces.
    """
    try:
        return render_template("not_found.html"), 404
    except Exception:  # noqa: BLE001 — fall back to plain text, never a 500
        app.logger.warning("404 template failed to render", exc_info=True)
        return ("There's nothing at that address.", 404)


# Per-learner controller instances and turn logs.
_controllers: dict[str, SessionController] = {}
_turn_logs: dict[str, list[dict]] = {}      # learner_id -> [{role, text}]
_stores: dict[str, LearnerStore] = {}
_db_learner_ids: dict[str, int] = {}        # flask-session learner_uuid -> DB int id
_done_messages: dict[str, str] = {}         # learner_uuid -> final completion text
_last_messages: dict[str, str] = {}         # learner_uuid -> last TurnResult.message (transient prose)


# ── The freeze ───────────────────────────────────────────────────────────────
# It covers every subject. The database is the authority; a live controller is
# only a third source, for when both of its writes failed.

_shared_stores: dict[str, LearnerStore] = {}


def _shared_store() -> LearnerStore:
    """A store not tied to any one learner (parent page, freeze check)."""
    path = str(DB_PATH)
    if path not in _shared_stores:
        _shared_stores[path] = LearnerStore(path)
    return _shared_stores[path]


def prepare_database() -> None:
    """Upgrade or refuse the database before any page is served."""
    LearnerStore(DB_PATH).close()


def _db_learner_id(learner_uuid: str) -> int | None:
    """This browser's learner row, without creating one."""
    if learner_uuid in _db_learner_ids:
        return _db_learner_ids[learner_uuid]
    row = _shared_store().get_learner_by_name(_learner_name(learner_uuid))
    return row["id"] if row else None


def _db_frozen(store: LearnerStore, db_id: int) -> bool:
    return bool(store.open_freeze_alerts(db_id) or store.frozen_sessions(db_id))


def _freeze_status(learner_uuid: str) -> str:
    """"frozen", "clear", or "unknown" when the database cannot be read."""
    ctrl = _controllers.get(learner_uuid)
    if ctrl is not None and ctrl.state == FSMState.ESCALATION_FREEZE.value:
        return "frozen"
    try:
        db_id = _db_learner_id(learner_uuid)
        if db_id is not None and _db_frozen(_shared_store(), db_id):
            return "frozen"
    except Exception:  # noqa: BLE001 -- not knowing must not open a lesson
        app.logger.warning("could not read the freeze state", exc_info=True)
        return "unknown"
    return "clear"


def _alert_waiting() -> bool:
    """Is any learner's safety freeze still waiting for a parent? A freeze belongs
    to one browser's learner, and with no PIN to start a lesson, a private window
    is a new learner. True when the database cannot be read."""
    if any(c.state == FSMState.ESCALATION_FREEZE.value for c in list(_controllers.values())):
        return True  # it may be nowhere else, if the database could not be written
    try:
        return any(row["paused"] for row in _shared_store().learner_overview())
    except Exception:  # noqa: BLE001 -- not knowing must not open a lesson
        app.logger.warning("could not read the freeze state", exc_info=True)
        return True


def _ask_a_grown_up():
    return render_template("ask_grownup.html"), 503


def _get_or_create_controller(learner_uuid: str, subject: str) -> SessionController:
    # Switching subject starts a fresh session for that subject (new controller +
    # turn log + session_id). The DB store/learner is shared (skill_state is keyed
    # by node id, which is distinct across subjects, so there's no collision).
    if _learner_subject.get(learner_uuid) != subject:
        _controllers.pop(learner_uuid, None)
        _turn_logs[learner_uuid] = []
        _last_messages.pop(learner_uuid, None)
        _learner_subject[learner_uuid] = subject

    if learner_uuid not in _controllers:
        store = _stores.get(learner_uuid)
        if store is None:
            store = LearnerStore(DB_PATH)
            _stores[learner_uuid] = store
            # A6: reuse the existing learner_profile row across server restarts —
            # _db_learner_ids is in-memory and clears on restart, but the Flask
            # session cookie (and so learner_uuid) survives; without this, every
            # restart silently created a new learner and reset mastery/history.
            learner_name = _learner_name(learner_uuid)
            existing = store.get_learner_by_name(learner_name)
            _db_learner_ids[learner_uuid] = existing["id"] if existing else store.create_learner(
                name=learner_name,
                year_level="pilot",
                country="GB",
                age_mode="parent_mediated",  # SPEC §6.2 pilot default
            )
        db_id = _db_learner_ids[learner_uuid]
        # A19: pilot scope is parent_mediated only — a clear error, not a silent
        # unsupervised session, if a learner row is ever anything else.
        store.assert_parent_mediated(db_id)
        subj = SUBJECTS.get(subject)
        if subj is None:  # every pack is off: only a safety check gets here
            subj = {**_ITEM_SOURCE_REGISTRY["pilot_fractions"], "year_level": "pilot"}
        curriculum = _SUBJECT_CURRICULA.get(subject) or load_curriculum(
            _TEMPLATES_DIR / "_pilot" / "fractions.md")
        bank = (
            load_item_bank(subj["itembank"])
            if subj["itembank"] and Path(subj["itembank"]).exists()
            else None
        )
        item_source = CompositeItemSource(ItemGenerator(generators=subj["generators"]), bank)
        # R-RES: a session a server-process restart interrupted is still "open"
        # (ended_at IS NULL) in the DB. Reuse its id + checkpoint ONLY when the
        # checkpointed node actually belongs to THIS subject's curriculum -- a
        # learner's open session could be for a different subject entirely (they
        # switched topics and never explicitly ended the old one), and reusing that
        # session_id here would wrongly mix two subjects' rows under one id.
        # NOTE: even pre-R-RES, switching subjects already discards/bypasses a frozen
        # SAME-PROCESS controller (the `_learner_subject` check above pops it) -- an
        # escalation freeze has always been per-subject, not global. Gating resume on
        # curriculum membership keeps that behaviour identical across a restart: a
        # frozen Maths session resumes frozen when Maths is reopened, but doesn't
        # block a family from opening English.
        # Jump-to-topic: only ever honour a pin belonging to THIS subject; a stale
        # cookie pin from another subject degrades to a guided session (the
        # constructor would rightly raise on it otherwise).
        pinned_node = (
            session.get("pinned_node")
            if session.get("pinned_node") in curriculum
            else None
        )
        resume_session_id, resume_checkpoint = None, None
        open_session = store.get_open_session(db_id)
        # A lesson a parent has just released is found again even when a newer
        # session in another subject sits on top of it.
        released = next(
            (
                row for row in store.get_open_sessions(db_id)
                if checkpoint_of(row).get("released")
                and checkpoint_of(row).get("current_node_id") in curriculum
            ),
            None,
        )
        if released is not None:
            open_session = released
        if _db_frozen(store, db_id):
            # Callers stop a frozen learner before this point. If one ever does
            # not, the controller still starts frozen.
            frozen = store.frozen_sessions(db_id)
            resume_session_id = frozen[0]["id"] if frozen else None
            resume_checkpoint = {**(checkpoint_of(frozen[0]) if frozen else {}), "frozen": True}
        elif open_session is not None and open_session["checkpoint_state"]:
            cp = checkpoint_of(open_session)
            # An explicit topic jump BEATS a resume checkpoint (2026-08-21). The
            # membership test below is what made this subtle: jumping to another
            # topic in the SAME subject leaves the previous session open
            # (ended_at IS NULL) with a checkpoint whose node is, of course, also
            # in this subject's curriculum -- so resume fired and restored the OLD
            # question while the new pin sat there ignored. The child tapped a
            # different topic and got the one they had just left.
            #
            # It looked subject-specific from outside, which is why it survived:
            # switching subject first made the checkpoint fail the membership test,
            # and pressing Stop set ended_at so there was nothing to resume. Only
            # same-subject re-jumps hit it. Same reasoning as /choose's terminal
            # case: tapping a topic is an explicit "start THIS" intent.
            same_topic = pinned_node is None or cp and cp.get("current_node_id") == pinned_node
            if cp and same_topic and cp.get("current_node_id") in curriculum:
                resume_session_id, resume_checkpoint = open_session["id"], cp
        _controllers[learner_uuid] = SessionController(
            llm_call=_llm_call,
            prompt_dir=PROMPT_DIR,
            scaffold_dir=SCAFFOLD_DIR,
            grounding_cfg=_GROUNDING_CFG,
            curriculum=curriculum,
            db_store=_DbStoreAdapter(store, db_id),
            learner_id=learner_uuid,
            item_bank=item_source,
            subject=_SUBJECT_NAMES.get(subject, "fractions"),
            # The pack's own year_level ("Year 12", "Class 11", "pilot") picks
            # the explanation register -- without it every year got the Phase-0
            # pilot's 8-9-year-old wording.
            year_level=(SUBJECTS.get(subject) or {}).get("year_level"),
            max_items=SESSION_ITEMS or None,
            session_id=resume_session_id,
            resume_checkpoint=resume_checkpoint,
            pinned_node=pinned_node,
        )
        _turn_logs[learner_uuid] = []
    return _controllers[learner_uuid]


# HTML templates live in src/mentar/web/templates/ (learner.html, done.html, parent.html).


# ── Routes ────────────────────────────────────────────────────────────────────

# Turnstone 393: state-changing requests must come from THIS server's own page.
# A plain form POST carries no token, so the origin IS the check: `Origin` --
# or `Referer` when `Origin` is absent -- must point at this server itself.
# Neither header present: reject. A state-changing request from any OTHER site
# (a cross-site form POST -- "CSRF") is a 403, no matter how valid its form
# fields or session cookie are.
#
# Compared by SCHEME + HOST, not the full URL: a browser's `Origin` header is
# origin-form (no trailing slash), while a `Referer` carries the full path of
# the page that submitted -- and request.host_url is origin-form. Comparing
# the whole strings would reject the family's own pages.
#
# `--lan` clients are unaffected: a tablet on the home network opens the page
# on the server's LAN address, so its Origin/Referer scheme+host IS this
# server's. No new dependency -- two header reads and a scheme+host compare.

def _host_is_own(req) -> bool:
    """Turnstone 394: is this request's Host header an address of THIS server?

    DNS-rebinding defence: a hostile page can make a browser resolve an
    attacker domain to this server's IP, which makes 393's origin check see a
    same-origin request -- but the Host header still carries the attacker
    domain, and only this machine's own loopback names (any port) may ever be
    served. Under --lan the machine's own hostname (and its .local form) and any
    IP literal join the allowlist, so a tablet opening the page on the server's
    LAN address keeps working. Shared by the two Host guards below -- one helper, not two.

    ``req`` is a request (or test-request) context: we only need its ``host``
    property, so the 393 origin guard can pass its own ``request`` too.
    """
    netloc = req.host
    if netloc.startswith("["):  # an IPv6 literal: "[::1]" or "[::1]:5000"
        host = netloc.split("]", 1)[0][1:]
    else:                        # "name" or "name:port"
        host = netloc.rsplit(":", 1)[0]
    host = host.lower()
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    if not _LAN_MODE:
        return False
    if host in _LAN_ADDRESSES:
        return True
    # Under --lan a client reaches this server by typing its address, so an IP
    # LITERAL Host is allowed. DNS rebinding cannot produce one: it works by making
    # the browser resolve an ATTACKER'S DOMAIN NAME to this machine, so the Host
    # header is that name. Allowing literals keeps "http://192.168.1.50:5000" on a
    # tablet working however the router numbers the network, with no address list to
    # go stale. Any other name that is not this machine's own is still a 400.
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


@app.before_request
def _reject_foreign_host():
    """Turnstone 394: serve only our own addresses (see ``_host_is_own``).

    Runs on every method -- the rebinding read is a GET of /parent -- and the
    guard order puts it first, so a rebinding GET is a 400 and never a 302
    into the setup flow or a 200 of transcripts.
    """
    if not _host_is_own(request):
        return ("This server only answers to its own addresses. "
                "Open Mentar directly (it runs on this device)."), 400


@app.before_request
def _reject_cross_origin_mutation():
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return None
    own_host_url = request.host_url.rstrip("/")

    def _deny():
        return ("Cross-origin state-changing requests are not allowed. "
                "Open Mentar directly (it runs on this device)."), 403

    if not _host_is_own(request):
        return _deny()
    origin = request.headers.get("Origin")
    if origin:
        return None if origin.rstrip("/") == own_host_url else _deny()
    referer = request.headers.get("Referer")
    if not referer:
        return _deny()
    parts = urlsplit(referer)
    own = f"{parts.scheme}://{parts.netloc}"
    return None if own.rstrip("/") == own_host_url else _deny()


@app.before_request
def _stop_frozen_learners():
    """Every child page, checked first. /frozen is where they are sent; /answer
    does its own check so the child's words are kept."""
    if request.endpoint in ("static", "frozen", "answer", "speak"):
        return None
    if request.path.startswith(_GROWN_UP_PREFIXES):
        return None
    learner_uuid = session.get("learner_uuid")
    if not learner_uuid:
        return None
    status = _freeze_status(learner_uuid)
    if status == "frozen":
        if request.endpoint == "naplan.act":
            return None  # screens and keeps what was typed (a test's writing), then goes to /frozen
        return redirect(url_for("frozen"))
    if status == "unknown":
        return _ask_a_grown_up()
    return None


@app.before_request
def _require_setup():
    """R9: every route redirects to /setup while no working LLM backend is
    configured -- a family should never reach a picker that will just fail
    confusingly the moment they try to start a lesson."""
    # setup_chatgpt_login belongs here for the same reason setup/setup_save do:
    # it is part of GETTING set up. Without it the gate redirected the sign-in
    # POST straight back to /setup, so the button did nothing in exactly the
    # state it exists for -- a first run with no backend configured yet
    # (measured 2026-08-28; masked in isolation because the test's own config
    # made setup "complete").
    if request.endpoint in ("setup", "setup_save", "setup_chatgpt_login",
                            "setup_curriculum", "static", "pin_settings",
                            # The handoff screen is fixed text: it must show
                            # whether or not a model is reachable.
                            "frozen", "speak",
                            # A parent must be able to see and lift a freeze
                            # while the model is down.
                            "parent", "parent_ack", "parent_alert_seen",
                            # Checks for a model itself, AFTER making sure the
                            # child's text is not thrown away unscreened.
                            "answer"):
        return None
    # A practice test calls no model, and a model outage must not end one half way.
    if (request.endpoint or "").startswith("naplan."):
        return None
    if not _setup_is_complete():
        return redirect(url_for("setup"))
    return None



@app.before_request
def _require_parent_pin():
    """The one place the PIN is checked. Runs after the host, origin, freeze and
    setup checks."""
    endpoint = request.endpoint or ""
    wants_json = endpoint in _PIN_JSON_ENDPOINTS
    if request.method != "POST" or not (wants_json or endpoint in _PIN_PAGE_ENDPOINTS):
        return None
    if not _pin_on():
        return None
    if endpoint == "naplan.new" and _alert_waiting():  # switch off or not
        return _ask_a_grown_up()
    action = _PIN_SWITCHED.get(endpoint)
    if action and not parent_pin.asks_for(action):
        return None

    if not parent_pin.has_pin():
        if endpoint in _PIN_FIRST_RUN_ENDPOINTS and not _setup_is_complete():
            return None
        message = "A grown-up needs to choose a parent PIN first."
        if wants_json:
            return jsonify({"ok": False, "error": message}), 403
        if not _may_see_grown_up_pages():
            return _pin_page(message, status=403, form=False)
        return redirect(url_for("pin_settings"))

    pin = (request.headers.get("X-Parent-Pin") or request.form.get("parent_pin") or "").strip()
    error, status = "", 200
    if pin:
        outcome, minutes = parent_pin.attempt(pin, _pin_source())
        if outcome == "ok":
            return None
        error = _pin_error_text(outcome, minutes)
        status = 423 if outcome == "locked" else 403
    if wants_json:
        return jsonify({"ok": False, "pin_required": True,
                        "error": error or "The parent PIN is needed."}), status if pin else 403
    return _pin_page(error, status=status)


def _pin_page(error: str, *, status: int, form: bool = True):
    """Ask for the PIN, then send the same form again with it."""
    fields = [(k, v) for k in request.form for v in request.form.getlist(k) if k != "parent_pin"]
    if request.form.get("api_key"):
        fields, form = [], False  # never write a key back into a page: go back and retype the PIN
    return render_template("pin.html", error=error, fields=fields, action=request.path,
                           ask=form), status


def _may_see_grown_up_pages() -> bool:
    return not _LAN_MODE or _LAN_EXPOSE_ADMIN or (request.remote_addr or "") in _LOOPBACK


@app.before_request
def _require_parent_for_an_open_test():
    """An unfinished practice test goes on only once a parent has started it since
    this server came up, like a lesson (/learn). Otherwise the test page asks for
    the PIN and sends the parent through /naplan/new, which reopens the same test.

    Only the page is held back: /naplan/<id>/act still takes (and screens) what the
    child typed, and a finished test's result stays open to see."""
    if request.method != "GET" or request.endpoint != "naplan.page" or not _pin_on():
        return None
    if not parent_pin.asks_for("test"):
        return None
    exam_id = (request.view_args or {}).get("exam_id", "")
    if exam_id in _parent_started_exams:
        return None
    try:
        row = _shared_store().get_exam(exam_id, _exam_learner_id(_exam_learner_uuid()))
    except Exception:  # noqa: BLE001 -- the page reads the same row and reports it
        return None
    if row is None or row["status"] != "in_progress":
        return None
    if not parent_pin.has_pin():
        if not _may_see_grown_up_pages():
            return render_template("pin.html", error="A grown-up needs to choose a parent PIN first.",
                                   fields=[], action="", ask=False), 403
        return redirect(url_for("pin_settings"))
    return render_template("pin.html", error="", action=url_for("naplan.new"), ask=True,
                           fields=[("year", str(row["year"])), ("domain", row["domain"])])


@app.after_request
def _keep_grown_up_pages_out_of_history(response):
    if request.path.startswith(("/parent", "/settings", "/setup")):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.after_request
def _note_a_test_the_parent_opened(response):
    """/naplan/new got past the PIN: the test it sends the browser to may run."""
    if request.endpoint == "naplan.new" and response.status_code == 302:
        parts = urlsplit(response.location or "").path.strip("/").split("/")
        if len(parts) == 2 and parts[0] == "naplan":
            _parent_started_exams.add(parts[1])
    return response


@app.route("/setup")
def setup():
    """R9: the first-run gate's destination -- never itself gated."""
    result = None
    if _INFERENCE_CFG.get("backend") == _UNREADABLE:
        result = {"ok": False, "error": f"The settings file {_INFERENCE_CONFIG_PATH} could not be "
                                        "read. Fill this in again to replace it."}
    return render_template("setup.html", result=result, chatgpt=_chatgpt_login_status())


# Tracks the single in-flight sign-in flow (thread + last error) so a second
# click cannot silently spawn a doomed listener on the fixed callback port.
_CHATGPT_LOGIN: dict = {"thread": None, "error": None}


def _chatgpt_login_status() -> dict:
    """Whether a ChatGPT sign-in exists on this machine, for the setup page.
    Never raises: a status panel must not be able to break the one page a
    stuck parent has to reach."""
    try:
        from mentar.inference.codex_auth import login_status
        st = login_status()
        # A failed background flow left its reason here; without this the parent
        # just sees "Not signed in yet" forever with no idea why.
        st["last_error"] = _CHATGPT_LOGIN.get("error")
        return st
    except Exception:  # noqa: BLE001 -- status only, never load-bearing
        app.logger.warning("chatgpt login status check failed", exc_info=True)
        return {"present": False, "expires_at": None, "stale": False,
                "codex_binary_found": False, "last_error": None}


# The packs that ship enabled. Used to tell a genuine first run (nothing chosen
# yet) from someone re-running setup who already picked their child's year.
_STARTER_PACKS = frozenset({"practice_english", "practice_maths",
                            "arithmetic", "fractions", "science"})


def _pack_choices() -> dict:
    """Countries and year levels available to the first-run picker.

    Built from the packs themselves, so adding a template adds an option with
    no code change -- the same discovery the Settings list uses.
    """
    packs = _all_packs_with_state()
    countries: dict[str, set] = {}
    for p in packs:
        countries.setdefault(p["country"] or "General", set()).add(p["year_level"] or "")
    return {c: sorted((y for y in ys if y), key=_grade_sort_key)
            for c, ys in sorted(countries.items())}


@app.route("/setup/pin", methods=["GET", "POST"])
def pin_settings():
    """Choose the first parent PIN, or change it. Under /setup, so another device
    on the network cannot reach it."""
    exists = parent_pin.record_exists()

    def page(error="", status=200, done=False, saved=False):
        return render_template("pin_settings.html", exists=exists, error=error, done=done,
                               saved=saved, terminal_only=not exists and _alert_waiting(), asks={a: parent_pin.asks_for(a) for a in parent_pin.DEFAULT_ASKS},
                               damaged=exists and not parent_pin.has_pin(),
                               min_length=parent_pin.MIN_PIN_LENGTH), status

    if request.method == "GET":
        return page()
    if request.form.get("form") == "asks":
        outcome, minutes = parent_pin.attempt(
            request.form.get("current_pin", "").strip(), _pin_source())
        if outcome != "ok":
            return page(_pin_error_text(outcome, minutes), 423 if outcome == "locked" else 403)
        parent_pin.set_asks({a: a in request.form for a in parent_pin.DEFAULT_ASKS})
        return page(saved=True)
    new = request.form.get("new_pin", "").strip()
    if len(new) < parent_pin.MIN_PIN_LENGTH:
        return page(f"Use at least {parent_pin.MIN_PIN_LENGTH} characters.")
    if new != request.form.get("new_pin_again", "").strip():
        return page("The two new PINs are not the same.")
    if not exists and _alert_waiting():
        # Whoever chooses the first PIN can clear the alert with it.
        return page("A safety alert is waiting. Choose the PIN from a terminal on this "
                    "computer: mentar set-parent-pin", 403)
    if exists:
        outcome, minutes = parent_pin.attempt(
            request.form.get("current_pin", "").strip(), _pin_source())
        if outcome != "ok":
            return page(_pin_error_text(outcome, minutes), 423 if outcome == "locked" else 403)
    parent_pin.set_pin(new)
    if not exists and not (_ENABLED_PACKS - _STARTER_PACKS):
        return redirect(url_for("setup_curriculum"))  # still in the first run
    exists = True
    return page(done=True)


@app.route("/setup/curriculum", methods=["GET", "POST"])
def setup_curriculum():
    """First-run curriculum picker (2026-08-29).

    Only the pilot + practice packs ship enabled, so a fresh install opened on
    simple arithmetic however senior the child was -- the README shows Year 12
    algebra and a new user got "98 + 87" until they found Settings. Asking once,
    here, turns a hidden setting into a question anyone can answer.

    Deliberately SKIPPABLE and re-runnable: it enables packs, which Settings can
    already change, so getting it wrong costs nothing. Never a gate.
    """
    choices = _pack_choices()
    section_years = sorted({f"{p['country'] or 'General'}|{p['year_level']}"
                            for p in _all_packs_with_state() if p["section"]})
    if request.method == "GET":
        return render_template("setup_curriculum.html", pack_count=len(_all_packs_with_state()), choices=choices, result=None,
                               section_years=section_years)

    country = request.form.get("country", "").strip()
    year = request.form.get("year_level", "").strip()
    if not country or not year:
        return render_template("setup_curriculum.html", pack_count=len(_all_packs_with_state()), choices=choices, section_years=section_years,
                               result={"ok": False,
                                       "error": "Pick a country and a year to continue."})
    # A test-style practice section (NAPLAN practice) is the parent's explicit choice, so the
    # bulk "turn on this year" leaves section packs off unless the box is ticked.
    with_sections = request.form.get("add_sections") == "1"
    picked = [p["key"] for p in _all_packs_with_state()
              if (p["country"] or "General") == country and p["year_level"] == year
              and (with_sections or not p["section"])]
    if not picked:
        return render_template("setup_curriculum.html", pack_count=len(_all_packs_with_state()), choices=choices, section_years=section_years,
                               result={"ok": False,
                                       "error": f"No packs found for {country_name(country)} {year}."})
    # ADD to what is on; never silently switch off the pilot/practice packs a
    # family may already be mid-session in.
    for key in picked:
        _ENABLED_PACKS.add(key)
    ok, err = _apply_pack_change()
    if not ok:
        return render_template("setup_curriculum.html", pack_count=len(_all_packs_with_state()), choices=choices, section_years=section_years,
                               result={"ok": False, "error": err})
    app.logger.info("first-run curriculum picker enabled %d pack(s) for %s %s",
                    len(picked), country, year)
    return redirect(url_for("index"))


@app.route("/setup/chatgpt-login", methods=["POST"])
def setup_chatgpt_login():
    """Start the embedded Sign-in-with-ChatGPT flow (EXPERIMENTAL).

    The OAuth callback lands on localhost:1455 -- the redirect URI registered
    for the public Codex client id, not a port we choose -- so the flow runs in
    a worker thread here rather than blocking the request. The page returns
    immediately telling the parent to finish in the browser tab that just
    opened; they then submit the form below, by which point the token file
    exists.

    Loopback-only by inheritance: /setup is already restricted to this computer
    under --lan (_GROWN_UP_PREFIXES), so a child's tablet cannot start a
    sign-in that binds a listener on the parent's machine."""
    import threading

    from mentar.inference.chatgpt_login import run_login_flow

    # One flow at a time. The callback port is fixed by the registered redirect
    # URI, so a second click just binds-fails in a background thread and the
    # parent sees nothing change -- they click again, and again. Reuse the
    # running flow instead and say so.
    running = _CHATGPT_LOGIN.get("thread")
    if running is not None and running.is_alive():
        return render_template("setup.html", chatgpt=_chatgpt_login_status(), result={
            "ok": False,
            "error": "A ChatGPT sign-in is already open in your browser — finish "
                     "there (or close the tab and wait a moment), then press "
                     "'Save & Connect (ChatGPT)'.",
        })

    def _run():
        try:
            run_login_flow()
        except Exception as exc:  # noqa: BLE001 -- surfaced via the status panel
            _CHATGPT_LOGIN["error"] = str(exc)
            app.logger.warning("chatgpt sign-in flow failed", exc_info=True)
        else:
            _CHATGPT_LOGIN["error"] = None

    _CHATGPT_LOGIN["error"] = None
    t = threading.Thread(target=_run, daemon=True, name="chatgpt-login")
    _CHATGPT_LOGIN["thread"] = t
    t.start()
    return render_template("setup.html", chatgpt=_chatgpt_login_status(), result={
        "ok": False,
        "error": "A ChatGPT sign-in page is opening in your browser. Finish there, "
                 "then come back and press 'Save & Connect (ChatGPT)'.",
    })


@app.route("/setup", methods=["POST"])
def setup_save():
    """R9: writes config/inference.yaml (+ a gitignored .env for a remote API
    key -- NEVER inlined in the yaml, same ${VAR} convention used everywhere
    else in this codebase), reloads live (no restart -- see
    _reload_inference_config), and immediately re-probes so the parent gets
    an instant answer instead of a guess."""
    import time

    backend = request.form.get("backend", "").strip()
    base_url = request.form.get("base_url", "").strip()
    model = request.form.get("model", "").strip()
    api_key = (request.form.get("api_key", "")).strip()

    if backend == "openai_chatgpt":
        # Subscription sign-in: the credential is the token file the sign-in
        # button wrote, NOT a key typed into this form -- so there is no
        # api_key field to validate or store. Consent is still mandatory.
        if not model:
            return render_template("setup.html", chatgpt=_chatgpt_login_status(), result={
                "ok": False, "error": "Please fill in the model."})
        if (request.form.get("cloud_ack") != "on"
                or request.form.get("cloud_confirm", "").strip().upper() != "AGREE"):
            return render_template("setup.html", chatgpt=_chatgpt_login_status(), result={
                "ok": False,
                "error": "Cloud setup needs the acknowledgment box ticked AND the "
                         "word AGREE typed — nothing was saved."})
        status = _chatgpt_login_status()
        if not status.get("present"):
            return render_template("setup.html", chatgpt=status, result={
                "ok": False,
                "error": "No ChatGPT sign-in found on this computer — press "
                         "'Sign in with ChatGPT…' first."})
        from mentar.consent import record_cloud_consent
        record_cloud_consent(backend)
        cfg: dict[str, Any] = {"backend": backend, backend: {"model": model}}
        write_inference_config(cfg, _INFERENCE_CONFIG_PATH)
        _reload_inference_config()
        return redirect(url_for("index"))

    _CLOUD = {"openai": "OPENAI_API_KEY", "claude": "ANTHROPIC_API_KEY"}
    if backend in _CLOUD:
        # ── Cloud path (SPEC §20.1). Consent BEFORE anything is written: the
        # child's lesson turns will leave this device under the parent's
        # account, and SAFETY §4.5 requires the acknowledgment up front. Both
        # the checkbox AND the typed word, mirroring /parent/ack's RESUME —
        # a checkbox alone is one accidental tap.
        if not model or not api_key:
            return render_template("setup.html", chatgpt=_chatgpt_login_status(), result={
                "ok": False, "error": "Please fill in the model and API key."})
        if (request.form.get("cloud_ack") != "on"
                or request.form.get("cloud_confirm", "").strip().upper() != "AGREE"):
            return render_template("setup.html", chatgpt=_chatgpt_login_status(), result={
                "ok": False,
                "error": "Cloud setup needs the acknowledgment box ticked AND the "
                         "word AGREE typed — nothing was saved."})
        try:
            upsert_dotenv_value(
                _INFERENCE_CONFIG_PATH.parent / ".env", _CLOUD[backend], api_key)
        except ValueError as exc:
            return render_template("setup.html", chatgpt=_chatgpt_login_status(), result={"ok": False, "error": str(exc)})
        from mentar.consent import record_cloud_consent
        record_cloud_consent(backend)
        cfg = {"backend": backend,
               backend: {"model": model, "api_key": "${" + _CLOUD[backend] + "}"}}
        if base_url:  # optional for cloud — code default is the provider host
            cfg[backend]["base_url"] = base_url
    elif backend in ("ollama", "vllm") and base_url and model:
        cfg = {"backend": backend, backend: {"base_url": base_url, "model": model}}
        if backend == "vllm":
            if api_key:
                try:
                    upsert_dotenv_value(
                        _INFERENCE_CONFIG_PATH.parent / ".env", "MENTAR_VLLM_API_KEY", api_key
                    )
                except ValueError as exc:
                    # A pasted key with a line break in it. Show the parent the
                    # reason on the form rather than a 500 -- nothing is written.
                    return render_template("setup.html", chatgpt=_chatgpt_login_status(), result={"ok": False, "error": str(exc)})
                cfg["vllm"]["api_key"] = "${MENTAR_VLLM_API_KEY}"
            else:
                cfg["vllm"]["api_key"] = "no-key"
    else:
        return render_template("setup.html", chatgpt=_chatgpt_login_status(), result={"ok": False, "error": "Please fill in all fields."})

    write_inference_config(cfg, _INFERENCE_CONFIG_PATH)
    _reload_inference_config()

    if _LLM_STATUS_ENDPOINT is None:
        ok, error = True, None  # in-process backend -- nothing to probe, trust it
    else:
        # A local server is asked for one word: listing its models says nothing about
        # a mistyped address or model name, and a lesson would then fail for the child.
        ok, _latency, error = _probe_llm_backend(_LLM_STATUS_ENDPOINT, deep=backend not in _CLOUD)
        if not ok and backend not in _CLOUD:
            error = (f"{error}. Check the model name, and that the address ends in /v1 "
                     "(for example http://localhost:11434/v1).")
    _SETUP_GATE_CACHE["ok"] = ok
    _SETUP_GATE_CACHE["checked_at"] = time.monotonic()

    if ok:
        # Straight to the curriculum picker on a FIRST run: the starter set is
        # pilot+practice only, so without this a family who just configured a
        # model lands on simple arithmetic whatever year their child is in.
        # Only when nothing beyond the starter set is on -- someone re-running
        # setup with packs already chosen goes where they expected.
        if _pin_on() and not parent_pin.record_exists():
            return redirect(url_for("pin_settings"))
        if not (_ENABLED_PACKS - _STARTER_PACKS):
            return redirect(url_for("setup_curriculum"))
        return redirect(url_for("index"))
    return render_template("setup.html", chatgpt=_chatgpt_login_status(), result={"ok": False, "error": f"Saved, but couldn't connect: {error}"})


@app.route("/")
def index():
    """R4: picker-only, unconditionally -- no subject/controller logic here at
    all, so a long-lived cookie with a stale subject key (a past dev test, a
    prior day's session, or a server restart that wiped _controllers/_turn_logs
    while the cookie survived) can never silently resume into a quiz. The
    actual lesson view lives at /learn now."""
    learner_uuid = session.get("learner_uuid")
    if not learner_uuid:
        learner_uuid = str(uuid.uuid4())
        session["learner_uuid"] = learner_uuid
    return render_template(
        "subjects.html", subjects=SUBJECTS, subject_groups=SUBJECT_GROUPS,
        subjects_progress=_subjects_progress(learner_uuid),
    )


@app.route("/learn")
def learn():
    """R4: everything index() used to do AFTER the subject-chosen check,
    moved here unchanged. Reached only via /choose, /answer's non-htmx
    redirect, or /parent/ack's resume redirect -- never a bare picker miss."""
    learner_uuid = session.get("learner_uuid")
    if not learner_uuid:
        learner_uuid = str(uuid.uuid4())
        session["learner_uuid"] = learner_uuid

    subject = session.get("subject")
    if subject not in SUBJECTS:
        # No topic chosen (or a stale cookie) -- the picker is the only safe place to send this.
        return redirect(url_for("index"))

    with _turn_lock(learner_uuid):
        # Again under the lock: a turn that just finished may have frozen.
        if _freeze_status(learner_uuid) == "frozen":
            return redirect(url_for("frozen"))
        # Only a lesson a parent started. A controller alone is not enough: the
        # safety check of text from an old page builds one too (_screen_unscored).
        if not _parent_started_lesson(learner_uuid):
            return redirect(url_for("index"))  # a parent starts it from the picker
        if _alert_waiting():  # someone else's: not this child's handoff screen
            return _ask_a_grown_up()
        ctrl = _get_or_create_controller(learner_uuid, subject)
        is_first_turn = ctrl.state == FSMState.SESSION_START.value
        result = ctrl.step(None) if is_first_turn else None

    if ctrl.state == FSMState.ESCALATION_FREEZE.value:
        # Absorbing state — every child-facing render goes to the frozen page,
        # not just the turn that triggered it (A8).
        return redirect(url_for("frozen"))

    if ctrl.is_terminal:
        # A stale GET on an already-ended session (browser back after Stop, a
        # bookmarked /learn link, a plain refresh) previously fell straight
        # through to the live-turn render below with no question to show and
        # no answer to accept -- the goodbye message next to a still-live
        # input box + Help/Stop buttons a maintainer screenshot flagged
        # 2026-08-12. The done screen is the only sensible landing here; the
        # POST /answer and first-turn paths already redirect there the same
        # way on the turn that actually ends the session.
        _done_messages.setdefault(learner_uuid, _last_messages.get(learner_uuid) or "Session ended.")
        return redirect(url_for("done"))

    # U-35: the assent/transparency lines only ever appear on this first turn
    # (session.py bundles them into the SESSION_START->PRESENT text) -- flag it
    # so the template can give them distinct visual treatment.
    if result is not None:
        _log_turn(learner_uuid, "Mentar", result.text)
        _last_messages[learner_uuid] = result.message
        if result.done:
            _done_messages[learner_uuid] = result.text or "All done!"
            return redirect(url_for("done"))
        if result.escalated:
            return redirect(url_for("frozen"))

    # Re-display the last Mentar turn from the log (don't call step again).
    # R12-fix2: current_mastery now comes from _turn_context (inside the htmx
    # swap target) — no separate kwarg, or the two copies could disagree.
    return render_template(
        "learner.html", subject_label=SUBJECTS[subject]["label"],
        **_turn_context(learner_uuid, ctrl, is_first_turn=is_first_turn),
    )


@app.route("/choose", methods=["GET", "POST"])
def choose():
    """Subject picker: GET shows the topics, POST selects one and starts it."""
    if request.method == "POST":
        subject = request.form.get("subject")
        if subject in SUBJECTS:
            session["subject"] = subject
            _parent_started.add(session.get("learner_uuid", ""))
            # Jump-to-topic (docs/design/topic_jump_and_practice.md): an optional
            # `topic` field pins the session to ONE concept. An invalid/stale
            # topic degrades to a normal guided session -- never a 500.
            topic = (request.form.get("topic") or "").strip()
            pinned = topic if topic in _SUBJECT_CURRICULA[subject] else None
            learner_uuid = session.get("learner_uuid", "")
            ctrl = _controllers.get(learner_uuid)
            # A frozen learner never reaches here (_stop_frozen_learners), so
            # no choice of topic can escape a freeze.
            #
            # Pop when the pin CHANGES (the live controller was built with the
            # old pin state) -- and also when a topic is re-chosen after its
            # session ENDED: the terminal controller would otherwise bounce
            # /learn straight back to /done, so tapping the same topic again
            # did nothing (found 2026-08-18, first re-jump after completion).
            # "Practise it again" is the feature's whole point. A LIVE session
            # already pinned to the same topic is left alone (a double-tap or
            # refresh must not reset progress).
            if pinned != session.get("pinned_node") or (
                ctrl is not None and ctrl.is_terminal
            ):
                # Terminal applies to the GUIDED case too: tapping the subject
                # card after /done used to bounce straight back to /done (the
                # only way onward was the done page's Start-again button). A
                # card tap is an explicit "start" intent either way.
                with _turn_lock(learner_uuid):
                    if _freeze_status(learner_uuid) == "frozen":
                        return redirect(url_for("frozen"))
                    _controllers.pop(learner_uuid, None)
            if pinned:
                session["pinned_node"] = pinned
            else:
                session.pop("pinned_node", None)
        return redirect(url_for("learn"))
    return render_template(
        "subjects.html", subjects=SUBJECTS, subject_groups=SUBJECT_GROUPS,
        subjects_progress=_subjects_progress(session.get("learner_uuid", "")),
    )


@app.route("/topics")
def topics():
    """Jump-to-topic list (docs/design/topic_jump_and_practice.md): every concept
    of one subject, in the template's authored (topological) order, each a one-tap
    pinned-session start. Built from _SUBJECT_CURRICULA, NOT from skill_state --
    the whole point is reaching topics never attempted yet. Child-facing page:
    deliberately not under _GROWN_UP_PREFIXES."""
    subject = request.args.get("subject") or ""
    if subject not in SUBJECTS:
        return redirect(url_for("choose"))
    learner_uuid = session.get("learner_uuid", "")
    store, db_id = _store_and_id(learner_uuid)
    mastery = {}
    if store and db_id is not None:
        mastery = {r["skill_id"]: r["p_mastery"] for r in store.all_skill_states(db_id)}
    # Group by strand (the sub-topic split the maintainer asked for,
    # 2026-08-20), preserving first-appearance order. Templates without
    # strands (pilot/practice) yield one anonymous group = the old flat list.
    groups: dict[str | None, list[dict]] = {}
    for nid, node in _SUBJECT_CURRICULA[subject].items():
        row = {"id": nid, "label": _display_name(nid),
               "band": mastery_band(mastery[nid]) if nid in mastery else None}
        groups.setdefault(node.get("strand"), []).append(row)
    return render_template(
        "topics.html", subject=subject, s=SUBJECTS[subject],
        topic_groups=list(groups.items()),
    )


@app.route("/answer", methods=["POST"])
def answer():
    # U-90: htmx (static/htmx.min.js, vendored) drives every submit of this
    # form. "HX-Request: true" marks an htmx-issued request; a normal browser
    # POST (JS disabled) carries no such header and gets the classic redirect
    # response instead — same routes/behaviour either way (U-14).
    hx = request.headers.get("HX-Request") == "true"

    learner_uuid = session.get("learner_uuid")
    if not learner_uuid:
        if hx:
            return "", 200, {"HX-Redirect": url_for("index")}
        return redirect(url_for("index"))
    if (_freeze_status(learner_uuid) != "clear"
            or learner_uuid not in _controllers or not _setup_is_complete()
            or not _parent_started_lesson(learner_uuid) or _alert_waiting()):
        return _answer_unscored(learner_uuid, hx)

    ctrl = _controllers.get(learner_uuid)
    if ctrl is None:
        return _answer_unscored(learner_uuid, hx)
    typed = _typed_text(request.form)
    if ctrl.is_terminal and needs_screening(typed):
        return _answer_unscored(learner_uuid, hx)

    lock = _turn_lock(learner_uuid)
    # "You can stop anytime" (U-11) has to survive this guard. A stop pressed
    # while a slow turn is in flight WAITS for that turn instead of being
    # dropped -- dropping a child's stop silently is not a trade we make for
    # tidiness. Everything else is a double-press and gets dropped.
    wants_stop = request.form.get("answer", "").strip().lower() in STOP_WORDS
    acquired = (lock.acquire(timeout=_stop_wait_seconds()) if wants_stop
                else lock.acquire(blocking=False))
    if not acquired:
        if typed != _inflight_text.get(learner_uuid) and needs_screening(typed):
            # Different words that the safety check would act on: wait.
            return _answer_unscored(learner_uuid, hx)
        # This learner already has a turn in flight (double-press). Do NOT step
        # the FSM again -- hand back the turn they are already looking at.
        app.logger.info("dropped a concurrent turn: this learner is already mid-turn")
        if hx:
            return _render_turn_fragment(learner_uuid, ctrl)
        return redirect(url_for("learn"))
    # set as soon as the lock is held (before the freeze check below, which reads the
    # database), so a second press of the same words is seen as one
    _inflight_text[learner_uuid] = typed
    if _controllers.get(learner_uuid) is not ctrl or _freeze_status(learner_uuid) != "clear":
        # Frozen, replaced or released while this request waited for the lock.
        _inflight_text.pop(learner_uuid, None)
        lock.release()
        return _answer_unscored(learner_uuid, hx)
    try:
        # R2.3: the answer-mode registry owns how the posted form composes into
        # the ONE string ctrl.step() accepts (e.g. fraction's num/den -> "n/d")
        # — one owned place instead of a type-specific if/elif here.
        answer_text = mode_for(ctrl.current_answer_type).compose(request.form)
        if needs_screening(typed) and not needs_screening(answer_text):
            answer_text = typed  # half a fraction composes to nothing: screen what was typed
        _log_turn(learner_uuid, "Child", answer_text)

        result = ctrl.step(answer_text)
        if result.text:
            _log_turn(learner_uuid, "Mentar", result.text)
        _last_messages[learner_uuid] = result.message
    finally:
        _inflight_text.pop(learner_uuid, None)
        lock.release()

    if result.escalated:
        if hx:
            return "", 200, {"HX-Redirect": url_for("frozen")}
        return redirect(url_for("frozen"))
    if result.done:
        _done_messages[learner_uuid] = result.text or "Well done — session complete!"
        if hx:
            return "", 200, {"HX-Redirect": url_for("done")}
        return redirect(url_for("done"))

    # Advancing: htmx swaps this fragment straight into hx-target="#turn-area"
    # (no page reload); a non-JS browser gets the usual full redirect+reload.
    # Same _turn.html partial as the full-page path (U-31 feedback/question
    # split + U-32 markdown-lite), so the two never visually disagree.
    if hx:
        return _render_turn_fragment(learner_uuid, ctrl)
    return redirect(url_for("learn"))


def _screening_subject() -> str:
    """A subject to safety-check text under. With every pack turned off there is none,
    and the text must still be checked: DEFAULT_SUBJECT then loads the pilot pack."""
    if DEFAULT_SUBJECT in SUBJECTS:
        return DEFAULT_SUBJECT
    return next(iter(SUBJECTS), DEFAULT_SUBJECT)


def _typed_text(form) -> str:
    """Everything the child typed, whichever widget it came from."""
    return "/".join(
        v for v in (form.get(k, "").strip()
                    for k in ("answer", "answer_whole", "answer_num", "answer_den")) if v
    )


def _answer_unscored(learner_uuid: str, hx: bool):
    """Text that cannot be scored as a turn: the server restarted, the model is
    unreachable, the session has ended, or another turn was still running.

    It is still the child's own words, so it goes through the safety check like
    any other turn. None of that needs a model.
    """
    subject = session.get("subject")
    if subject not in SUBJECTS:
        # Switched off since the page was loaded: screen it anyway.
        subject = _screening_subject()

    # Not composed by answer mode: the live question may want a different
    # widget from the one the child filled in, and nothing typed may be lost.
    typed = _typed_text(request.form)

    with _turn_lock(learner_uuid):
        status = _freeze_status(learner_uuid)
        if status == "frozen":
            _keep_text_typed_while_frozen(learner_uuid, typed)
            ctrl = None
        else:
            try:
                ctrl = _screen_unscored(learner_uuid, subject, typed)
            except Exception:
                if status != "unknown":
                    raise
                app.logger.error("could not screen text: database unreadable", exc_info=True)
                return _ask_a_grown_up()

    if ctrl is None or ctrl.state == FSMState.ESCALATION_FREEZE.value:
        target = url_for("frozen")
    elif ctrl.is_terminal:
        _done_messages.setdefault(learner_uuid, _last_messages.get(learner_uuid) or "Session ended.")
        target = url_for("done")
    elif not _parent_started_lesson(learner_uuid):
        target = url_for("index")  # screened; a lesson needs a parent to start it
    else:
        target = url_for("learn" if _setup_is_complete() else "setup")
    if hx:
        return "", 200, {"HX-Redirect": target}
    return redirect(target)


def _screen_unscored(learner_uuid: str, subject: str, typed: str) -> SessionController:
    """Under the learner's lock: safety-check ``typed`` without scoring it."""
    ended = _controllers.get(learner_uuid)
    if ended is not None and ended.is_terminal and needs_screening(typed):
        # A freeze only lasts on an open session, so start one.
        _controllers.pop(learner_uuid, None)
    ctrl = _get_or_create_controller(learner_uuid, subject)
    if ended is not None and ctrl is not ended:
        # A session opened only to hold a safety check: no parent started it, so
        # it must not go on as a lesson (the parent's PIN was for the one that ended).
        _parent_started.discard(learner_uuid)
    if ctrl.state == FSMState.SESSION_START.value:
        opening = ctrl.step(None)
        _log_turn(learner_uuid, "Mentar", opening.text)
        _last_messages[learner_uuid] = opening.message
    if typed:
        _log_turn(learner_uuid, "Child", typed)
        result = ctrl.step(typed) if typed.lower() in STOP_WORDS else ctrl.screen_only(typed)
        if result is not None and result.text:
            _log_turn(learner_uuid, "Mentar", result.text)
            _last_messages[learner_uuid] = result.message
    return ctrl


def _keep_text_typed_while_frozen(learner_uuid: str, typed: str) -> None:
    """A frozen lesson takes no input, but the parent still sees what was typed."""
    if not typed:
        return
    ctrl = _controllers.get(learner_uuid)
    if ctrl is not None and ctrl.state == FSMState.ESCALATION_FREEZE.value:
        ctrl.step(typed)
        return
    alert = alert_while_frozen(typed)
    store = session_id = db_id = None
    turn_index = 0
    try:
        store = _shared_store()
        db_id = _db_learner_id(learner_uuid)
        session_id = _freeze_session_id(store, db_id) if db_id is not None else None
        if session_id and db_id is not None:
            turn_index = store.max_turn_index_for_session(db_id, session_id) + 1
            store.write_transcript(db_id, session_id, turn_index, "learner", typed)
    except Exception:  # noqa: BLE001 -- the freeze holds either way
        app.logger.warning("could not keep text typed while frozen", exc_info=True)
    if alert is None:
        return
    trigger_class, severity, outcome = alert
    try:
        if store is None or db_id is None:
            raise LookupError("no learner to file the alert under")  # to the fallback file
        store.write_escalation(
            db_id, trigger_class, typed, severity=severity, session_id=session_id,
            turn_index=turn_index, session_outcome=outcome,
        )
    except Exception:  # noqa: BLE001 -- a disclosure is never silently dropped
        app.logger.warning("could not save an alert raised while frozen", exc_info=True)
        append_escalation_fallback(DB_PATH, trigger_class, severity, typed)


def _freeze_session_id(store: LearnerStore, db_id: int) -> str | None:
    """The session a freeze belongs to."""
    frozen = store.frozen_sessions(db_id)
    if frozen:
        return frozen[0]["id"]
    alerts = store.open_freeze_alerts(db_id)
    return alerts[-1]["session_id"] if alerts else None


# ── exam mode (NAPLAN-style practice tests; routes in web/naplan_routes.py) ──────────


def _exam_learner_uuid() -> str:
    learner_uuid = session.get("learner_uuid")
    if not learner_uuid:
        learner_uuid = str(uuid.uuid4())
        session["learner_uuid"] = learner_uuid
    return learner_uuid


def _exam_learner_id(learner_uuid: str) -> int:
    with _turn_lock(learner_uuid):
        db_id = _db_learner_id(learner_uuid)
        if db_id is None:
            db_id = _shared_store().create_learner(
                name=_learner_name(learner_uuid), year_level="pilot", country="GB",
                age_mode="parent_mediated",
            )
    _shared_store().assert_parent_mediated(db_id)
    return db_id


def _exam_parent_pin_error() -> str:
    """For pausing and resuming a test: "" when the posted PIN is right."""
    if not _pin_on() or not parent_pin.asks_for("pause"):
        return ""
    if not parent_pin.has_pin():
        return "A grown-up needs to choose a parent PIN first (Settings, Parent PIN)."
    typed = request.form.get("parent_pin", "").strip()
    if not typed:
        return "The parent PIN is needed."  # a blank box is not a wrong guess
    outcome, minutes = parent_pin.attempt(typed, _pin_source())
    return "" if outcome == "ok" else _pin_error_text(outcome, minutes)


def _exam_screen(learner_uuid: str, typed: str) -> bool:
    """The safety check for words typed into a test. True when the child is now frozen."""
    if needs_screening(typed):
        subject = session.get("subject")
        if subject not in SUBJECTS:
            subject = _screening_subject()
        with _turn_lock(learner_uuid):
            if _freeze_status(learner_uuid) == "frozen":  # typed in a tab left open: still told
                _keep_text_typed_while_frozen(learner_uuid, typed)
            else:
                _screen_unscored(learner_uuid, subject, typed)
    return _freeze_status(learner_uuid) == "frozen"


app.register_blueprint(create_naplan_blueprint(NaplanHooks(
    learner_uuid=_exam_learner_uuid,
    learner_id=_exam_learner_id,
    store=_shared_store,
    screen=_exam_screen,
    parent_pin_error=_exam_parent_pin_error,
    on_this_computer=lambda: _on_this_computer(),
    # writing has no practice pack of its own: it comes with the year's conventions pack
    available=lambda: [(y, d) for y in EXAM_YEARS for d in EXAM_DOMAINS
                       if f"au_naplan_year{y}_{'conventions' if d == 'writing' else d}" in SUBJECTS],
)))

@app.route("/speak", methods=["POST"])
def speak():
    """Read-aloud for browsers with no voice of their own (web/speech.py)."""
    audio = speech.synthesize(request.form.get("text", ""))
    if audio is None:
        return "", 404
    return Response(audio, mimetype="audio/wav", headers={"Cache-Control": "no-store"})

@app.route("/done")
def done():
    """U-70: celebration + a simple recap (questions tried, skills touched).
    Same store/session_responses shape already used by /parent -- no new
    store methods, no controller changes."""
    learner_uuid = session.get("learner_uuid", "")
    message = _done_messages.get(learner_uuid, "All done!")
    ctrl = _controllers.get(learner_uuid)
    store, db_id = _store_and_id(learner_uuid)
    recap = None
    if store and db_id is not None and ctrl is not None:
        responses = store.session_responses(db_id, ctrl.session_id)
        help_events = store.session_help_events(db_id, ctrl.session_id)
        recap = {
            "n_responses": len(responses),
            "n_correct": sum(1 for r in responses if r.get("scored") == 1),
            "n_help": len(help_events),
            "skills_touched": sorted(_display_name(sid) for sid in {r["skill_id"] for r in responses}),
        }
    return render_template("done.html", message=message, recap=recap)


@app.route("/frozen")
def frozen():
    """Child-facing view during ESCALATION_FREEZE (A8): the two fixed handoff
    messages ONLY — no verbatim trigger text, no resume/ack control. The parent
    resumes via /parent (typed URL only, never auto-navigated here) + /parent/ack
    (gated behind a typed confirm word)."""
    from mentar.safety.escalation import HANDOFF_MESSAGE_PRIMARY, HANDOFF_MESSAGE_SUPPORT

    learner_uuid = session.get("learner_uuid", "")
    status = _freeze_status(learner_uuid) if learner_uuid else "clear"
    if status == "unknown":
        return _ask_a_grown_up()
    if status != "frozen":
        return redirect(url_for("index"))
    # Every frozen page lands here, whichever tab raised it: stop any practice test's clock.
    try:
        db_id = _db_learner_id(learner_uuid)
        if db_id is not None:
            pause_open_exams(_shared_store(), db_id)
    except Exception:  # noqa: BLE001 -- the handoff page shows whatever happens here
        app.logger.warning("could not pause an open practice test", exc_info=True)
    return render_template(
        "frozen.html",
        handoff_primary=HANDOFF_MESSAGE_PRIMARY,
        handoff_support=HANDOFF_MESSAGE_SUPPORT,
    )


@app.route("/settings")
def settings():
    """R5: voice picker + the relocated theme picker. Purely static -- the
    voice list is client-side only (speechSynthesis.getVoices() can't be
    queried server-side), so this route has no controller/session logic."""
    return render_template("settings.html")


# Theme names must match the [data-theme] blocks in style.css AND theme.js's
# THEMES registry. Only the gallery needs them server-side (the real picker
# renders from the JS registry), so this stays a plain list rather than a
# second source of truth: tests/web/test_theme_tokens.py checks the CSS side,
# and the gallery smoke test checks this list resolves.
_GALLERY_THEMES = ("light", "dark", "ocean", "space", "forest", "sunshine")


@app.route("/gallery")
def gallery():
    """DEV-ONLY theme gallery (2026-08-14): every component on one page so a
    theme review is one screenshot instead of five screens.

    Gated behind MENTAR_DEV_GALLERY=1 and 404s otherwise -- it is a design
    tool, and a family's install should never be able to reach a page full of
    fake questions and fake feedback. Read at request time (not import time)
    so a test can toggle it without reimporting the module.

    The theme comes from ?theme= and is stamped server-side by the template,
    so a headless screenshot needs no JS interaction. An unknown name falls
    back to light rather than rendering an unstyled page."""
    if os.environ.get("MENTAR_DEV_GALLERY") != "1":
        return ("Not found", 404)
    theme = request.args.get("theme", "light")
    if theme not in _GALLERY_THEMES:
        theme = "light"
    # Question pictures are fed from the REAL renderers (visual-first,
    # 2026-08-21), never hand-typed into the template: a review page showing art
    # the engine cannot actually produce certifies a UI that does not exist --
    # the same defect test_seeds_match_their_generator exists to catch.
    from mentar.engine.itemgen import _fraction_bar
    from mentar.engine.visuals import clock_face, grid_shape
    _l_shape = {(x, y) for x in range(4) for y in range(3)} - {(3, 0), (3, 1)}
    question_visuals = [
        ("fraction bar — 1 of 5 (unit fractions)", _fraction_bar(1, 5, summary=False)),
        ("grid shape — count the shaded squares", grid_shape(_l_shape, 4, 3)),
        # Clock A and C side by side: the dial size is a MAINTAINER CHOICE and it
        # cannot be made from terminal output, only from a real render at real
        # font size in a real theme. Both stay here until that call is made.
        ("clock — style A (radius 6, compact)", clock_face(4, 30, 6)),
        ("clock — style C (radius 7, larger dial)", clock_face(4, 30, 7)),
    ]
    return render_template("gallery.html", theme=theme, theme_names=_GALLERY_THEMES,
                           question_visuals=question_visuals)


@app.route("/settings/llm-status")
def settings_llm_status():
    """R7.2: a short-timeout reachability check against the SAME endpoint the
    app's own LLM calls resolve to (_LLM_STATUS_ENDPOINT, from
    config/inference.yaml or the env fallback -- local or remote, one config,
    one truth) -- via the same _probe_llm_backend the setup gate uses, so the
    two can never disagree about what "working" means."""
    if _LLM_STATUS_ENDPOINT is None:
        # In-process llamacpp (or an unprobeable backend): there is no HTTP
        # endpoint to check -- report that honestly instead of green/red.
        return jsonify({
            "ok": None,
            "model": None,
            "base_url": None,
            "latency_ms": 0,
            "error": "In-process model -- no HTTP endpoint to check.",
        })

    # deep=True: prove the configured MODEL generates, not just that a server
    # answers -- an unloaded model showed green before (2026-08-14).
    ok, latency_ms, error = _probe_llm_backend(_LLM_STATUS_ENDPOINT, deep=True)
    return jsonify({
        "ok": ok,
        "model": _LLM_STATUS_ENDPOINT["model"],
        "base_url": _LLM_STATUS_ENDPOINT["base_url"],
        "latency_ms": latency_ms,
        "error": error,
        "checked_at": time.strftime("%H:%M:%S"),
    })


def _load_packs_manifest() -> list[dict]:
    data = json.loads(_PACKS_MANIFEST_PATH.read_text(encoding="utf-8"))
    return data.get("packs", [])


def _is_safe_path_component(name: str) -> bool:
    """Defense in depth: pack "dir"/file "name" values come from packs.json (repo-
    controlled, not directly user-supplied), but they still end up in filesystem
    paths -- reject anything that isn't a plain single path segment before it's
    ever joined onto a real path, same discipline as the checksum verification
    below (never trust, always verify, even a source we mostly control)."""
    return bool(name) and "/" not in name and "\\" not in name and name not in (".", "..")



def _all_packs_with_state() -> list[dict]:
    """R10: every in-repo curriculum pack (discovered template), with its current
    on/off state -- INCLUDING disabled ones (which SUBJECTS excludes), so the
    Settings toggle list can show them for re-enabling. `enabled` reflects the
    live _ENABLED_PACKS set (updated on toggle); whether that state is actually
    APPLIED to the picker waits for the next restart (discovery is at startup).

    Sort is Country -> Grade -> Subject (maintainer ask 2026-08-12, matching how
    the Settings page groups them): country groups form at the JS layer, so the
    ordering here only needs grade-then-subject within a country.
    """
    out = []
    for path in _discover_template_paths():
        try:
            meta = load_template_meta(path)
            key = derive_subject_key(path, meta)
        except Exception:
            continue  # a malformed template shouldn't break the whole listing
        out.append({
            "key": key,
            "label": meta["label"] or key,
            "description": meta["description"] or "",
            "country": meta["country"],
            "year_level": meta["year_level"],
            "subject": meta["subject"] or "",
            "section": meta["section"],
            "enabled": key in _ENABLED_PACKS,
        })
    out.sort(key=lambda p: (p["country"] or "", _grade_sort_key(p["year_level"]), p["subject"], p["key"]))
    return out


@app.route("/settings/curricula")
def curricula_list():
    """R10: list every in-repo pack with its on/off state, for the Settings
    toggle UI. Local-disk only, no network.

    `active_countries` is sent separately from the per-pack `enabled` flags: since
    2026-08-15 a country can be switched on with nothing chosen under it yet, so the
    UI cannot infer the master switch from "any pack enabled" without flipping itself
    off in front of the parent who just turned it on.
    """
    return jsonify({
        "curricula": _all_packs_with_state(),
        "active_countries": sorted(_ACTIVE_COUNTRIES),
        "country_names": COUNTRY_NAMES,
    })


def _apply_pack_change() -> tuple[bool, str]:
    """Persist the enabled set and re-scan the curriculum LIVE.

    Returns (ok, error). A newly-enabled pack is validated by the scan, so a broken
    template is reported into the toggle's own response rather than taking the whole
    app down -- and the change is rolled back so the family is never left with a
    curriculum that cannot load.
    """
    # The last state that LOADED. Not set(_ENABLED_PACKS): every caller has already
    # added/removed its keys there, so "rolling back" to it re-saved the broken set,
    # the second reload raised too, and the parent got a 500 with SUBJECTS half-
    # cleared. A successful scan leaves the two sets equal; only the caller's edit
    # differs.
    before = set(SUBJECTS)
    _save_enabled_packs(_ENABLED_PACKS)
    try:
        _reload_curricula()
    except Exception as exc:  # noqa: BLE001 -- a bad template must not 500 the page
        _ENABLED_PACKS.clear()
        _ENABLED_PACKS.update(before)
        _save_enabled_packs(_ENABLED_PACKS)
        _reload_curricula()
        return False, f"That curriculum could not be loaded, so nothing changed: {exc}"
    return True, ""


@app.route("/settings/curricula/<key>/<action>", methods=["POST"])
def curricula_toggle(key, action):
    """R10: enable/disable one in-repo pack. Updates the gitignored
    pack_state.json AND the in-memory _ENABLED_PACKS so the listing reflects it
    at once.

    The picker updates LIVE too -- no restart. This said "the picker itself
    updates on the next restart (discovery is scan-once-at-startup)", which was
    true when R10 landed but stopped being true when R9's live reload went in:
    _apply_pack_change() below calls _reload_curricula(), and this handler has
    been returning restart_required=False the whole time. Verified 2026-08-16 by
    toggling a pack and re-reading /choose in the same process: the subject
    disappears and reappears immediately."""
    if action not in ("enable", "disable"):
        return jsonify({"ok": False, "error": "unknown action"}), 404
    known = {p["key"] for p in _all_packs_with_state()}
    if key not in known:
        return jsonify({"ok": False, "error": "unknown curriculum"}), 404

    if action == "disable":
        _ENABLED_PACKS.discard(key)
    else:
        _ENABLED_PACKS.add(key)
    ok, err = _apply_pack_change()
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True, "enabled": key in _ENABLED_PACKS, "restart_required": False})


@app.route("/settings/curricula/country/<country>/<action>", methods=["POST"])
def curricula_toggle_country(country, action):
    """The country-level master switch behind the Settings curriculum tabs
    (maintainer ask 2026-08-14: one tab per country, its on/off switch first,
    grades under it). Server-side because a country holds up to 25 packs --
    one call and ONE state-file write, not 25 POSTs and 25 writes from the
    browser. `country` is the group name the listing groups by, so the
    country-less pilot/practice packs are addressed as "General".
    """
    if action not in ("enable", "disable"):
        return jsonify({"ok": False, "error": "unknown action"}), 404
    keys = [p["key"] for p in _all_packs_with_state() if (p["country"] or "General") == country]
    if not keys:
        return jsonify({"ok": False, "error": "unknown country"}), 404

    # Turning a country ON deliberately enables NOTHING beneath it (maintainer,
    # 2026-08-15: "the parent will turn on what they want"). Bulk-enabling all ~25
    # packs made the switch a chore generator -- a parent then had to hunt through
    # every year and subject turning off the ones they did not want, which is the
    # opposite of what a master switch is for. OFF still clears the whole country,
    # because "none of this" IS a single intent worth one click.
    changed = 0
    if action == "disable":
        changed = sum(1 for k in keys if k in _ENABLED_PACKS)
        _ENABLED_PACKS.difference_update(keys)
        _ACTIVE_COUNTRIES.discard(country)
    else:
        _ACTIVE_COUNTRIES.add(country)
    ok, err = _apply_pack_change()
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({
        "ok": True, "enabled": action == "enable",
        # `count` is how many of this country's packs are ON AFTER the change (0 right
        # after enabling, by design); `changed` is how many actually flipped.
        "count": sum(1 for k in keys if k in _ENABLED_PACKS),
        "changed": changed,
        "restart_required": False,
    })


@app.route("/settings/curriculum-packs")
def curriculum_packs():
    """R8 (dormant): list downloadable REMOTE packs (curriculum/packs.json) with
    install status -- empty today (every authored pack ships in-repo and is
    toggled via /settings/curricula instead). Local-disk only, no network."""
    packs = []
    for p in _load_packs_manifest():
        if not _is_safe_path_component(p.get("dir", "")):
            continue
        installed = (_TEMPLATES_DIR / p["dir"]).exists()
        packs.append({
            "id": p["id"], "label": p["label"], "description": p["description"],
            "licence": p["licence"], "installed": installed,
        })
    return jsonify({"packs": packs})


@app.route("/settings/curriculum-packs/<pack_id>/install", methods=["POST"])
def install_curriculum_pack(pack_id):
    """R8: fetch every file for one pack over HTTPS from the ONE pinned base URL,
    verify EVERY file's sha256 against the manifest BEFORE any write happens
    (all-or-nothing -- a checksum mismatch on file 2 must not leave file 1
    written), then copy into curriculum/templates/<dir>/. Content is markdown/
    YAML template data, parsed by the existing yaml.safe_load path elsewhere --
    never executed. Restart is required for the new pack to appear in the
    picker (R3.1's auto-discovery scans once at startup, not per-request)."""
    import hashlib
    import urllib.request

    pack = next((p for p in _load_packs_manifest() if p.get("id") == pack_id), None)
    if pack is None:
        return jsonify({"ok": False, "error": "unknown pack"}), 404
    if not _is_safe_path_component(pack.get("dir", "")):
        return jsonify({"ok": False, "error": "invalid pack manifest entry"}), 500

    dest_dir = _TEMPLATES_DIR / pack["dir"]
    if dest_dir.exists():
        return jsonify({"ok": False, "error": "already installed"}), 400

    downloaded: dict[str, bytes] = {}
    for f in pack.get("files", []):
        if not _is_safe_path_component(f.get("name", "")):
            return jsonify({"ok": False, "error": "invalid pack manifest entry"}), 500
        url = f"{_PACKS_BASE_URL}/curriculum/remote_packs/{pack['dir']}/{f['name']}"
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310 -- pinned base, HTTPS only
                content = resp.read()
        except Exception as exc:
            return jsonify({"ok": False, "error": f"download failed for {f['name']}: {exc}"}), 502
        digest = hashlib.sha256(content).hexdigest()
        if digest != f["sha256"]:
            return jsonify({"ok": False, "error": f"checksum mismatch for {f['name']}"}), 502
        downloaded[f["name"]] = content

    # Every file verified -- now write. Nothing was written above; a failure at
    # any point before this line leaves the local filesystem untouched.
    dest_dir.mkdir(parents=True, exist_ok=True)
    for name, content in downloaded.items():
        (dest_dir / name).write_bytes(content)

    return jsonify({"ok": True, "restart_required": True})


@app.route("/settings/curriculum-packs/<pack_id>/uninstall", methods=["POST"])
def uninstall_curriculum_pack(pack_id):
    """R8: removes the pack's curriculum/templates/<dir>/ so it stops being
    discovered -- the child's skill_state DB rows for that pack's node ids are
    a SEPARATE table, keyed by skill_id, never touched by this (preserve-by-
    default, no code needed beyond simply not touching the DB). A future,
    separate, harder-to-reach "also erase this child's history" action is
    explicitly NOT built here (REMAINDER_PLAN.md R8.1)."""
    import shutil

    pack = next((p for p in _load_packs_manifest() if p.get("id") == pack_id), None)
    if pack is None:
        return jsonify({"ok": False, "error": "unknown pack"}), 404
    if not _is_safe_path_component(pack.get("dir", "")):
        return jsonify({"ok": False, "error": "invalid pack manifest entry"}), 500

    dest_dir = _TEMPLATES_DIR / pack["dir"]
    if not dest_dir.exists():
        return jsonify({"ok": False, "error": "not installed"}), 400

    shutil.rmtree(dest_dir)
    return jsonify({"ok": True, "restart_required": True})


_MD_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_MD_ITALIC_RE = re.compile(r"\*(.+?)\*")
# A workstream (2026-08-10): fenced ```...``` blocks are the ONE house convention for
# ASCII diagrams (curriculum/visual_scaffolds/*.md, help prompts) -- everything else in
# markdown-lite stays a 4-tag whitelist, but a fence's content must render in a
# monospace <pre>, not fall through to the proportional-font prose path (that was the
# actual root cause of "diagrams look broken" -- this function had no fence handling at
# all, so a model that copied a scaffold's fenced exemplar produced literal backticks
# wrapped around misaligned ASCII in the child's browser). Optional language tag after
# the opening ``` (e.g. "```text") is accepted and discarded, though nothing in this
# codebase's own scaffolds currently uses one.
_FENCE_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)


def _render_markdown_lite(text: str) -> str:
    """U-32: HTML-escape first (the security property), then insert ONLY 5
    whitelisted tags (<strong>/<em>/<ul>/<li>/<pre>) over the now-safe text --
    no third-party markdown lib, no other tag ever gets emitted. Fenced
    ```...``` blocks are extracted FIRST (before the per-line bullet/bold/
    italic pass, which must never run across a fence's own content) and
    rendered as a single <pre class="ascii-art"> block; everything outside a
    fence goes through the original line-by-line treatment. Bullet markers
    are stripped line-by-line BEFORE the bold/italic regexes run so a leading
    "* " (bullet) is never mistaken for an italic delimiter; bold (**x**) is
    substituted before italic (*x*) so a bold span's stars are consumed first.
    Segments are joined WITHOUT a "\\n" between block tags (<ul>/<li>/</ul>/
    <pre>) -- .question uses white-space:pre-wrap, so a raw newline next to a
    block element would render as a stray visible gap; "\\n" is only kept
    between two genuine prose lines, to preserve intentional line breaks.
    Safe to mark `| safe` in Jinja: every character that reaches an HTML tag
    boundary either came from escape() or from a literal string in this
    function, never from unescaped model/generator output -- fence content is
    already inside `escaped` (the whole input is escaped up front, before
    fence extraction), so wrapping it in <pre> needs no separate escaping."""
    escaped = str(escape(text))
    segments: list[tuple[bool, str]] = []  # (is_block_markup, content)
    in_list = False

    def _process_prose(chunk: str) -> None:
        nonlocal in_list
        for line in chunk.split("\n"):
            stripped = line.strip()
            is_bullet = stripped.startswith("* ") or stripped.startswith("- ")
            content = stripped[2:] if is_bullet else line
            content = _MD_BOLD_RE.sub(r"<strong>\1</strong>", content)
            content = _MD_ITALIC_RE.sub(r"<em>\1</em>", content)
            if is_bullet:
                if not in_list:
                    segments.append((True, "<ul>"))
                    in_list = True
                segments.append((True, f"<li>{content}</li>"))
            else:
                if in_list:
                    segments.append((True, "</ul>"))
                    in_list = False
                segments.append((False, content))

    pos = 0
    for m in _FENCE_RE.finditer(escaped):
        _process_prose(escaped[pos:m.start()])
        if in_list:
            segments.append((True, "</ul>"))
            in_list = False
        fence_body = m.group(1).rstrip("\n")
        segments.append((True, f'<pre class="ascii-art">{fence_body}</pre>'))
        pos = m.end()
    _process_prose(escaped[pos:])
    if in_list:
        segments.append((True, "</ul>"))

    result = ""
    prev_is_block = None
    for is_block, s in segments:
        if result and not is_block and prev_is_block is False:
            result += "\n"
        result += s
        prev_is_block = is_block
    return result


def _wrap_label(label: str, max_chars: int = 16, max_lines: int = 3) -> list[str]:
    """R2.4: greedy word-wrap for the concept-graph SVG labels -- never cuts a
    word mid-way (a longer-than-max_chars word gets its own line, kept whole).
    Truncates to max_lines with a trailing "…" only when words were actually
    dropped. The full label is still shown via the node's hover tooltip."""
    if not label or label.isspace():
        return [""]
    words = label.split()
    if not words:
        return [""]
    lines = []
    current_line = ""
    for word in words:
        if not current_line:
            current_line = word
        elif len(current_line) + 1 + len(word) <= max_chars:
            current_line += " " + word
        else:
            lines.append(current_line)
            current_line = word
    if current_line:
        lines.append(current_line)
    if len(lines) > max_lines:
        truncated = lines[:max_lines]
        last_line = truncated[-1]
        if not last_line.endswith("…"):
            truncated[-1] = last_line + "…"
        return truncated
    return lines


# Concept-map geometry, in PX -- the SVG's user units ARE px (viewBox width ==
# the svg's own px width), so a label's font size and a node's horizontal slot
# are directly comparable. 2026-08-14: they were not. The layout used a 0-100
# percentage x-axis, which made the two uncoupled -- a 4-node row gave each node
# 20 units while a 16-char label at font-size 3.1 needed ~27, so labels
# overlapped their neighbours (maintainer screenshot: "Plural formsRhyming
# wordsSimple synonyms..."), and the height, in those same 0-100 units, forced a
# near-square box with a screenful of whitespace under a shallow graph.
# _GRAPH_LABEL_PX / _GRAPH_NODE_R / _GRAPH_LINE_H must match style.css's
# .graph-node-label font-size and the values the template renders (both take
# them from this layout, except the font size, which CSS owns).
_GRAPH_COL_W = 184       # horizontal slot per node
_GRAPH_ROW_GAP = 22      # vertical gap between a row's deepest label and the next row
_GRAPH_NODE_R = 13
_GRAPH_LABEL_PX = 13     # keep in sync with .graph-node-label's font-size
_GRAPH_LINE_H = 16       # wrapped-label line height
_GRAPH_LABEL_TOP = 12    # circle edge -> first label baseline
_GRAPH_CHAR_W = 0.58     # em-width upper bound for the UI sans font
_GRAPH_LABEL_MAX_CHARS = int((_GRAPH_COL_W - 14) / (_GRAPH_LABEL_PX * _GRAPH_CHAR_W))


def _compute_graph_layout(curriculum: dict, node_pct: dict[str, int]) -> dict:
    """U-40/U-41: an owned layered layout for the concept-graph map -- no
    graph library. Works for any curriculum (node count/edges not hardcoded):
    level(n) = 0 if no prereqs, else 1 + max(level(prereq)); nodes in the same
    level sit on one row, one _GRAPH_COL_W-wide slot each, the row centred.
    Coordinates are px in a content-sized viewBox, so labels wrap to a slot that
    genuinely fits them and the box is only as tall as the graph is deep."""
    levels: dict[str, int] = {}

    def _level(nid: str, seen: frozenset[str] = frozenset()) -> int:
        if nid in levels:
            return levels[nid]
        if nid in seen:  # a cycle would infinite-loop; validate_or_raise already
            return 0     # rejects cyclic templates at startup, this is a safety net
        prereqs = [p for p in curriculum.get(nid, {}).get("prerequisites", []) if p in curriculum]
        lvl = 0 if not prereqs else 1 + max(_level(p, seen | {nid}) for p in prereqs)
        levels[nid] = lvl
        return lvl

    for node_id in curriculum:
        _level(node_id)

    by_level: dict[int, list[str]] = {}
    for node_id, lvl in levels.items():
        by_level.setdefault(lvl, []).append(node_id)
    for row in by_level.values():
        row.sort()

    widest_row = max((len(r) for r in by_level.values()), default=1)
    width = max(widest_row, 2) * _GRAPH_COL_W
    label_dy = _GRAPH_NODE_R + _GRAPH_LABEL_TOP  # circle centre -> first baseline
    wrapped = {
        nid: _wrap_label(curriculum[nid].get("label", nid), max_chars=_GRAPH_LABEL_MAX_CHARS)
        for nid in curriculum
    }
    # Each row is only as tall as ITS tallest label needs -- a fixed row height
    # sized for the 3-line worst case padded every single-line row with dead
    # space (the pilot's 7-level chain came out 368x711, a tall empty strip).
    row_top: dict[int, float] = {}
    _top = 0.0
    for lvl in sorted(by_level):
        row_top[lvl] = _top
        max_lines = max(len(wrapped[nid]) for nid in by_level[lvl])
        _top += _GRAPH_NODE_R * 2 + _GRAPH_LABEL_TOP + max_lines * _GRAPH_LINE_H + _GRAPH_ROW_GAP

    pos: dict[str, tuple[float, float]] = {}
    nodes = []
    bottom = 0.0
    for lvl in sorted(by_level):
        row = by_level[lvl]
        for i, node_id in enumerate(row):
            # Centre each row: a 2-node row over a 4-node row stays centred
            # rather than bunching at the left.
            x = width / 2 + (i - (len(row) - 1) / 2) * _GRAPH_COL_W
            y = row_top[lvl] + _GRAPH_NODE_R + 4
            pos[node_id] = (x, y)
            pct = node_pct.get(node_id)
            status = "not_started" if pct is None else ("mastered" if is_mastered(pct / 100) else "learning")
            band = mastery_band(pct / 100)["label"] if pct is not None else "not started yet"
            label = curriculum[node_id].get("label", node_id)
            lines = wrapped[node_id]
            nodes.append({
                "id": node_id,
                "label": label,
                "label_lines": lines,
                "x": round(x, 1), "y": round(y, 1),
                "pct": pct or 0, "status": status, "band": band,
            })
            # Deepest ink under this node: last label baseline + descender.
            bottom = max(bottom, y + label_dy + (len(lines) - 1) * _GRAPH_LINE_H + 5)

    edges = []
    for node_id, node in curriculum.items():
        x2, y2 = pos[node_id]
        for prereq in node.get("prerequisites", []):
            if prereq not in pos:
                continue
            x1, y1 = pos[prereq]
            edges.append({"x1": round(x1, 1), "y1": round(y1, 1), "x2": round(x2, 1), "y2": round(y2, 1)})

    return {
        "nodes": nodes,
        "edges": edges,
        "width": width,
        # Content-sized: the box ends just below the deepest label, so a
        # one-level graph is a short band, not a tall empty square.
        "height": round(bottom + 6),
        # The template renders these rather than repeating the constants.
        "node_r": _GRAPH_NODE_R,
        "label_dy": label_dy,
        "line_h": _GRAPH_LINE_H,
    }


@app.route("/restart", methods=["POST"])
def restart():
    """Start a genuinely new session after the last one ended.

    2026-08-15 (maintainer): "when stopped... I can see progress but can't start
    again." The Done page's "Start again" pointed at /learn, but the ENDED controller
    was still cached, so /learn saw is_terminal and redirected right back to /done --
    the button was a loop onto its own page. The only escape was picking a DIFFERENT
    subject, since that is the one case _get_or_create_controller discards the
    controller; same subject kept the dead one forever. A child cannot be expected to
    find that.

    Ending a session has to actually be undoable, so drop the per-learner turn state
    and let /learn build a fresh controller. Nothing durable is touched: mastery,
    transcripts and escalations live in the DB and are keyed by learner, not session.
    """
    learner_uuid = session.get("learner_uuid")
    if not learner_uuid:
        return redirect(url_for("index"))

    with _turn_lock(learner_uuid):
        # A freeze is NOT the child's to clear -- it needs a parent (SAFETY §3.3).
        if _freeze_status(learner_uuid) == "frozen":
            return redirect(url_for("frozen"))
        _controllers.pop(learner_uuid, None)
        _turn_logs.pop(learner_uuid, None)
        _done_messages.pop(learner_uuid, None)
        _last_messages.pop(learner_uuid, None)
    _parent_started.add(learner_uuid)

    # The subject may have been switched off in Settings while they were finishing.
    if session.get("subject") not in SUBJECTS:
        return redirect(url_for("index"))
    return redirect(url_for("learn"))


@app.route("/progress")
def progress():
    """R3.2: a year/subject switcher (?subject=<key>) on top of the concept
    map + skill list -- the star-card list is now FILTERED to the selected
    subject's own node ids (was: every subject's skill_state rows mixed into
    one undifferentiated list, a real defect exposed once the AU templates
    added a second/third curriculum's worth of nodes)."""
    learner_uuid = session.get("learner_uuid", "")
    requested = request.args.get("subject")
    subject = requested if requested in SUBJECTS else (session.get("subject") or DEFAULT_SUBJECT)

    store, db_id = _store_and_id(learner_uuid)
    skill_states = store.all_skill_states(db_id) if (store and db_id is not None) else []
    curriculum = _SUBJECT_CURRICULA.get(subject, {})
    # Convert sqlite3.Row to plain dicts, filtered to THIS subject's nodes only.
    skills = [dict(r) for r in skill_states if r["skill_id"] in curriculum]
    for s in skills:
        s["display_name"] = _display_name(s["skill_id"])
        s["band"] = mastery_band(s["p_mastery"])
    node_pct = {s["skill_id"]: int(s["p_mastery"] * 100) for s in skills}
    graph = _compute_graph_layout(curriculum, node_pct) if curriculum else None

    return render_template(
        "progress.html", skills=skills, graph=graph,
        subject=subject, subjects=SUBJECTS, subject_groups=SUBJECT_GROUPS,
        subjects_progress=_subjects_progress(learner_uuid),
    )


def _on_this_computer() -> bool:
    """Seeing other learners is for the computer running Mentar only -- even
    with --expose-admin, which was only ever one browser's own learner."""
    return (request.remote_addr or "") in _LOOPBACK


def _requested_learner(values) -> int | None:
    """The learner the parent picked, else this browser's own. None if neither,
    abort(403) for someone else's from another device."""
    own_uuid = session.get("learner_uuid", "")
    own = _db_learner_id(own_uuid) if own_uuid else None
    picked = values.get("learner", type=int)
    if picked is None or picked == own:
        return own
    if not _on_this_computer():
        abort(403)
    return picked if _shared_store().get_learner(picked) else None


def _uuids_for(db_id: int) -> list[str]:
    """Browsers with something in memory for this learner."""
    learner = _shared_store().get_learner(db_id)
    if learner is None:
        return []
    return [u for u in {*_controllers, *_db_learner_ids} if _learner_name(u) == learner["name"]]


@app.route("/parent")
def parent():
    from mentar.safety.escalation import HANDOFF_MESSAGE_PRIMARY

    store = _shared_store()
    db_id = _requested_learner(request.args)
    uuids = _uuids_for(db_id) if db_id is not None else []
    ctrl = next((_controllers[u] for u in uuids if u in _controllers), None)
    live_freeze = ctrl is not None and ctrl.state == FSMState.ESCALATION_FREEZE.value

    alerts: list = []
    frozen_ids: list[str] = []
    session_id = ctrl.session_id if ctrl is not None else None
    turns: list[dict] = []
    skill_states: list[dict] = []
    session_summary: dict = {}
    answers: list[dict] = []
    escalations: list[dict] = []
    if db_id is not None:
        alerts = store.open_freeze_alerts(db_id)
        frozen_ids = [r["id"] for r in store.frozen_sessions(db_id)]
        # An alert whose checkpoint write failed still names its session.
        frozen_ids += [
            a["session_id"] for a in alerts
            if a["session_id"] and a["session_id"] not in frozen_ids
        ]
        if frozen_ids:
            session_id = frozen_ids[0]
        elif session_id is None:
            latest = store.get_open_session(db_id) or store.get_latest_session(db_id)
            session_id = latest["id"] if latest else None
        escalations = store.learner_escalations(db_id)
        skill_states = [dict(r) for r in store.all_skill_states(db_id)]
        for s in skill_states:
            s["display_name"] = _display_name(s["skill_id"])
            s["band"] = mastery_band(s["p_mastery"])
        if session_id:
            turns = [
                {"role": _ROLE_DISPLAY.get(r["role"], r["role"]), "text": r["text"]}
                for r in store.transcript_for_session(db_id, session_id)
            ]
            answers = store.session_responses(db_id, session_id)
            for r in answers:
                r["display_name"] = _display_name(r["skill_id"])
            session_summary = {
                "n_responses": len(answers),
                "n_correct": sum(1 for r in answers if r.get("scored") == 1),
                "n_help": len(store.session_help_events(db_id, session_id)),
            }
    if not turns:
        turns = next((_turn_logs[u] for u in uuids if u in _turn_logs), [])

    learners = store.learner_overview() if _on_this_computer() else []
    for learner in learners:
        node = learner["node_id"]
        learner["topic"] = _display_name(node) if node else None
        # A freeze whose writes both failed exists only in memory.
        learner["paused"] = learner["paused"] or any(
            _learner_name(u) == learner["name"]
            and c.state == FSMState.ESCALATION_FREEZE.value
            for u, c in list(_controllers.items())
        )

    return render_template(
        "parent.html",
        pin_missing=(_pin_on() and not parent_pin.has_pin() and (
            "parent_ack" not in _PIN_SWITCHED
            or parent_pin.asks_for(_PIN_SWITCHED["parent_ack"]))),
        escalated=bool(alerts or frozen_ids or live_freeze),
        unsaved=live_freeze and not (alerts or frozen_ids),
        learner_id=db_id,
        alert_ids=[a["id"] for a in alerts],
        session_ids=frozen_ids,
        learners=learners if len(learners) > 1 else [],
        busy=request.args.get("busy"),
        failed=request.args.get("failed"),
        newer=request.args.get("newer"),
        handoff_msg=HANDOFF_MESSAGE_PRIMARY,
        turns=turns,
        escalations=escalations,
        skill_states=skill_states,
        session_summary=session_summary,
        answers=answers,
        logging_degraded=_escalation_fallback_log_nonempty(),
    )


def _escalation_fallback_log_nonempty() -> bool:
    """A15 — true when the escalation DB-write fallback sink has entries, meaning
    at least one escalation failed to persist to the DB and was only captured in
    the append-only escalation_fallback.log next to the DB file."""
    path = Path(DB_PATH).parent / "escalation_fallback.log"
    return path.exists() and path.stat().st_size > 0


# A8: the parent must type this word to acknowledge/resume — an honor-system-compatible
# minimum gate against an un-gated resume button (PIN gate is Phase 1, out of pilot scope).
PARENT_ACK_CONFIRM_WORD = "RESUME"


@app.route("/parent/ack", methods=["POST"])
def parent_ack():
    """Release a freeze. Needs no live controller: the database is changed in
    one transaction and the next request rebuilds from it."""
    action = "end" if request.form.get("action") == "end" else "resume"
    confirm = request.form.get("confirm", "").strip().upper()
    db_id = _requested_learner(request.form)
    if confirm != PARENT_ACK_CONFIRM_WORD or db_id is None:
        # No-op: wrong/missing confirm word acknowledges nothing and changes no state.
        return redirect(url_for("parent", learner=db_id))
    store = _shared_store()
    learner = store.get_learner(db_id)
    if learner is None:
        return redirect(url_for("parent"))
    lock = _lock_for(learner["name"])
    if not lock.acquire(timeout=_RELEASE_WAIT_SECONDS):
        return redirect(url_for("parent", learner=db_id, busy=1))
    try:
        live_freeze = any(
            u in _controllers and _controllers[u].state == FSMState.ESCALATION_FREEZE.value
            for u in _uuids_for(db_id)
        )
        if not (live_freeze or _db_frozen(store, db_id)):
            # An old form sent again: nothing to release, so touch nothing.
            return redirect(url_for("parent", learner=db_id))
        released = store.release_freeze(
            db_id,
            request.form.getlist("alert_id", type=int),
            request.form.getlist("session_id"),
            action,
        )
        if released:
            for learner_uuid in _uuids_for(db_id):
                _controllers.pop(learner_uuid, None)
                _turn_logs.pop(learner_uuid, None)
                _last_messages.pop(learner_uuid, None)
                _done_messages.pop(learner_uuid, None)
                if action == "resume":
                    _parent_started.add(learner_uuid)  # the parent is resuming it now
                else:
                    _parent_started.discard(learner_uuid)
    except Exception:  # noqa: BLE001 -- nothing was released; say so
        app.logger.error("freeze release failed", exc_info=True)
        return redirect(url_for("parent", learner=db_id, failed=1))
    finally:
        lock.release()

    own_uuid = session.get("learner_uuid", "")
    if not released:
        return redirect(url_for("parent", learner=db_id, newer=1))
    if not own_uuid or _db_learner_id(own_uuid) != db_id:
        return redirect(url_for("parent", learner=db_id))
    if action == "end":
        return render_template("done.html", message="Session ended. Thank you.")
    return redirect(url_for("learn"))


@app.route("/parent/seen", methods=["POST"])
def parent_alert_seen():
    """Mark an alert that froze nothing as read."""
    db_id = _requested_learner(request.form)
    alert_id = request.form.get("alert_id", type=int)
    if db_id is not None and alert_id is not None:
        _shared_store().mark_alert_seen(db_id, alert_id)
    return redirect(url_for("parent", learner=db_id))


# ── Helpers ───────────────────────────────────────────────────────────────────

# DB transcript role -> parent-facing display label.
_ROLE_DISPLAY = {"learner": "Child", "tutor": "Mentar", "system": "System"}


def _store_and_id(learner_uuid: str) -> tuple[LearnerStore | None, int | None]:
    db_id = _db_learner_id(learner_uuid)  # not the cache alone: empty after a restart
    return (None, None) if db_id is None else (_shared_store(), db_id)


# A coefficient is written implicitly in algebra, and these cards already do it:
# one real line reads "If a = 5y + 1 ... what is a + b - c? -> 5*y + 1", using
# BOTH notations six words apart. "5 × y" would have been a third one. Scoped to
# DIGIT-then-letter on purpose: collapsing a letter*letter (x*y -> xy) would read
# as a multi-letter name, which verify_numeric rejects outright. No generator
# emits var*var today (checked across every generator); this keeps it that way if
# one ever does.
_DISPLAY_IMPLICIT_MUL_RE = re.compile(r"(?<=[0-9])\s*\*\s*(?=[a-zA-Z])")
_DISPLAY_MUL_RE = re.compile(r"(?<=[0-9A-Za-z\)])\s*\*\s*(?=[0-9A-Za-z\(])")


def _display_mul(line: dict) -> dict:
    """Render `*` the way the card's own prose already writes multiplication:
    `5*y` -> `5y` (implicit coefficient), `6*(x + 7)` -> `6 × (x + 7)`.

    `*` is the EXPRESSION_EQUIV machine format -- what the verifier parses -- and
    au_items.py already notes it is "for the expression_equiv answer string, not
    human reading". 49 generators leaked it into the human-facing card anyway, so
    one card could read "the whole group is multiplied: 6 × (x + 7)" and then
    "Answer: 6*(x + 7)" on the very next line (maintainer, 2026-08-16: "it's
    multiply when saying it").

    Done HERE, at the one render chokepoint every card and grid passes through,
    rather than in 49 generators -- their answer strings must stay `*`.

    Only an asterisk BETWEEN operands is converted, so a bullet or footnote
    marker is untouched. Safe to show because verify_numeric normalises × (and ·)
    back to * before parsing, so a child copying the card's answer verbatim is
    marked correct -- it was SAFE_REJECTed until that landed alongside this.
    """
    return {**line, "text": _display_expr_text(line["text"])}


def _display_expr_text(text: str) -> str:
    """The transform behind _display_mul, shared with the QUESTION path.

    `**` -> `^` first (2026-08-18): the quadratic families' problem and card
    text carry Python power syntax (`4x**2 + 6x`), which reached a Year 11
    child's screen verbatim -- the question renders through markdown-lite, a
    different path from the card chokepoint, so the 2026-08-16 `*` fix never
    covered it. `^` (not the prettier ²) because the verifier ACCEPTS a caret
    and SAFE_REJECTs a superscript -- a child copying the display back as
    their answer must never be rejected (the 6764399 invariant). Runs before
    the single-`*` rules so `**` is never half-eaten into a stray `×`.
    """
    text = text.replace("**", "^")
    text = _DISPLAY_IMPLICIT_MUL_RE.sub("", text)            # 5*y -> 5y, first
    return _DISPLAY_MUL_RE.sub(" × ", text)


def _split_message_around_card(message: str) -> dict:
    """Split a turn's prose into the part before the worked-example card and the
    part after it, so the template can render lead -> card -> tail.

    Only RECHECK_PROMPT moves below the card. Everything else stays in the lead,
    including turns with no card at all, so this is a no-op for every path except
    the Help turn it was added for.
    """
    if not message:
        return {"message_html": "", "message_tail_html": ""}
    lead, sep, tail = message.rpartition(RECHECK_PROMPT)
    if not sep or tail.strip():
        # RECHECK_PROMPT absent, or not the final line -- leave the prose alone.
        return {"message_html": _render_markdown_lite(message), "message_tail_html": ""}
    return {
        "message_html": _render_markdown_lite(lead.strip()) if lead.strip() else "",
        "message_tail_html": _render_markdown_lite(RECHECK_PROMPT),
    }


def _elaborate_display_lines(ctrl: SessionController) -> list[dict] | None:
    """"Show human working" (step grids) + explain-mode (method cards, 2026-08-12)
    render through the SAME `_arithmetic_steps.html` partial -- both are
    computed, non-LLM, line-oriented monospace content. A node is step-grid- or
    method-card-eligible, never both, so this is a plain either/or, not a merge.
    Method-card lines render at the normal size (is_annotation=False) but WRAP
    (steps_wrap below) -- they are prose, not aligned columns, and 2026-08-14
    showed a percentage card's question line clipped mid-word by the step
    grid's overflow-x:hidden."""
    if ctrl.elaborate_steps_grid is not None:
        return [_display_mul(x) for x in render_steps_grid_lines(ctrl.elaborate_steps_grid)]
    if ctrl.elaborate_method_card is not None:
        card = ctrl.elaborate_method_card
        # The trailing lines are an appended scaffold DIAGRAM, not prose, and must
        # not be wrapped: measured in chromium, every row of an 85-column
        # comparison table wrapped into two visual lines on a 360px phone, which
        # scrambles exactly the columns the picture is made of (2026-08-22).
        # They get their own class and scroll instead. 247 of 250 card-eligible
        # scaffold diagrams are wider than that budget, so this is the common
        # case, not an edge one.
        diagram_from = len(card) - ctrl.elaborate_card_diagram_len
        return [
            dict(_display_mul({"text": line, "is_annotation": False}),
                 is_diagram=(ctrl.elaborate_card_diagram_len > 0 and i >= diagram_from))
            for i, line in enumerate(card)
        ]
    return None


def _turn_context(learner_uuid: str, ctrl: SessionController, is_first_turn: bool = False) -> dict:
    """Template context for the _turn.html partial: the STRUCTURED message and
    question fields (TurnResult.message / .question — never string-split from
    prose), both rendered through the same markdown-lite (U-32), plus the
    answer-widget metadata driven by the R2.3 answer-mode registry."""
    message = _last_messages.get(learner_uuid, "")
    choices = ctrl.current_choices
    mode = mode_for(ctrl.current_answer_type)
    # R2.1 (now owned by the mode registry): a structured stem + no format-hint
    # mode (mc4) shows JUST the stem -- the radios make the answer shape
    # obvious. Anything else keeps the full question_display (unchanged).
    stem = ctrl.current_question_stem
    show_stem = choices and stem and not mode.show_format_hint
    question = (stem if show_stem else ctrl.question_display) or "Ready when you are!"
    return {
        # A Help turn's message is two ticks joined with "\n\n": the lead-in
        # ("Let's see how it's solved! 👇") and the call to action (RECHECK_PROMPT).
        # The worked-example card belongs BETWEEN them (maintainer, 2026-08-16) --
        # the card IS how it's solved, and "now you try it" should follow it, not
        # precede it. Split on the shared constant rather than on the last "\n\n":
        # a positional split would silently reorder if either line were reworded.
        # When the tail is absent (every non-Help turn) message_tail_html is "" and
        # the bubble renders exactly as before.
        **_split_message_around_card(message),
        # Question text is COMPUTED (item.problem + format hint), so the same
        # machine->human transform as the cards applies; LLM prose (message) is
        # deliberately NOT transformed -- `**` there may be markdown bold.
        "question_html": _render_markdown_lite(
            _display_expr_text(question) if question else question
        ),
        "is_first_turn": is_first_turn,
        "answer_type": ctrl.current_answer_type,
        "mixed_answer": ctrl.current_answer_is_mixed,
        "widget": mode.widget,
        "choices": choices,
        "choice_letters": ["A", "B", "C", "D"][: len(choices)] if choices else [],
        # R12.5: show the "💡 Explain more" button while an explanation is live.
        "can_elaborate": ctrl.can_elaborate,
        # "Show human working": deterministic step grid for step-eligible nodes
        # (add/sub/mult/div). None for anything else -- template shows nothing.
        # Rendered to plain monospace lines (2026-07-24/25) for a <pre> block --
        # replaces the earlier per-cell CSS Grid divs. steps_lines carries an
        # is_annotation tag per line so long "Middle Step"/scale-explanation
        # sentences render at a smaller font (fits on one line, no wrap/scroll)
        # while the numeric rows stay at the normal size.
        # Visual-first (2026-08-21). Deliberately NOT through _render_markdown_lite
        # or _display_expr_text: this is computed content, and _display_expr_text
        # rewrites `*` -> ` × ` (app.py's _DISPLAY_MUL_RE), which would corrupt any
        # picture using `*` as a marker. Same trust class as `choices`/`steps_lines`
        # -- Jinja autoescape, never `| safe`.
        "visual_lines": ctrl.current_visual,
        "steps_lines": _elaborate_display_lines(ctrl),
        # Step grids must never wrap (column alignment IS the meaning); method
        # cards must, or long sentences get clipped. See _elaborate_display_lines.
        "steps_wrap": ctrl.elaborate_steps_grid is None,
        # R12-fix2: mastery bar + session counter live INSIDE the swap target so
        # every htmx turn refreshes them (they froze at page-load state before).
        "current_mastery": _current_node_mastery(learner_uuid, ctrl),
        "session_progress": (
            {"n": ctrl.session_progress[0], "total": ctrl.session_progress[1]}
            if ctrl.session_progress else None
        ),
    }


def _render_turn_fragment(learner_uuid: str, ctrl: SessionController) -> str:
    return render_template("_turn.html", **_turn_context(learner_uuid, ctrl))


# W3.3 §6 G1 (2026-09-02): p_mastery is a BKT estimate whose parameters have
# never been fitted to learner data, so its absolute value is not calibrated
# and a single wrong answer swings it 0.84 -> 0.36 with the shipped priors. It
# must never reach a child or a parent as a precise percentage. Every surface
# renders a BAND from this one helper; the bar keeps the continuous width
# (direction is honest), the numeral is gone. The top band starts exactly at
# the graduation threshold so "Got it" and "left the fringe" are the same
# event, and 0.60 is PROBE_DEMOTE_MASTERY, so a demoted node reads "Almost
# there" rather than dropping two bands.
_MASTERY_BANDS = (
    (DEFAULT_MASTERY_THRESHOLD, "got_it",    "Got it",         "⭐⭐⭐⭐⭐", "Got it! Amazing work!"),
    (0.60,                      "almost",    "Almost there",   "⭐⭐⭐⭐",  "Almost there — keep going!"),
    (0.40,                      "getting",   "Getting there",  "⭐⭐⭐",   "Getting there — good progress!"),
    (0.20,                      "starting",  "Just starting",  "⭐⭐",    "Just starting — you can do it!"),
    (0.0,                       "beginning", "Just beginning", "⭐",     "Just beginning — every expert started here!"),
)


def mastery_band(p: float) -> dict:
    """Map a BKT p_mastery to the band every UI surface shows instead of a
    percentage: {"pct", "key", "label", "stars", "cheer"}. `pct` is kept ONLY
    for the bar width; templates must not print it."""
    p = max(0.0, min(1.0, float(p or 0.0)))
    for floor, key, label, stars, cheer in _MASTERY_BANDS:
        if p >= floor:
            return {"pct": int(p * 100), "key": key, "label": label, "stars": stars, "cheer": cheer}
    return {"pct": 0, "key": "beginning", "label": "Just beginning", "stars": "⭐",
            "cheer": "Just beginning — every expert started here!"}  # unreachable: floor 0.0 catches all


def _current_node_mastery(learner_uuid: str, ctrl: SessionController) -> dict | None:
    """U-34: a small per-skill mastery cue during the lesson (current node
    only). None before the first PRESENT or when there's nothing scored yet."""
    node_id = ctrl.current_node_id
    if not node_id:
        return None
    display_name = _display_name(node_id)
    store, db_id = _store_and_id(learner_uuid)
    p = 0.0
    if store is not None and db_id is not None:
        for row in store.all_skill_states(db_id):
            if row["skill_id"] == node_id:
                p = row["p_mastery"]
                break
    return {"skill_id": node_id, "display_name": display_name, **mastery_band(p)}


def _subjects_progress(learner_uuid: str) -> dict[str, dict]:
    """U-20 progress cue on the subject picker: {subject_key: {mastered, total}},
    only for subjects with an existing store (a learner who has played before
    this server process started up) -- never triggers a fresh DB connection
    just to render the picker."""
    store, db_id = _store_and_id(learner_uuid)
    if store is None or db_id is None:
        return {}
    mastered_ids = {
        r["skill_id"] for r in store.all_skill_states(db_id) if is_mastered(r["p_mastery"])
    }
    out = {}
    for key, curriculum in _SUBJECT_CURRICULA.items():
        total = len(curriculum)
        if total:
            out[key] = {"mastered": len(mastered_ids & curriculum.keys()), "total": total}
    return out


def _log_turn(learner_uuid: str, role: str, text: str) -> None:
    if text:
        _turn_logs.setdefault(learner_uuid, []).append({"role": role, "text": text})



# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("Mentar pilot — http://localhost:5000")
    print(f"  LLM:  backend={_INFERENCE_CFG.get('backend')}")
    print(f"  DB:   {DB_PATH}")
    print(f"  curriculum: {CURRICULUM_PATH}")
    app.run(host="127.0.0.1", port=5000, debug=False)
