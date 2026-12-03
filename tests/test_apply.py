"""Tests for scripts/apply.py: hash derivation, lookup, number audit and JD coverage."""
from pathlib import Path

import pytest

import apply
import make_cv
import make_letter
from render_profile import ProfileError, load_profile


def test_slug_hash_is_deterministic_and_case_insensitive():
    assert apply.slug_hash("google/staff-fde-data-cloud") == apply.slug_hash("Google/Staff-FDE-Data-Cloud")
    assert len(apply.slug_hash("google/staff-fde-data-cloud")) == 6
    assert apply.resume_filename("google/staff-fde-data-cloud").startswith("Saahil-Mehta-Resume-")
    assert apply.resume_filename("google/staff-fde-data-cloud").endswith(".pdf")


def test_normalize_slug_requires_company_and_position():
    assert apply.normalize_slug("google/staff-fde/") == "google/staff-fde"
    with pytest.raises(ProfileError):
        apply.normalize_slug("just-one-part")


def test_audit_numbers_catches_unverified_figures_and_allows_profile_figures():
    profile = "Served 560,000+ requests at 99.99% success across 195 GCP projects and 800,000 queries."
    ok_overlay = "Delivered 560,000+ requests at 99.99% across 195 projects and 800k queries in 2026."
    assert apply.audit_numbers(ok_overlay, profile) == []
    bad_overlay = "Delivered 950,000 requests and saved 420k EUR."
    assert apply.audit_numbers(bad_overlay, profile) == ["950,000", "420k"]


def test_jd_keyword_coverage_reports_matched_adjacent_and_missing():
    jd = "Looking for Python, BigQuery, Postgres, Kubernetes, ADK, LangGraph, PySpark, Spanner, MCP, and Eval suites on Google Cloud."
    cv_html = "<p>Built Python, BigQuery, Cloud SQL, GKE, MCP, and eval systems on Google Cloud.</p>"
    profile_data = {"skills_inventory": {"ai_agents": ["Google ADK", "LangGraph"]}}
    matched, available, missing = apply.jd_keyword_coverage(jd, cv_html, profile_data)
    assert "python" in matched and "bigquery" in matched and "mcp" in matched and "google cloud" in matched
    assert ("postgres", "via cloud sql") in available
    assert ("kubernetes", "via gke") in available
    assert ("adk", "skills_inventory") in available
    assert ("langgraph", "skills_inventory") in available
    assert "pyspark" in missing and "spanner" in missing


def test_init_and_lookup_round_trip(tmp_path, capsys):
    rc = apply.cmd_init(tmp_path, "acme/staff-ai-engineer", with_letter=True)
    assert rc == 0
    folder = tmp_path / "acme" / "staff-ai-engineer"
    assert (folder / "jd.md").exists()
    assert (folder / "overlay.yaml").exists()
    assert (folder / "letter.md").exists()

    h = apply.slug_hash("acme/staff-ai-engineer")
    assert apply.cmd_lookup(tmp_path, h) == 0
    out = capsys.readouterr().out
    assert "acme/staff-ai-engineer" in out


def test_extended_overlay_keys_and_merge_roles():
    data = load_profile()
    overlay = {
        "tagline": "Data & AI Platform Engineer",
        "skills_position": "top",
        "show_projects": False,
        "role_context": {"Associate Director, Data & Insights": "Hands-on architect"},
        "skills_custom": {"Languages": ["Python", "SQL"]},
        "volunteering": ["Google Developer Specialist", "Knowsee"],
        "merge_roles": [
            {
                "titles": ["Senior Associate, Data Science", "Associate, Data Science"],
                "title": "Senior Associate & Associate, Data Science",
                "bullets": ["**ML:** Built pipelines."],
            }
        ],
    }
    out = make_cv.apply_overlay(data, overlay)
    assert out["cv_opts"]["tagline"] == "Data & AI Platform Engineer"
    assert out["cv_opts"]["show_projects"] is False
    assert out["roles"][0]["context"] == "Hands-on architect"
    assert out["skills"] == {"Languages": ["Python", "SQL"]}
    assert [v["name"] for v in out["volunteering"]] == ["Google Developer Specialist", "Knowsee"]
    titles = [r["title"] for r in out["roles"]]
    assert "Senior Associate & Associate, Data Science" in titles
    assert "Associate, Data Science" not in titles


def test_letter_logo_front_matter(tmp_path):
    logo = tmp_path / "logo.svg"
    logo.write_text("<svg></svg>", encoding="utf-8")
    p = tmp_path / "letter.md"
    p.write_text("---\ncompany: Acme\nrole: Staff Engineer\nlogo: logo.svg\n---\nHello.\n", encoding="utf-8")
    letter = make_letter.parse_letter(p)
    assert letter["logo_uri"] == logo.resolve().as_uri()
    html = make_letter.render_html(load_profile(), letter)
    assert 'class="company-logo"' in html
