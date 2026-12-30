import shutil
from pathlib import Path

import pytest

from src.agents import load_agents
from src.core.config import AgentSettings, ModelSettings, Settings

GREETER = AgentSettings(
    name="greeter",
    path=Path(__file__).parent / "fixtures" / "greeter" / "profile.yaml",
    model="gpt-6-luna",
)
MODELS = {
    "gpt-6-luna": ModelSettings(family="openai", provider="openai"),
    "claude-opus-5-5": ModelSettings(family="claude", provider="anthropic"),
    "gateway-claude": ModelSettings(family="claude", provider="gateway"),
}


def test_the_registry_loads_every_agent_the_settings_list():
    agents = load_agents((GREETER,), MODELS)

    assert list(agents) == ["greeter"]
    assert agents["greeter"].model == "gpt-6-luna"
    assert agents["greeter"].model_provider == "openai"
    assert agents["greeter"].system_prompt == GREETER.path.parent / "prompts/system.md"
    assert agents["greeter"].skills == GREETER.path.parent / "skills"


def test_an_agent_reads_its_model_familys_prompt_variant_on_any_provider(
    tmp_path: Path,
):
    shutil.copytree(GREETER.path.parent, tmp_path, dirs_exist_ok=True)
    variant = tmp_path / "prompts/system.claude.md"
    variant.write_text((tmp_path / "prompts/system.md").read_text())
    settings = GREETER.model_copy(update={"path": tmp_path / "profile.yaml"})

    prompts = {
        model: load_agents((settings.model_copy(update={"model": model}),), MODELS)[
            "greeter"
        ].system_prompt
        for model in MODELS
    }

    assert prompts == {
        "gpt-6-luna": tmp_path / "prompts/system.md",
        "claude-opus-5-5": variant,
        "gateway-claude": variant,
    }


def test_an_archived_family_variant_is_skipped_for_the_default_prompt(
    tmp_path: Path,
):
    shutil.copytree(GREETER.path.parent, tmp_path, dirs_exist_ok=True)
    default = tmp_path / "prompts/system.md"
    (tmp_path / "prompts/system.claude.md").write_text(
        default.read_text().replace('status: "active"', 'status: "archived"')
    )
    settings = GREETER.model_copy(
        update={"path": tmp_path / "profile.yaml", "model": "claude-opus-5-5"}
    )

    [agent] = load_agents((settings,), MODELS).values()

    assert agent.system_prompt == default


def test_an_unknown_model_family_is_refused():
    with pytest.raises(ValueError, match="Input should be 'claude', 'glm' or 'openai'"):
        ModelSettings.model_validate({"family": "gpt", "provider": "openai"})


def test_config_toml_lists_agents_as_tables(tmp_path: Path, monkeypatch):
    toml = tmp_path / "config.toml"
    price = (
        "{input_per_mtok = 1, output_per_mtok = 2, cached_read_per_mtok = 1,"
        " cache_write_per_mtok = 1, cache_write_1h_per_mtok = 1}"
    )
    toml.write_text(
        '[models.gpt-6-luna]\nfamily = "openai"\nprovider = "openai"\n\n'
        '[models."glm-5.3"]\nfamily = "glm"\nprovider = "gateway"\n\n'
        "[spend.tool_prices]\ntavily = 1\nexa = 1\nbrave = 1\n\n"
        f'[spend.prices]\ngpt-6-luna = {price}\n"glm-5.3" = {price}\n\n'
        '[[agents]]\nname = "greeter"\npath = "src/agents/greeter/profile.yaml"\n'
        'model = "gpt-6-luna"\nmax_tokens = 1234\n'
    )
    monkeypatch.setenv("ZUMI_HARNESS_CONFIG", str(toml))

    settings = Settings()
    [agent] = settings.agents

    assert set(settings.models) == {"gpt-6-luna", "glm-5.3"}
    assert (agent.name, agent.max_tokens) == ("greeter", 1234)
    assert agent.path.is_absolute()
    assert agent.path.parts[-4:] == ("src", "agents", "greeter", "profile.yaml")


def test_an_agent_on_a_model_the_config_does_not_offer_is_refused(
    tmp_path: Path, monkeypatch
):
    toml = tmp_path / "config.toml"
    toml.write_text(
        '[models.gpt-6-luna]\nfamily = "openai"\nprovider = "openai"\n\n'
        '[[agents]]\nname = "greeter"\npath = "p.yaml"\n'
        'model = "gpt-9"\n'
    )
    monkeypatch.setenv("ZUMI_HARNESS_CONFIG", str(toml))

    with pytest.raises(ValueError, match="which \\[models\\] does not offer"):
        Settings()


def test_an_agent_falling_back_to_a_model_the_config_does_not_offer_is_refused(
    tmp_path: Path, monkeypatch
):
    toml = tmp_path / "config.toml"
    toml.write_text(
        '[models.gpt-6-luna]\nfamily = "openai"\nprovider = "openai"\n\n'
        '[[agents]]\nname = "greeter"\npath = "p.yaml"\n'
        'model = "gpt-6-luna"\n'
        'fallbacks = ["claude-sonnet-5-5"]\n'
    )
    monkeypatch.setenv("ZUMI_HARNESS_CONFIG", str(toml))

    with pytest.raises(
        ValueError, match="greeter runs claude-sonnet-5-5, which \\[models\\]"
    ):
        Settings()


def test_an_agent_with_a_choice_of_a_model_the_config_does_not_offer_is_refused(
    tmp_path: Path, monkeypatch
):
    toml = tmp_path / "config.toml"
    toml.write_text(
        '[models.gpt-6-luna]\nfamily = "openai"\nprovider = "openai"\n\n'
        '[[agents]]\nname = "greeter"\npath = "p.yaml"\n'
        'model = "gpt-6-luna"\n'
        'choices.quick = { model = "glm-5.3", criteria = "Chat" }\n'
    )
    monkeypatch.setenv("ZUMI_HARNESS_CONFIG", str(toml))

    with pytest.raises(ValueError, match="greeter runs glm-5.3, which \\[models\\]"):
        Settings()
