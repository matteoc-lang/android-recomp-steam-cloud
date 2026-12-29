#!/usr/bin/env python3
"""
Scansiona il catalogo Android di Recompa (e opzionalmente Decomp Buddy),
filtra i repo di recompilazione Android e classifica il supporto a Steam Cloud
usando GitHub GraphQL API con cache incrementale per commit SHA / pushedAt.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

RECOMPA_INDEX_URL = "https://recompa.app/index.json"
DECOMP_BUDDY_URL = "https://tanookistudios.com/decomp-buddy/catalog.json"
DROID_RECOMP_URL = "https://raw.githubusercontent.com/MooPuu/droid-recomp/HEAD/catalog.json"
GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"

SCANNER_VERSION = 5
META_BATCH_SIZE = 50
DETAIL_BATCH_SIZE = 15

USER_AGENT = "android-recomp-steam-cloud-index/1.0"

REPO_FIELD_PRIORITY = (
    "repo",
    "repository",
    "github",
    "github_repo",
    "source_repo",
    "android_repo",
    "source_url",
    "source",
    "url",
    "apk_url",
)

EXCLUDED_OWNERS = {
    "orgs", "topics", "search", "explore", "features",
    "settings", "marketplace", "sponsors", "about", "site", "apps",
}

EXCLUDED_KINDS = {"emulator", "port-builder", "port_builder", "tool", "driver"}
EXCLUDED_TYPES = {"emulator", "embedded_emulator", "embedded-emulator"}
EXCLUDED_GAME_PATTERNS = {"recompa", "recomp launcher"}

GITHUB_URL_RE = re.compile(
    r"(?:https?://(?:www\.)?github\.com/|git@github\.com:)"
    r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)",
    re.IGNORECASE,
)
BARE_REPO_RE = re.compile(r"^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$")

HIGH_CODE_PATTERNS = [
    (re.compile(r"in\.dragonbra\s*[:.]\s*javasteam|\bjavasteam\b", re.I), "Dipendenza/riferimento JavaSteam"),
    (re.compile(r"\b(?:I?SteamRemoteStorage|SteamKit2?|steam_cloud_cm|push-steam-token)\b", re.I), "API/script Steam Cloud"),
]

HIGH_TEXT_PATTERNS = [
    (re.compile(r"\b(?:I?SteamRemoteStorage|JavaSteam|SteamKit2?|steam_cloud_cm|push-steam-token)\b", re.I), "API/script Steam Cloud"),
    (re.compile(r"\bsaves?\s+in\s+steam\s+cloud\b", re.I), "Funzione Steam Cloud esplicita"),
    (re.compile(r"\bsteam\s+cloud\s+(?:sync|saves?|saving|support(?:ed)?|integration|backup|enabled)\b", re.I), "Steam Cloud esplicito"),
    (re.compile(r"\bsync(?:s|ing|hroniz\w*)?\s+(?:saves?|progress)?\s*(?:with|via|to|from)\s+steam(?:\s+cloud)?\b", re.I), "Sync salvataggi Steam"),
    (re.compile(r"\bcloud\s+saves?\s+(?:sync|upload|download|support|backup|auto)\w*\b", re.I), "Sync cloud save esplicito"),
    (re.compile(r"\b(?:sync|upload|download|mirror|fetch)\w*(?:\s+\w+){0,3}?\s+cloud\s+saves?\b", re.I), "Sync/upload cloud saves esplicito"),
]

MEDIUM_TEXT_PATTERNS = [
    (re.compile(r"\bsteam\s*[-_]?\s*cloud\b", re.I), "Menzione Steam Cloud"),
    (re.compile(r"\bsteam\s*[-_]?\s*sync\b", re.I), "Menzione Steam Sync"),
    (re.compile(r"\bcloud\s+saves?\b", re.I), "Menzione cloud saves"),
]

TREE_PATTERNS = [
    re.compile(r"steam[-_]?cloud|push[-_]steam[-_]token|javasteam|steamremote", re.I),
]

NEGATION_RE = re.compile(
    r"\b(?:not\s+supported|no\s+steam\s+cloud|without\s+steam\s+cloud|"
    r"does(?:n['’]t|\s+not)\s+support|unsupported|not\s+yet|"
    r"not\s+implemented|no\s+cloud|lacks|missing|broken|removed|"
    r"disabled|doesn['’]t\s+have|no\s+sync)\b",
    re.I,
)

PLANNED_RE = re.compile(
    r"\b(?:todo|to-do|planned|roadmap|coming\s+soon|future|wip|"
    r"eventually|maybe\s+later|on\s+the\s+list|feature\s+request|"
    r"working\s+on|next\s+update|will\s+add)\b",
    re.I,
)


def normalize_repo(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s:
        return None

    m = GITHUB_URL_RE.search(s)
    if m:
        owner, repo = m.group(1), m.group(2)
    else:
        m2 = BARE_REPO_RE.match(s)
        if not m2:
            return None
        owner, repo = m2.group(1), m2.group(2)

    repo = re.sub(r"\.git$", "", repo, flags=re.I)
    if owner.lower() in EXCLUDED_OWNERS or owner.startswith(".") or repo.startswith("."):
        return None
    if len(owner) > 64 or len(repo) > 100:
        return None
    return f"{owner}/{repo}"


def first_str(obj: dict[str, Any], keys: tuple[str, ...]) -> str:
    for k in keys:
        v = obj.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def normalize_platform_list(val: Any) -> list[str]:
    if isinstance(val, str) and val.strip():
        return [val.strip().lower()]
    if isinstance(val, list):
        return [str(x).strip().lower() for x in val if isinstance(x, (str, int))]
    return []


def extract_entries_recursive(
    node: Any,
    source_name: str,
    found: dict[str, dict[str, Any]],
    parent_key: str = "",
    inherited: dict[str, Any] | None = None,
) -> None:
    if isinstance(node, list):
        for item in node:
            extract_entries_recursive(item, source_name, found, parent_key, inherited)
        return

    if not isinstance(node, dict):
        return

    repo = None
    for key in REPO_FIELD_PRIORITY:
        if key in node:
            candidate = normalize_repo(node.get(key))
            if candidate:
                repo = candidate
                break

    base = dict(inherited or {})

    if repo:
        key_lower = repo.lower()
        name = first_str(node, ("name", "title", "port_name", "display_name")) or base.get("name", "")
        game = first_str(node, ("game", "original_game", "game_title")) or base.get("game", "")
        port_type = (first_str(node, ("type", "port_type", "category")) or base.get("port_type", "")).lower()
        kind = (first_str(node, ("kind",)) or base.get("kind", "")).lower()
        original_platform = first_str(node, ("original_platform", "console", "system", "source_platform", "origin")) or base.get("original_platform", "")
        description = first_str(node, ("description", "summary", "short_description")) or base.get("description", "")
        recompa_id = ""
        if source_name == "recompa":
            recompa_id = first_str(node, ("id", "slug")) or base.get("recompa_id", "")

        target_platforms = []
        for pkey in ("platforms", "target_platforms", "os", "targets"):
            if pkey in node:
                target_platforms.extend(normalize_platform_list(node.get(pkey)))
        if not target_platforms:
            target_platforms = list(base.get("target_platforms", []))

        cover = first_str(node, ("cover_cdn", "cover")) or base.get("cover", "")
        hero = first_str(node, ("cover_cdn", "hero")) or base.get("hero", "")
        raw_shots = node.get("screenshots") or base.get("screenshots") or []
        screenshots = [str(s) for s in raw_shots if isinstance(s, str) and s.strip().startswith("http")][:8]
        raw_genres = node.get("genres") or base.get("genres") or []
        genres = [str(g) for g in raw_genres if isinstance(g, str) and g.strip()][:6]
        added_at = first_str(node, ("added_at",)) or base.get("added_at", "")

        record = {
            "repo": repo,
            "name": name or game or repo.split("/")[1],
            "game": game or name or repo.split("/")[1],
            "port_type": port_type,
            "kind": kind,
            "original_platform": original_platform,
            "description": description,
            "target_platforms": target_platforms,
            "source_catalog": source_name,
            "recompa_id": recompa_id,
            "cover": cover,
            "hero": hero,
            "screenshots": screenshots,
            "genres": genres,
            "added_at": added_at,
        }

        existing = found.get(key_lower)
        if not existing:
            found[key_lower] = record
        else:
            for field in ("name", "game", "port_type", "kind", "original_platform", "description", "recompa_id", "added_at"):
                if not existing.get(field) and record.get(field):
                    existing[field] = record[field]
            if not existing["target_platforms"] and record["target_platforms"]:
                existing["target_platforms"] = record["target_platforms"]
        return

    # Nessun repo su questo nodo: trasmetti i metadati ai figli (es. ports -> forks)
    child_inherited = dict(base)
    for field, keys in (
        ("name", ("name", "title", "port_name", "display_name")),
        ("game", ("game", "original_game", "game_title")),
        ("port_type", ("type", "port_type", "category")),
        ("kind", ("kind",)),
        ("original_platform", ("original_platform", "console", "system", "source_platform", "origin")),
        ("description", ("description", "summary", "short_description")),
    ):
        v = first_str(node, keys)
        if v:
            child_inherited[field] = v if field != "port_type" and field != "kind" else v.lower()
    if source_name == "recompa":
        v = first_str(node, ("id", "slug"))
        if v:
            child_inherited["recompa_id"] = v
    v = first_str(node, ("added_at", "added_on"))
    if v:
        child_inherited["added_at"] = v
    art = node.get("art")
    if isinstance(art, dict):
        for ak in ("cover", "hero", "logo"):
            av = art.get(ak)
            if isinstance(av, str) and av.strip().startswith("http"):
                child_inherited[ak] = av.strip()
        shots = art.get("screenshots")
        if isinstance(shots, list):
            child_inherited["screenshots"] = [str(s) for s in shots if isinstance(s, str) and s.strip().startswith("http")][:8]
        gens = art.get("genres")
        if isinstance(gens, list):
            child_inherited["genres"] = [str(g) for g in gens if isinstance(g, str) and g.strip()][:6]
    platforms: list[str] = []
    for pkey in ("platforms", "target_platforms", "os", "targets"):
        if pkey in node:
            platforms.extend(normalize_platform_list(node.get(pkey)))
    if platforms:
        child_inherited["target_platforms"] = platforms

    for k, v in node.items():
        if k in ("original_project", "upstream", "credits", "dependencies", "assets"):
            continue
        extract_entries_recursive(v, source_name, found, str(k), child_inherited)


def fetch_json(url: str, timeout: int = 30) -> Any:
    resp = requests.get(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json()


def describe_top_level(data: Any) -> str:
    if isinstance(data, list):
        sample_keys = list(data[0].keys())[:12] if data and isinstance(data[0], dict) else []
        return f"list(len={len(data)}, sample_keys={sample_keys})"
    if isinstance(data, dict):
        return f"dict(keys={list(data.keys())[:15]})"
    return type(data).__name__


def should_include_entry(entry: dict[str, Any], allowed_types: set[str], allow_all_types: bool) -> tuple[bool, str]:
    kind = entry.get("kind", "")
    port_type = entry.get("port_type", "")
    game = entry.get("game", "").lower()
    name = entry.get("name", "").lower()
    repo = entry.get("repo", "").lower()

    # Escludi solo le app-catalogo/generiche (es. "recompa", "recomp launcher").
    # I launcher specifici di un gioco (Terraria via tML-Pocket-Launcher, ecc.)
    # sono port reali e restano inclusi.
    norm_gn = (game or name).replace("-", " ").replace("_", " ").strip()
    if norm_gn in EXCLUDED_GAME_PATTERNS:
        return False, f"catalog_app:{norm_gn}"
    
    if kind in EXCLUDED_KINDS:
        return False, f"kind:{kind}"
    if port_type in EXCLUDED_TYPES:
        return False, f"type:{port_type}"

    targets = entry.get("target_platforms", [])
    if targets and not any("android" in t or "apk" in t for t in targets):
        return False, "non-android"

    if allow_all_types:
        return True, "included"

    norm_type = port_type.replace("-", "_").replace(" ", "_").strip()
    if norm_type:
        if any(a in norm_type for a in allowed_types):
            return True, "included"
        # I "engine port" (es. openmw-android, xash3d) sono port di giochi reali
        if "engine_port" in norm_type or "engineport" in norm_type:
            return True, "included:engine_port"
        return False, f"type:{norm_type}"

    haystack = f"{entry.get('repo', '')} {entry.get('name', '')} {entry.get('description', '')}".lower()
    if "recomp" in haystack:
        return True, "included"
    return False, "type:missing_non_recomp"


def clean_snippet(text: str, start: int, end: int, pad_before: int = 50, pad_after: int = 70) -> str:
    s = max(0, start - pad_before)
    e = min(len(text), end + pad_after)
    frag = re.sub(r"\s+", " ", text[s:e]).strip()
    if s > 0:
        frag = "…" + frag
    if e < len(text):
        frag = frag + "…"
    return frag


def classify_steam_cloud(
    readme_text: str,
    repo_description: str,
    release_name: str,
    release_body: str,
    gradle_texts: list[tuple[str, str]],
    tree_names: list[str],
) -> tuple[str, list[dict[str, str]], bool]:
    evidence: list[dict[str, str]] = []
    seen_snippets: set[str] = set()
    has_high = False
    has_medium = False
    has_review = False
    steam_related = False

    def add_ev(source: str, level: str, snippet: str, label: str) -> None:
        key = f"{source}:{snippet[:80].lower()}"
        if key in seen_snippets:
            return
        seen_snippets.add(key)
        # Steam Cloud solo se la preuve stessa menziona Steam (es. "Steam Cloud",
        # "steamapps") o usa gli SDK Steam (JavaSteam, SteamKit, Steamworks):
        # i port che integrano Steamworks (es. Slay the Spire, Project Zomboid,
        # Terraria via tML) sono Steam-related anche se il cloud è emulato.
        # Le menzioni isolate fuori dalle prove (es. "Steam Deck" nel readme di
        # UNO) non bastano.
        if re.search(r"\bsteam\b", snippet, re.I) or re.search(r"(?i)(javasteam|steamkit|steamworks)", snippet):
            nonlocal steam_related
            steam_related = True
        evidence.append({
            "source": source,
            "level": level,
            "label": label,
            "snippet": snippet,
        })

    for fname, content in gradle_texts:
        if not content:
            continue
        for line in content.splitlines():
            stripped = line.strip()
            if stripped.startswith("//") or stripped.startswith("*"):
                continue
            for pat, label in HIGH_CODE_PATTERNS:
                if pat.search(stripped):
                    has_high = True
                    add_ev(fname, "high", stripped[:160], label)

    for name in tree_names:
        if any(pat.search(name) for pat in TREE_PATTERNS):
            has_high = True
            add_ev("tree", "high", name, "File/script Steam Cloud")

    sources = [
        ("release", f"{release_name}\n{release_body}"),
        ("description", repo_description),
        ("readme", readme_text),
    ]

    for source_name, text in sources:
        if not text:
            continue

        for pat, label in HIGH_TEXT_PATTERNS:
            for m in pat.finditer(text):
                ctx_start = max(0, m.start() - 60)
                ctx_end = min(len(text), m.end() + 45)
                context = text[ctx_start:ctx_end]
                snip = clean_snippet(text, m.start(), m.end())

                if NEGATION_RE.search(context):
                    has_review = True
                    add_ev(source_name, "negated", snip, f"{label} (negazione vicina)")
                elif PLANNED_RE.search(context):
                    has_review = True
                    add_ev(source_name, "planned", snip, f"{label} (TODO/pianificato)")
                else:
                    has_high = True
                    add_ev(source_name, "high", snip, label)
                if len(evidence) >= 12:
                    break

        for pat, label in MEDIUM_TEXT_PATTERNS:
            for m in pat.finditer(text):
                ctx_start = max(0, m.start() - 60)
                ctx_end = min(len(text), m.end() + 45)
                context = text[ctx_start:ctx_end]
                snip = clean_snippet(text, m.start(), m.end())

                if NEGATION_RE.search(context):
                    has_review = True
                    add_ev(source_name, "negated", snip, f"{label} (negazione vicina)")
                elif PLANNED_RE.search(context):
                    has_review = True
                    add_ev(source_name, "planned", snip, f"{label} (TODO/pianificato)")
                else:
                    has_medium = True
                    add_ev(source_name, "medium", snip, label)
                if len(evidence) >= 16:
                    break

    order = {"high": 0, "medium": 1, "planned": 2, "negated": 3}
    evidence.sort(key=lambda e: order.get(e["level"], 9))

    if has_high:
        return "high", [e for e in evidence if e["level"] in ("high", "medium")][:4], steam_related
    if has_medium:
        return "medium", [e for e in evidence if e["level"] == "medium"][:4], steam_related
    if has_review:
        return "review", evidence[:3], steam_related
    return "none", [], steam_related


def pick_best_apk(assets: list[dict[str, Any]]) -> dict[str, Any] | None:
    apks = [a for a in assets if isinstance(a.get("name"), str) and a["name"].lower().endswith(".apk")]
    if not apks:
        return None

    def score(asset: dict[str, Any]) -> int:
        n = asset["name"].lower()
        if "arm64" in n or "v8a" in n:
            return 100
        if "universal" in n or "all" in n:
            return 80
        if "x86" in n or "v7a" in n or "armeabi" in n:
            return 10
        return 50

    apks.sort(key=score, reverse=True)
    return apks[0]


def graphql_post(session: requests.Session, token: str, query: str) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json",
    }
    for attempt in range(3):
        resp = session.post(
            GITHUB_GRAPHQL_URL,
            headers=headers,
            json={"query": query},
            timeout=45,
        )
        if resp.status_code in (502, 503, 504) and attempt < 2:
            time.sleep(2 ** attempt)
            continue
        if resp.status_code == 403 or resp.status_code == 429:
            raise RuntimeError(f"GitHub API rate limit / HTTP {resp.status_code}: {resp.text[:300]}")
        resp.raise_for_status()
        return resp.json()
    raise RuntimeError("Troppi retry verso GitHub GraphQL API")


def run_batch_with_split(
    session: requests.Session,
    token: str,
    repos: list[str],
    query_builder,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if not repos:
        return {}, {}

    aliases = {f"r{i}": r for i, r in enumerate(repos)}
    query = query_builder(aliases)

    try:
        payload = graphql_post(session, token, query)
    except requests.RequestException as exc:
        if len(repos) == 1:
            print(f"[WARN] Fallita richiesta per {repos[0]}: {exc}", file=sys.stderr)
            return {}, {}
        mid = len(repos) // 2
        d1, rl1 = run_batch_with_split(session, token, repos[:mid], query_builder)
        d2, rl2 = run_batch_with_split(session, token, repos[mid:], query_builder)
        d1.update(d2)
        return d1, rl2 or rl1

    data = payload.get("data") or {}
    errors = payload.get("errors") or []
    unexpected = [e for e in errors if e.get("type") not in ("NOT_FOUND",)]
    if unexpected:
        print(f"[WARN] GraphQL partial errors (n={len(unexpected)}): {unexpected[0].get('message')}", file=sys.stderr)

    rate_limit = data.get("rateLimit") or {}
    mapped: dict[str, Any] = {}
    for alias, repo_full in aliases.items():
        mapped[repo_full.lower()] = data.get(alias)
    return mapped, rate_limit


def build_meta_query(aliases: dict[str, str]) -> str:
    blocks = []
    for alias, full in aliases.items():
        owner, name = full.split("/", 1)
        blocks.append(f"""
        {alias}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{
          nameWithOwner
          url
          description
          pushedAt
          isArchived
          stargazerCount
          defaultBranchRef {{
            target {{ oid }}
          }}
        }}""")
    return "query { rateLimit { remaining resetAt } " + "\n".join(blocks) + "\n}"


def build_detail_query(aliases: dict[str, str]) -> str:
    blocks = []
    for alias, full in aliases.items():
        owner, name = full.split("/", 1)
        blocks.append(f"""
        {alias}: repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{
          nameWithOwner
          url
          description
          pushedAt
          isArchived
          stargazerCount
          defaultBranchRef {{
            target {{ oid }}
          }}
          readme: object(expression: "HEAD:README.md") {{ ... on Blob {{ text }} }}
          readmeLower: object(expression: "HEAD:readme.md") {{ ... on Blob {{ text }} }}
          gradle: object(expression: "HEAD:app/build.gradle") {{ ... on Blob {{ text }} }}
          gradleKts: object(expression: "HEAD:app/build.gradle.kts") {{ ... on Blob {{ text }} }}
          tree: object(expression: "HEAD:") {{
            ... on Tree {{
              entries {{ name }}
            }}
          }}
          latestRelease {{
            tagName
            name
            publishedAt
            url
            description
            releaseAssets(first: 25) {{
              nodes {{
                name
                downloadUrl
                size
              }}
            }}
          }}
        }}""")
    return "query { rateLimit { remaining resetAt } " + "\n".join(blocks) + "\n}"


def load_cache(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--recompa-url", default=RECOMPA_INDEX_URL)
    parser.add_argument("--include-decomp-buddy", action="store_true")
    parser.add_argument("--types", default="recomp", help="Tipi ammessi separati da virgola (es. recomp o recomp,decomp,source_port)")
    parser.add_argument("--all-types", action="store_true", help="Non filtrare per campo type (esclude comunque emulatori/tool)")
    parser.add_argument("--cache", default="cache/scan_cache.json")
    parser.add_argument("--output", default="data/catalog_steam_cloud.json")
    parser.add_argument("--force-rescan", action="store_true")
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        print("[ERRORE] Imposta la variabile d'ambiente GITHUB_TOKEN.", file=sys.stderr)
        return 1

    allowed_types = {t.strip().lower().replace("-", "_") for t in args.types.split(",") if t.strip()}
    cache_path = Path(args.cache)
    output_path = Path(args.output)
    cache = {} if args.force_rescan else load_cache(cache_path)

    raw_entries: dict[str, dict[str, Any]] = {}
    sources_used = []

    print(f"[INFO] Scarico {args.recompa_url} ...")
    recompa_raw = fetch_json(args.recompa_url)
    print(f"[INFO] Struttura Recompa: {describe_top_level(recompa_raw)}")
    extract_entries_recursive(recompa_raw, "recompa", raw_entries)
    sources_used.append(args.recompa_url)

    print(f"[INFO] Scarico {DROID_RECOMP_URL} ...")
    try:
        droid_raw = fetch_json(DROID_RECOMP_URL)
        print(f"[INFO] Struttura DroidRecomp: {describe_top_level(droid_raw)}")
        extract_entries_recursive(droid_raw, "droid-recomp", raw_entries)
        sources_used.append(DROID_RECOMP_URL)
    except Exception as exc:
        print(f"[WARN] Impossibile leggere DroidRecomp: {exc}", file=sys.stderr)

    if args.include_decomp_buddy:
        print(f"[INFO] Scarico {DECOMP_BUDDY_URL} ...")
        try:
            db_raw = fetch_json(DECOMP_BUDDY_URL)
            print(f"[INFO] Struttura Decomp Buddy: {describe_top_level(db_raw)}")
            extract_entries_recursive(db_raw, "decomp-buddy", raw_entries)
            sources_used.append(DECOMP_BUDDY_URL)
        except Exception as exc:
            print(f"[WARN] Impossibile leggere Decomp Buddy: {exc}", file=sys.stderr)

    print(f"[INFO] Repo GitHub unici estratti dal catalogo: {len(raw_entries)}")

    selected: dict[str, dict[str, Any]] = {}
    skip_reasons: dict[str, int] = {}
    for k, entry in raw_entries.items():
        keep, reason = should_include_entry(entry, allowed_types, args.all_types)
        if keep:
            selected[k] = entry
        else:
            skip_reasons[reason] = skip_reasons.get(reason, 0) + 1

    print(f"[INFO] Voci selezionate per scansione: {len(selected)}")
    print(f"[INFO] Voci scartate per tipo/piattaforma: {skip_reasons}")

    if not selected:
        print("[ERRORE] Nessuna voce estratta/selezionata. Controlla la struttura del JSON nei log.", file=sys.stderr)
        return 2

    session = requests.Session()
    repo_list = [e["repo"] for e in selected.values()]
    to_scan_details: list[str] = []
    meta_map: dict[str, dict[str, Any]] = {}
    missing_repos = 0
    cache_hits = 0

    for i in range(0, len(repo_list), META_BATCH_SIZE):
        batch = repo_list[i:i + META_BATCH_SIZE]
        data, rl = run_batch_with_split(session, token, batch, build_meta_query)
        rem = rl.get("remaining")
        if rem is not None and rem < 50:
            print(f"[WARN] Rate limit basso ({rem}), interrompo fase metadati e salvo cache.", file=sys.stderr)
            break

        for repo_full in batch:
            rk = repo_full.lower()
            node = data.get(rk)
            if not node:
                missing_repos += 1
                continue
            meta_map[rk] = node
            head_oid = ((node.get("defaultBranchRef") or {}).get("target") or {}).get("oid") or ""
            pushed_at = node.get("pushedAt") or ""

            cached = cache.get(rk)
            if (
                cached
                and cached.get("scanner_version") == SCANNER_VERSION
                and cached.get("head_oid") == head_oid
                and cached.get("pushed_at") == pushed_at
            ):
                cache_hits += 1
            else:
                to_scan_details.append(node.get("nameWithOwner") or repo_full)

    print(f"[INFO] Metadati ottenuti: {len(meta_map)} | In cache: {cache_hits} | Da analizzare: {len(to_scan_details)} | Non trovati: {missing_repos}")

    for i in range(0, len(to_scan_details), DETAIL_BATCH_SIZE):
        batch = to_scan_details[i:i + DETAIL_BATCH_SIZE]
        data, rl = run_batch_with_split(session, token, batch, build_detail_query)
        rem = rl.get("remaining")

        for repo_full in batch:
            rk = repo_full.lower()
            node = data.get(rk)
            if not node:
                continue

            head_oid = ((node.get("defaultBranchRef") or {}).get("target") or {}).get("oid") or ""
            pushed_at = node.get("pushedAt") or ""

            readme_text = ((node.get("readme") or {}).get("text") or (node.get("readmeLower") or {}).get("text") or "")
            gradle_texts = [
                ("app/build.gradle", (node.get("gradle") or {}).get("text") or ""),
                ("app/build.gradle.kts", (node.get("gradleKts") or {}).get("text") or ""),
            ]
            tree_entries = ((node.get("tree") or {}).get("entries") or [])
            tree_names = [e.get("name", "") for e in tree_entries if isinstance(e, dict)]

            rel = node.get("latestRelease") or {}
            rel_name = rel.get("name") or ""
            rel_body = rel.get("description") or ""
            rel_assets = ((rel.get("releaseAssets") or {}).get("nodes") or [])
            best_apk = pick_best_apk(rel_assets)

            status, evidence, steam_related = classify_steam_cloud(
                readme_text=readme_text,
                repo_description=node.get("description") or "",
                release_name=rel_name,
                release_body=rel_body,
                gradle_texts=gradle_texts,
                tree_names=tree_names,
            )

            cache[rk] = {
                "scanner_version": SCANNER_VERSION,
                "head_oid": head_oid,
                "pushed_at": pushed_at,
                "repo": node.get("nameWithOwner") or repo_full,
                "repo_url": node.get("url") or f"https://github.com/{repo_full}",
                "repo_description": node.get("description") or "",
                "stars": node.get("stargazerCount") or 0,
                "archived": bool(node.get("isArchived")),
                "latest_tag": rel.get("tagName") or "",
                "latest_release_url": rel.get("url") or f"https://github.com/{repo_full}/releases",
                "latest_release_date": rel.get("publishedAt") or "",
                "latest_apk_url": best_apk.get("downloadUrl") if best_apk else "",
                "latest_apk_name": best_apk.get("name") if best_apk else "",
                "latest_apk_size": best_apk.get("size") if best_apk else 0,
                "status": status,
                "evidence": evidence,
                "steam_related": steam_related,
            }

        save_json(cache_path, cache)
        if rem is not None and rem < 50:
            print(f"[WARN] Rate limit basso ({rem}), cache salvata. Il resto riprenderà al prossimo run.", file=sys.stderr)
            break

    items = []
    review = []
    counts = {"high": 0, "medium": 0, "review": 0, "none": 0}

    for rk, entry in selected.items():
        rec = cache.get(rk)
        if not rec:
            continue
        meta = meta_map.get(rk) or {}
        st = rec.get("status", "none")
        counts[st] = counts.get(st, 0) + 1

        if st == "none":
            continue

        out_obj = {
            "name": entry.get("name") or rec["repo"].split("/")[1],
            "game": entry.get("game") or entry.get("name") or "",
            "repo": rec["repo"],
            "repo_url": rec["repo_url"],
            "releases_url": rec.get("latest_release_url") or f"{rec['repo_url']}/releases",
            "latest_tag": rec.get("latest_tag") or "",
            "latest_release_date": rec.get("latest_release_date") or "",
            "latest_apk_url": rec.get("latest_apk_url") or "",
            "latest_apk_name": rec.get("latest_apk_name") or "",
            "latest_apk_size": rec.get("latest_apk_size") or 0,
            "original_platform": entry.get("original_platform") or "—",
            "port_type": entry.get("port_type") or "recomp?",
            "source_catalog": entry.get("source_catalog") or "recompa",
            "recompa_id": entry.get("recompa_id") or "",
            "stars": meta.get("stargazerCount", rec.get("stars", 0)),
            "pushed_at": meta.get("pushedAt", rec.get("pushed_at", "")),
            "archived": meta.get("isArchived", rec.get("archived", False)),
            "confidence": st,
            "evidence": rec.get("evidence") or [],
            "steam_related": rec.get("steam_related", True),
            "cover": entry.get("cover") or "",
            "hero": entry.get("hero") or "",
            "screenshots": (entry.get("screenshots") or [])[:4],
            "genres": entry.get("genres") or [],
            "added_at": entry.get("added_at") or "",
        }
        if st in ("high", "medium"):
            items.append(out_obj)
        else:
            review.append(out_obj)

    rank = {"high": 0, "medium": 1, "review": 2}
    sort_key = lambda x: (rank.get(x["confidence"], 9), -int(x["stars"]), x["name"].lower())
    items.sort(key=sort_key)
    review.sort(key=sort_key)

    # Raggruppa per gioco: una card con varianti per ogni repo disponibile
    from collections import defaultdict
    game_groups = defaultdict(list)
    for x in items + review:
        gkey = x["game"].lower().strip()
        game_groups[gkey].append(x)
    
    grouped_items = []
    for gkey, members in game_groups.items():
        if len(members) == 1:
            grouped_items.append(members[0])
        else:
            primary = members[0]
            primary["variants"] = [
                {
                    "repo": m["repo"],
                    "repo_url": m["repo_url"],
                    "confidence": m["confidence"],
                    "stars": m["stars"],
                }
                for m in members[1:]
            ]
            grouped_items.append(primary)
    
    # Filter and sort grouped items
    grouped_items = [x for x in grouped_items if x["confidence"] in ("high", "medium")]
    grouped_items.sort(key=sort_key)

    # Novità: entries aggiunte al catalogo negli ultimi 7 giorni con Steam Cloud
    in_list = {x["repo"].lower(): x["confidence"] for x in grouped_items}
    recent_cutoff = datetime.now(timezone.utc) - timedelta(days=7)
    recent_added = []
    for rk, entry in selected.items():
        added = entry.get("added_at") or ""
        if not added:
            continue
        try:
            dt = datetime.fromisoformat(added.replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if dt < recent_cutoff:
            continue
        rec = cache.get(rk) or {}
        conf = in_list.get(rk, "")
        # Solo se ha Steam Cloud
        if not conf:
            continue
        # ...e solo se la sincronizzazione è Steam (es. Dark Cloud 2 usa cloud
        # non-Steam: va nella sezione Non-Steam, non nelle Novità)
        steam_rel = rec.get("steam_related", True)
        if not steam_rel:
            continue
        recent_added.append({
            "repo": entry.get("repo") or rec.get("repo") or "",
            "repo_url": rec.get("repo_url") or f"https://github.com/{entry.get('repo', '')}",
            "game": entry.get("game") or entry.get("name") or "",
            "name": entry.get("name") or "",
            "port_type": entry.get("port_type") or "",
            "original_platform": entry.get("original_platform") or "—",
            "cover": entry.get("cover") or "",
            "hero": entry.get("hero") or "",
            "screenshots": (entry.get("screenshots") or [])[:4],
            "genres": entry.get("genres") or [],
            "added_at": added,
            "in_cloud_list": True,
            "steam_related": True,
            "confidence": conf,
            "stars": rec.get("stars") or 0,
            "pushed_at": rec.get("pushed_at") or "",
            "latest_tag": rec.get("latest_tag") or "",
            "latest_apk_url": rec.get("latest_apk_url") or "",
            "latest_apk_name": rec.get("latest_apk_name") or "",
            "latest_apk_size": rec.get("latest_apk_size") or 0,
        })
    recent_added.sort(key=lambda x: x["added_at"], reverse=True)

    steam_items = [x for x in grouped_items if x.get("steam_related", True)]
    non_steam_items = [x for x in grouped_items if not x.get("steam_related", True)]

    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sources": sources_used,
        "types_filter": "all" if args.all_types else sorted(allowed_types),
        "stats": {
            "total_catalog_repos": len(raw_entries),
            "scanned_android_recomps": len(selected),
            "skipped_breakdown": skip_reasons,
            "missing_or_deleted_repos": missing_repos,
            "high_confidence": len([x for x in steam_items if x["confidence"] == "high"]),
            "medium_confidence": len([x for x in steam_items if x["confidence"] == "medium"]),
            "review_negated_or_planned": len(review),
            "non_steam_games": len(non_steam_items),
            "no_signal": counts["none"],
            "recent_added_7d": len(recent_added),
        },
        "items": grouped_items,
        "review": review,
        "recent_added": recent_added,
    }

    save_json(cache_path, cache)
    save_json(output_path, result)
    print(f"[OK] Scritto {output_path}: games={len(grouped_items)}, high={len([x for x in grouped_items if x['confidence']=='high'])}, medium={len([x for x in grouped_items if x['confidence']=='medium'])}, recent={len(recent_added)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
