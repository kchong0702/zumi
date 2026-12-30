use std::collections::BTreeMap;

use reqwest::Url;
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::connections::{Account, Authorization};

use super::catalog::{Item, Kind, Permission, Server, SkillFiles, Write};

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Status {
    BuiltIn,
    Available,
    Active,
    UpdateAvailable,
    ReconnectNeeded,
    NotSetUp,
}

#[derive(Serialize)]
pub(crate) struct ProviderName {
    pub(crate) id: &'static str,
    pub(crate) name: &'static str,
}

#[derive(Serialize)]
pub(crate) struct Listed {
    pub(crate) id: String,
    pub(crate) kind: Kind,
    pub(crate) name: String,
    pub(crate) description: String,
    pub(crate) category: String,
    pub(crate) version: String,
    pub(crate) publisher: String,
    pub(crate) instruction: Option<String>,
    pub(crate) transport: Option<&'static str>,
    pub(crate) url: Option<Url>,
    pub(crate) tools: Vec<String>,
    pub(crate) permissions: Vec<Permission>,
    pub(crate) status: Status,
    pub(crate) provider: Option<ProviderName>,
    pub(crate) account: Option<String>,
}

#[derive(Deserialize)]
pub(crate) struct Approval {
    pub(crate) version: String,
    pub(crate) authorization: Option<Authorization>,
}

pub(crate) struct Install {
    pub(crate) user_id: Uuid,
    pub(crate) kind: Kind,
    pub(crate) item_id: String,
    pub(crate) version: String,
    pub(crate) digest: Option<String>,
    pub(crate) files: Option<SkillFiles>,
    pub(crate) tools: Option<Vec<String>>,
}

pub(crate) struct Offered {
    pub(crate) name: String,
    pub(crate) write: Option<Write>,
}

pub(crate) struct Connected {
    pub(crate) id: String,
    pub(crate) url: Url,
    pub(crate) provider: String,
    pub(crate) tools: BTreeMap<String, Offered>,
    pub(crate) reconnect_needed: bool,
}

pub(crate) fn reconnect_needed(
    item: &Item,
    server: &Server,
    version: &str,
    account: Option<&Account>,
) -> bool {
    account.is_none_or(|account| {
        account.reconnect_needed
            || (version == item.version
                && !server
                    .scopes
                    .iter()
                    .all(|scope| account.scopes.contains(scope)))
    })
}

pub(crate) fn is_loopback(redirect_uri: &str) -> bool {
    redirect_uri
        .strip_prefix("http://127.0.0.1:")
        .is_some_and(|port| {
            port.parse::<u16>()
                .is_ok_and(|parsed| parsed > 0 && parsed.to_string() == port)
        })
}
