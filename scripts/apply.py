#!/usr/bin/env python3
"""Repeatable job-application pipeline driven by profile/profile.yaml.

Applications live outside git in APPLICATIONS_DIR (configured via env var or a
gitignored .env.local in the repo root; see .env.example). Each application sits
under <APPLICATIONS_DIR>/<company>/<position>/ and produces:

    Saahil-Mehta-Resume-<hash6>.pdf
    Saahil-Mehta-Cover-Letter-<hash6>.pdf   (when letter.md is present)

where <hash6> is sha256("<company>/<position>".lower())[:6]. The public resume
keeps no suffix (Saahil-Mehta-Resume.pdf).

Usage:
    python scripts/apply.py init google/staff-fde-data-cloud [--letter]
    python scripts/apply.py render google/staff-fde-data-cloud [--previews]
    python scripts/apply.py lookup a4f9c2
    python scripts/apply.py list
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_cv  # noqa: E402
import make_letter  # noqa: E402
from render_profile import PROFILE, ProfileError, ROOT, load_profile  # noqa: E402

ENV_LOCAL = ROOT / ".env.local"
PREVIEW_ROOT = Path("/tmp/apply-previews")

# Technical terms checked when jd.md is present (case-insensitive word-boundary match).
TECH_TERMS = [
    "python", "sql", "nosql", "graph db", "graph dbs", "postgres", "postgresql",
    "typescript", "javascript", "golang", "java", "scala",
    "gcp", "google cloud", "bigquery", "vertex ai", "gemini", "cloud run", "gke",
    "kubernetes", "cloud sql", "spanner", "alloydb", "dataproc", "dataflow", "pubsub",
    "pub/sub", "composer", "airflow", "dagster", "dbt", "spark", "pyspark", "databricks",
    "snowflake", "kafka", "terraform", "pulumi", "ci/cd", "github actions", "cloud build",
    "docker", "fastapi", "fastmcp", "next.js", "mcp", "rag", "llm", "llms", "agentic",
    "agents", "multi-agent", "evals", "eval", "evaluation", "langgraph", "crewai", "adk",
    "vercel ai sdk", "openmetadata", "semantic layer", "lakehouse", "data mesh", "iam",
    "pii", "masking", "governance", "finops", "observability", "monitoring", "lightdash",
    "looker", "power bi", "ml", "machine learning", "analytics", "etl", "elt", "streaming",
]

# Truthful adjacent technologies: if a JD asks for the key and the CV or skills_inventory
# already names one of the values, surface it so the overlay can name it explicitly.
ADJACENT_TECH: dict[str, list[str]] = {
    "postgres": ["cloud sql", "postgresql"],
    "postgresql": ["cloud sql", "postgres"],
    "nosql": ["graph db", "graph dbs"],
    "graph db": ["graph dbs", "nosql"],
    "kubernetes": ["gke"],
    "gke": ["kubernetes"],
    "monitoring": ["observability", "alerting", "cloud monitoring"],
    "observability": ["monitoring", "alerting", "cloud monitoring"],
    "machine learning": ["ml", "sentiment analysis"],
    "ml": ["machine learning"],
    "multi-agent": ["two-stage", "agentic", "agents", "langgraph", "crewai", "adk"],
    "agentic": ["agents", "llm", "adk", "langgraph", "crewai", "vercel ai sdk"],
    "evaluation": ["eval", "evals"],
    "evals": ["eval", "evaluation"],
    "ci/cd": ["github actions", "cloud build"],
    "etl": ["dbt", "dagster", "airflow"],
    "elt": ["dbt", "dagster", "airflow"],
    "lakehouse": ["bigquery", "data lake"],
    "composer": ["airflow"],
    "google cloud": ["gcp"],
    "gcp": ["google cloud"],
    "llms": ["llm"],
    "llm": ["llms"],
}

NUMBER_RE = re.compile(r"\b\d[\d,\.]*(?:[kKmMbB%+]|\+)?\b")
TAG_RE = re.compile(r"<[^>]+>")


def parse_env_local(path: Path = ENV_LOCAL) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        values[k.strip()] = os.path.expanduser(v)
    return values


def resolve_applications_dir(cli_dir: Path | None = None) -> Path:
    if cli_dir is not None:
        return cli_dir.expanduser().resolve()
    env_val = os.environ.get("APPLICATIONS_DIR")
    if env_val:
        return Path(os.path.expanduser(env_val)).resolve()
    local_val = parse_env_local().get("APPLICATIONS_DIR")
    if local_val:
        return Path(local_val).resolve()
    return (ROOT / "applications").resolve()


def normalize_slug(slug: str) -> str:
    parts = [p.strip().strip("/") for p in slug.strip().strip("/").split("/") if p.strip()]
    if len(parts) != 2:
        raise ProfileError(f"slug must be <company>/<position>, got {slug!r}")
    return f"{parts[0]}/{parts[1]}"


def slug_hash(slug: str) -> str:
    norm = normalize_slug(slug).lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:6]


def resume_filename(slug: str) -> str:
    return f"Saahil-Mehta-Resume-{slug_hash(slug)}.pdf"


def letter_filename(slug: str) -> str:
    return f"Saahil-Mehta-Cover-Letter-{slug_hash(slug)}.pdf"


def _norm_num(token: str) -> str:
    return token.lower().replace(",", "").rstrip("+")


def audit_numbers(overlay_text: str, profile_text: str) -> list[str]:
    """Return numeric tokens in overlay_text not present in profile_text."""
    profile_nums = {_norm_num(m.group(0)) for m in NUMBER_RE.finditer(profile_text)}
    # Also allow abbreviated thousands (e.g. 800k when 800,000 is in profile)
    expanded = set(profile_nums)
    for n in list(profile_nums):
        if n.endswith("000") and n[:-3].isdigit():
            expanded.add(f"{n[:-3]}k")
        if n.endswith("k") and n[:-1].isdigit():
            expanded.add(f"{n[:-1]}000")

    unmatched: list[str] = []
    seen: set[str] = set()
    for m in NUMBER_RE.finditer(overlay_text):
        raw = m.group(0)
        norm = _norm_num(raw)
        if norm in seen:
            continue
        seen.add(norm)
        # Skip single-digit counts and calendar years
        if norm.isdigit() and (len(norm) == 1 or (2015 <= int(norm) <= 2035)):
            continue
        if norm not in expanded:
            unmatched.append(raw)
    return unmatched


def _has_term(text: str, term: str) -> bool:
    pat = re.compile(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])")
    return bool(pat.search(text))


def _inventory_text(profile_data: dict | None) -> str:
    if not profile_data:
        return ""
    parts: list[str] = []
    for section in ("skills", "skills_inventory"):
        block = profile_data.get(section) or {}
        if isinstance(block, dict):
            for items in block.values():
                parts.extend(str(x) for x in (items or []))
    return " ".join(parts).lower()


def jd_keyword_coverage(
    jd_text: str,
    rendered_html: str,
    profile_data: dict | None = None,
) -> tuple[list[str], list[tuple[str, str]], list[str]]:
    """Return (matched, available[(jd_term, source)], missing) against rendered CV text."""
    plain_cv = TAG_RE.sub(" ", rendered_html).lower()
    inv_text = _inventory_text(profile_data)
    jd_lower = jd_text.lower()
    matched: list[str] = []
    available: list[tuple[str, str]] = []
    missing: list[str] = []
    for term in TECH_TERMS:
        if not _has_term(jd_lower, term):
            continue
        if _has_term(plain_cv, term):
            matched.append(term)
            continue
        if inv_text and _has_term(inv_text, term):
            available.append((term, "skills_inventory"))
            continue
        via = next(
            (cand for cand in ADJACENT_TECH.get(term, []) if _has_term(plain_cv, cand) or (inv_text and _has_term(inv_text, cand))),
            None,
        )
        if via:
            available.append((term, f"via {via}"))
        else:
            missing.append(term)
    return matched, available, missing


def export_previews(pdf_path: Path, out_dir: Path, prefix: str) -> list[Path]:
    import fitz

    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with fitz.open(pdf_path) as doc:
        for i, page in enumerate(doc, start=1):
            pix = page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
            target = out_dir / f"{prefix}-page-{i}.png"
            pix.save(target)
            written.append(target)
    return written


def cmd_init(app_dir: Path, slug: str, with_letter: bool) -> int:
    norm = normalize_slug(slug)
    folder = app_dir / norm
    folder.mkdir(parents=True, exist_ok=True)
    h = slug_hash(norm)

    jd_file = folder / "jd.md"
    if not jd_file.exists():
        jd_file.write_text(f"# {norm}\n\nURL: \n\n<!-- Paste job description below -->\n", encoding="utf-8")

    overlay_file = folder / "overlay.yaml"
    if not overlay_file.exists():
        overlay_file.write_text(
            "# Tailored CV overlay. Only select, order and reword verified facts from profile/profile.yaml.\n"
            "tagline: \"Data & AI Platform Engineer · GCP, BigQuery, Production LLMs & Governance\"\n"
            "skills_position: top\n"
            "show_projects: false\n"
            "# summary: >-\n"
            "#   ...\n",
            encoding="utf-8",
        )

    if with_letter:
        letter_file = folder / "letter.md"
        if not letter_file.exists():
            company, role = norm.split("/")
            letter_file.write_text(
                "---\n"
                "date: \n"
                "recipient: Hiring team\n"
                f"company: {company.replace('-', ' ').title()}\n"
                f"role: {role.replace('-', ' ').title()}\n"
                "# logo: logo.svg\n"
                "greeting: Dear hiring team,\n"
                "signoff: Kind regards,\n"
                "---\n\n"
                "Opening paragraph.\n",
                encoding="utf-8",
            )

    print(f"initialised {folder} (hash: {h})")
    print(f"  resume target: {resume_filename(norm)}")
    return 0


def cmd_render(app_dir: Path, slug: str, previews: bool) -> int:
    norm = normalize_slug(slug)
    folder = app_dir / norm
    overlay_file = folder / "overlay.yaml"
    if not overlay_file.exists():
        print(f"missing {overlay_file}", file=sys.stderr)
        return 1

    base_data = load_profile()
    overlay = make_cv.load_overlay(overlay_file)
    tailored = make_cv.apply_overlay(base_data, overlay)

    cv_out = folder / resume_filename(norm)
    cv_pages = make_cv.write_pdf(tailored, out=cv_out, stamp_hash=False)
    print(f"wrote {cv_out} ({cv_pages} page{'s' if cv_pages != 1 else ''}, {cv_out.stat().st_size // 1024} KB)")

    failed = False
    if cv_pages > make_cv.MAX_PAGES:
        print(f"ERROR: CV runs to {cv_pages} pages (limit {make_cv.MAX_PAGES})", file=sys.stderr)
        failed = True

    preview_dir = PREVIEW_ROOT / norm.replace("/", "-")
    if previews:
        for img in export_previews(cv_out, preview_dir, "resume"):
            print(f"  preview: {img}")

    # Fact-number audit
    unmatched_nums = audit_numbers(overlay_file.read_text(encoding="utf-8"), PROFILE.read_text(encoding="utf-8"))
    if unmatched_nums:
        print(f"AUDIT: numerals in overlay.yaml not found verbatim in profile.yaml: {', '.join(unmatched_nums)}")
    else:
        print("AUDIT: all numerals in overlay.yaml match profile.yaml")

    # JD keyword coverage
    jd_file = folder / "jd.md"
    if jd_file.exists():
        rendered_html = make_cv.render_html(tailored)
        matched, available, missing = jd_keyword_coverage(jd_file.read_text(encoding="utf-8"), rendered_html, base_data)
        total = len(matched) + len(available) + len(missing)
        if total:
            print(f"JD coverage ({len(matched)}/{total} direct, {len(available)} addable from inventory/adjacent):")
            if matched:
                print(f"  matched:   {', '.join(matched)}")
            if available:
                print(f"  available: {', '.join(f'{t} ({src})' for t, src in available)}")
            if missing:
                print(f"  missing:   {', '.join(missing)}")

    # Optional cover letter
    letter_file = folder / "letter.md"
    if letter_file.exists():
        letter = make_letter.parse_letter(letter_file)
        letter_out = folder / letter_filename(norm)
        letter_pages = make_letter.write_pdf(base_data, letter, letter_out)
        print(f"wrote {letter_out} ({letter_pages} page{'s' if letter_pages != 1 else ''})")
        if letter_pages > 1:
            print("ERROR: cover letter runs past one page", file=sys.stderr)
            failed = True
        if previews:
            for img in export_previews(letter_out, preview_dir, "letter"):
                print(f"  preview: {img}")

    return 1 if failed else 0


def _iter_apps(app_dir: Path):
    if not app_dir.exists():
        return
    for company_dir in sorted(app_dir.iterdir()):
        if not company_dir.is_dir() or company_dir.name.startswith("."):
            continue
        for pos_dir in sorted(company_dir.iterdir()):
            if not pos_dir.is_dir() or pos_dir.name.startswith("."):
                continue
            if (pos_dir / "overlay.yaml").exists() or (pos_dir / "jd.md").exists():
                yield f"{company_dir.name}/{pos_dir.name}", pos_dir


def cmd_lookup(app_dir: Path, target_hash: str) -> int:
    want = target_hash.strip().lower()
    for slug, folder in _iter_apps(app_dir):
        if slug_hash(slug) == want:
            print(f"{want} -> {slug} ({folder})")
            return 0
    print(f"no application found with hash {want!r} under {app_dir}", file=sys.stderr)
    return 1


def cmd_list(app_dir: Path) -> int:
    rows = list(_iter_apps(app_dir))
    if not rows:
        print(f"no applications under {app_dir}")
        return 0
    for slug, folder in rows:
        h = slug_hash(slug)
        has_cv = (folder / resume_filename(slug)).exists()
        has_letter = (folder / letter_filename(slug)).exists()
        flags = []
        if has_cv:
            flags.append("cv")
        if has_letter:
            flags.append("letter")
        status = ",".join(flags) if flags else "unrendered"
        print(f"{h}  {slug:<42}  [{status}]")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", type=Path, help="override APPLICATIONS_DIR")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="scaffold <company>/<position> folder")
    p_init.add_argument("slug", help="<company>/<position>")
    p_init.add_argument("--letter", action="store_true", help="also create a starter letter.md")

    p_render = sub.add_parser("render", help="render CV (and cover letter if present) and run checks")
    p_render.add_argument("slug", help="<company>/<position>")
    p_render.add_argument("--no-previews", action="store_true", help="skip writing PNG previews to /tmp")

    p_lookup = sub.add_parser("lookup", help="resolve a 6-char resume hash back to <company>/<position>")
    p_lookup.add_argument("hash", help="6-char hash from the PDF filename")

    sub.add_parser("list", help="list applications and their hashes")

    args = parser.parse_args(argv)
    app_dir = resolve_applications_dir(args.dir)
    try:
        if args.cmd == "init":
            return cmd_init(app_dir, args.slug, args.letter)
        if args.cmd == "render":
            return cmd_render(app_dir, args.slug, previews=not args.no_previews)
        if args.cmd == "lookup":
            return cmd_lookup(app_dir, args.hash)
        if args.cmd == "list":
            return cmd_list(app_dir)
    except ProfileError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
