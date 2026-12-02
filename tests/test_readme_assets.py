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
    committed = (ROOT / "docs" / "assets" / name).read_text()
    minidom.parseString(committed)
    assert committed == assets.build()[name], f"docs/assets/{name} is stale"
    assert "prefers-reduced-motion" in committed


def test_the_graph_only_names_tables_the_pipeline_defines():
    pipeline = (ROOT / "pipelines" / "garmin_pipeline.py").read_text()
    svg = assets.pipeline()
    names = set(re.findall(r">((?:bronze|silver|gold)_[a-z_]+)<", svg))
    assert len(names) == 8
    for name in names:
        # silver tables are registered as f"silver_{endpoint}" from the endpoint list
        endpoint = name.removeprefix("silver_")
        found = f'"{name}"' in pipeline or (name.startswith("silver_")
                                             and f'"{endpoint}"' in pipeline)
        assert found, f"{name} isn't in the pipeline"


def test_the_phone_picture_is_marked_synthetic():
    assert "synthetic example" in assets.phone()


def test_readme_shows_every_graphic():
    readme = (ROOT / "README.md").read_text()
    for name in ("pipeline.svg", "phone.svg", "daily.svg"):
        assert f"docs/assets/{name}" in readme
