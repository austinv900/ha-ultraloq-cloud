"""Service descriptions stay aligned with services.yaml."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1] / "custom_components" / "ultraloq_cloud"


def test_service_strings_cover_every_field() -> None:
    services = yaml.safe_load((ROOT / "services.yaml").read_text())
    strings = json.loads((ROOT / "strings.json").read_text())
    english = json.loads((ROOT / "translations" / "en.json").read_text())
    assert strings == english
    assert set(services) == set(strings["services"])
    for name, spec in services.items():
        fields = set((spec or {}).get("fields") or {})
        assert fields == set(strings["services"][name]["fields"])
        assert strings["services"][name]["name"]
        assert strings["services"][name]["description"]
