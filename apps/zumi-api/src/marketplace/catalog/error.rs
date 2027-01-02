use std::io;

use rmcp::model::SkillValidationError;

#[derive(Debug, thiserror::Error)]
pub enum SkillError {
    #[error("its files could not be read: {0}")]
    Read(#[from] io::Error),
    #[error("it has no SKILL.md that starts with front matter between --- lines")]
    NoFrontmatter,
    #[error("its front matter is invalid: {0}")]
    Frontmatter(#[from] yaml_serde::Error),
    #[error("{0}")]
    Invalid(#[from] SkillValidationError),
}

#[derive(Debug, thiserror::Error)]
pub enum Problem {
    #[error("another item has the same id")]
    Repeated,
    #[error("{0} is empty")]
    Empty(&'static str),
    #[error("a skill has no server")]
    SkillServer,
    #[error("an MCP server needs its server, and has no instruction, digest or built_in")]
    NotAServer,
    #[error("its server's address must start with https://")]
    ServerUrl,
    #[error("there is no provider {0}")]
    Provider(String),
    #[error("another item has a tool named {0}")]
    Tool(String),
    #[error("Zumi has a tool named {0}")]
    OwnTool(String),
    #[error("a skill needs an instruction")]
    NoInstruction,
    #[error("a built-in has no digest, since its files aren't served")]
    BuiltInDigest,
    #[error("a skill that can be installed needs the digest of its files, {0}")]
    NoDigest(String),
    #[error("its files have the digest {0}, not the one the catalog pins")]
    Digest(String),
    #[error("{0}")]
    Skill(#[from] SkillError),
}

#[derive(Debug, thiserror::Error)]
pub enum CatalogError {
    #[error("the catalog could not be read: {0}")]
    Read(#[from] io::Error),
    #[error("the catalog is malformed: {0}")]
    Malformed(#[from] yaml_serde::Error),
    #[error("the catalog's item {id} is invalid: {problem}")]
    Item { id: String, problem: Problem },
}
