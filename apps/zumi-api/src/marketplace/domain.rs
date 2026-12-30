use serde::{Deserialize, Serialize};
use uuid::Uuid;

use super::catalog::{Content, Item, Kind, Permission, SkillFiles};

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum Status {
    BuiltIn,
    Available,
    Active,
    UpdateAvailable,
}

#[derive(Serialize)]
struct ProviderName {
    id: String,
    name: String,
}

#[derive(Serialize)]
pub(crate) struct Listed {
    id: String,
    kind: Kind,
    name: String,
    description: String,
    category: String,
    version: String,
    publisher: String,
    instruction: Option<String>,
    transport: Option<String>,
    url: Option<String>,
    tools: Vec<String>,
    permissions: Vec<Permission>,
    status: Status,
    provider: Option<ProviderName>,
    account: Option<String>,
}

impl Listed {
    pub(crate) fn new(item: &Item, installed: Option<&str>) -> Self {
        let (instruction, status) = match (&item.content, installed) {
            (Content::BuiltIn { instruction }, _) => (instruction, Status::BuiltIn),
            (Content::Skill { instruction, .. }, None) => (instruction, Status::Available),
            (Content::Skill { instruction, .. }, Some(version)) if version == item.version => {
                (instruction, Status::Active)
            }
            (Content::Skill { instruction, .. }, Some(_)) => (instruction, Status::UpdateAvailable),
        };

        Self {
            id: item.id.clone(),
            kind: item.kind,
            name: item.name.clone(),
            description: item.description.clone(),
            category: item.category.clone(),
            version: item.version.clone(),
            publisher: item.publisher.clone(),
            instruction: Some(instruction.clone()),
            transport: None,
            url: None,
            tools: Vec::new(),
            permissions: item.permissions.clone(),
            status,
            provider: None,
            account: None,
        }
    }
}

#[derive(Deserialize)]
pub(crate) struct Approval {
    pub(crate) version: String,
}

pub(crate) struct Install {
    pub(crate) user_id: Uuid,
    pub(crate) kind: Kind,
    pub(crate) item_id: String,
    pub(crate) version: String,
    pub(crate) digest: Option<String>,
    pub(crate) files: Option<SkillFiles>,
}
