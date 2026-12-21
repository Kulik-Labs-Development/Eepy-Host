"""Steam template #28 - the config schema contract for the setup wizard.

12-20 (Max's no-guessing order): Store Region and Store Language moved from
free text to dropdowns - config_schema type "select" with the Steam store
region list and the Steam language names, the first "auto" option = the
upstream defaults (profile country / US, english). The wizard renders
type "select" as a <select>; the backend keeps passing the chosen value
through env_mapping untouched (any two-letter ISO code / Steam language
name stays valid for people who keep an existing connection).
"""

from database import SessionLocal
from models.mcp_models import MCPTemplate


def _template(tid: str) -> MCPTemplate:
    db = SessionLocal()
    try:
        t = db.query(MCPTemplate).filter(MCPTemplate.id == tid).first()
        assert t is not None, f"template {tid} not seeded"
        return t
    finally:
        db.close()


def test_steam_region_and_language_are_selects(client):
    props = _template("steam").config_schema["properties"]
    country = props["STEAM_COUNTRY"]
    language = props["STEAM_LANGUAGE"]

    for field in (country, language):
        assert field["type"] == "select"
        assert field["required"] is False
        # The first option is the auto/default (empty value = unset).
        assert field["options"][0]["value"] == ""

    country_values = {o["value"] for o in country["options"]}
    # The United Kingdom is GB - the dropdown must carry it (the classic
    # UK/GB guessing error the free text invited).
    assert "GB" in country_values and "UK" not in country_values
    for code in ("US", "DE", "FR", "JP"):
        assert code in country_values

    language_values = {o["value"] for o in language["options"]}
    # Steam names its languages in full (german, not de).
    for name in ("english", "german", "schinese", "tchinese", "koreana", "latam"):
        assert name in language_values

    # The required contract is unchanged: the key + the SteamID64.
    assert _template("steam").config_schema["required"] == [
        "STEAM_API_KEY",
        "STEAM_ID",
    ]
