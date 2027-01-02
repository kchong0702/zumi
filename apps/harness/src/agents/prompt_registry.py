import asyncio
import sys
from collections.abc import Mapping
from pathlib import Path
from string import Template

import mlflow
import structlog
from mlflow import MlflowClient
from mlflow.exceptions import MlflowException
from mlflow.protos.databricks_pb2 import RESOURCE_DOES_NOT_EXIST, ErrorCode
from requests import RequestException

from src.agents.prompt import is_active, live_prompts, read_file

PRODUCTION = "production"


def _prompt_files() -> dict[str, Path]:
    """The agents' and features' active prompt files, by name in MLflow, such as
    agents.zumi.system"""
    src = Path(__file__).parents[1]
    return {
        ".".join(
            part
            for part in path.relative_to(src).with_suffix("").parts
            if part != "prompts"
        ): path
        for folder in ("agents", "features")
        for path in sorted((src / folder).rglob("prompts/**/*.md"))
        if is_active(path)
    }


def _number(version: str) -> tuple[int, ...]:
    """The version as numbers, so 1.10 comes after 1.9"""
    return tuple(int(part) for part in version.split("."))


def _published(client: MlflowClient, name: str) -> dict[str, str]:
    """The texts of the prompt's published versions in MLflow, by our version"""
    try:
        return {
            version.tags["version"]: str(version.template)
            for version in client.search_prompt_versions(name)
            if "version" in version.tags
        }
    except MlflowException as error:
        if error.error_code == ErrorCode.Name(RESOURCE_DOES_NOT_EXIST):
            return {}
        raise


def publish_prompts(files: Mapping[str, Path]) -> list[str]:
    """Copies each prompt file newer than MLflow's versions there and marks it
    production; returns the prompts whose text changed without a new version"""
    client = MlflowClient()
    unraised: list[str] = []
    for name, path in files.items():
        meta, text = read_file(path)
        published = _published(client, name)
        if all(_number(meta.version) > _number(version) for version in published):
            added = client.register_prompt(name, text)
            client.set_prompt_alias(name, PRODUCTION, added.version)
            client.set_prompt_version_tag(name, added.version, "version", meta.version)
        elif published.get(meta.version, text) != text:
            unraised.append(name)
    return unraised


def refresh_prompts() -> None:
    """Takes each prompt's production text from MLflow, or the file's when MLflow has
    none or its $names aren't the ones the code fills"""
    for name, path in _prompt_files().items():
        found = mlflow.genai.load_prompt(
            f"prompts:/{name}@{PRODUCTION}", allow_missing=True, cache_ttl_seconds=0
        )
        if found and set(Template(str(found.template)).get_identifiers()) == set(
            Template(read_file(path)[1]).get_identifiers()
        ):
            live_prompts[path] = str(found.template)
            continue
        if found:
            structlog.stdlib.get_logger().warning(
                "the production prompt needs other names than the code fills",
                prompt=name,
            )
        live_prompts.pop(path, None)


async def follow_prompts(refresh_s: float) -> None:
    """Publishes the prompts once, then refreshes them every refresh_s; while MLflow
    doesn't answer, keeps the texts there are and logs only the first failure"""
    logger = structlog.stdlib.get_logger()
    published = failed = False
    while True:
        try:
            if not published:
                if unraised := await asyncio.to_thread(
                    publish_prompts, _prompt_files()
                ):
                    logger.error("raise the version of prompts", prompts=unraised)
                published = True
            await asyncio.to_thread(refresh_prompts)
            failed = False
        except (MlflowException, RequestException):
            if not failed:
                logger.exception("prompts stay as they are until MLflow answers")
            failed = True
        await asyncio.sleep(refresh_s)


def main() -> None:
    """Publishes the prompt files named on the command line; exits 1 when one's text
    changed without a new version"""
    named = {Path(argument).resolve() for argument in sys.argv[1:]}
    unraised = publish_prompts(
        {
            name: path
            for name, path in _prompt_files().items()
            if path.resolve() in named
        }
    )
    if unraised:
        sys.exit(f"Raise the version of: {', '.join(unraised)}")


if __name__ == "__main__":
    main()
