"""The README's animated SVGs: up to date, valid, and true to the pipeline."""

import importlib.util
import re
from pathlib import Path
from xml.dom import minidom

import pytest

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("assets", ROOT / "scripts" / "make_readme_assets.py")
assets = importlib.util.module_from_spec(spec)
spec.loader.exec_module(assets)


@pytest.mark.parametrize("name", ["pipeline.svg", "phone.svg", "daily.svg"])
def test_committed_svgs_are_valid_and_up_to_date(name):
    """Regenerate with: python scripts/make_readme_assets.py"""
    committed = (ROOT / "docs" / "assets" / name).read_text(encoding="utf-8")
    minidom.parseString(committed)
    assert committed == assets.build()[name], f"docs/assets/{name} is stale"
    assert "prefers-reduced-motion" in committed


def test_the_graph_only_names_tables_the_pipeline_defines():
    pipeline = (ROOT / "pipelines" / "garmin_pipeline.py").read_text(encoding="utf-8")
    # silver tables are registered as silver_<endpoint> for each endpoint in the list
    assert 'target = f"silver_{endpoint}"' in pipeline
    svg = assets.pipeline()
    names = set(re.findall(r">((?:bronze|silver|gold)_[a-z_]+)<", svg))
    assert len(names) == 8
    for name in names:
        endpoint = name.removeprefix("silver_")
        found = f'"{name}"' in pipeline or (name.startswith("silver_")
                                             and f'"{endpoint}"' in pipeline)
        assert found, f"{name} isn't in the pipeline"


def test_the_phone_picture_is_marked_synthetic():
    assert "synthetic example" in assets.phone()


def test_readme_links_carry_the_current_fingerprint():
    """A redrawn graphic gets a new address, so no cache can show the old one."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for name, text in assets.build().items():
        assert f"docs/assets/{name}?v={assets.fingerprint(text)}" in readme, (
            f"README links an old {name}: run python scripts/make_readme_assets.py")


def test_stamp_replaces_an_old_fingerprint():
    out = assets.stamp('<img src="docs/assets/a.svg?v=deadbeef">', {"a.svg": "new"})
    assert out == f'<img src="docs/assets/a.svg?v={assets.fingerprint("new")}">'


def test_reduced_motion_shows_the_finished_ring():
    assert "stroke-dasharray: 344 465 !important" in assets.phone()
    assert "stroke-dasharray: 344 465; }" in assets.phone()  # 74% of 2 * pi * 74
