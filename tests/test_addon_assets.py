from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "cactus_whistle"


def test_is_one_minimal_addon_without_custom_component_or_frontend():
    assert (ROOT / "repository.yaml").is_file()
    assert not (ROOT / "custom_components").exists()
    assert not (ROOT / "hacs.json").exists()
    assert not (ROOT / "compose.yaml").exists()
    assert not list(ADDON.rglob("*.js"))
    assert not list(ADDON.rglob("*.html"))


def test_addon_metadata_is_locked_down_and_uses_wyoming_port():
    config = yaml.safe_load((ADDON / "config.yaml").read_text())
    assert config["slug"] == "cactus_whistle"
    assert config["host_network"] is False
    assert config["homeassistant_api"] is False
    assert config["hassio_api"] is False
    assert config["privileged"] == []
    assert config["tmpfs"] is True
    assert config["ports"]["10301/tcp"] is None
    assert "discovery" not in config
    assert set(config["options"]) == {"threads", "keywords"}


def test_assets_are_pinned_and_runtime_uses_wyoming_only():
    downloader = (ADDON / "download_assets.py").read_text()
    server = (ADDON / "whistle_server/server.py").read_text()
    dockerfile = (ADDON / "Dockerfile").read_text()
    assert "MODEL_REVISION = \"88cb00eeb8928ddbcd410b491584f938ba030b07\"" in downloader
    assert "MODEL_SHA256 = \"b6e02f048568ac5d01a2042556c658061e699acbc0aa2a1439f52f3d461dffeb\"" in downloader
    assert "from wyoming" in server
    assert "supports_transcript_streaming\": False" in server
    assert "aiohttp" not in server
    assert "CACTUS_TELEMETRY=0" in dockerfile
    assert "chmod -R a-w /opt/whistle/assets" in dockerfile


def test_repository_descriptor_is_valid_yaml():
    repository = yaml.safe_load((ROOT / "repository.yaml").read_text())
    assert repository["name"] == "Cactus Whistle Add-ons"
    assert not repository["url"].endswith("sompute-whistle-ha")
