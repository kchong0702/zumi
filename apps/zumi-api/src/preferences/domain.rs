use serde::Deserialize;
use uuid::Uuid;
use validator::{Validate, ValidationError};

use crate::domain::{ApprovalMode, FollowUp, Settings};

pub(crate) fn is_tool_name(tool: &str) -> bool {
    !tool.is_empty()
        && tool
            .chars()
            .all(|letter| letter.is_ascii_alphanumeric() || matches!(letter, '_' | '-'))
}

fn validate_capabilities(capabilities: &[String]) -> Result<(), ValidationError> {
    if capabilities
        .iter()
        .any(|capability| capability.is_empty() || capability.chars().count() > 100)
    {
        return Err(ValidationError::new("capability"));
    }

    Ok(())
}

#[derive(Deserialize, Validate)]
#[serde(rename_all = "camelCase")]
pub(crate) struct PreferencesChange {
    follow_up: Option<FollowUp>,
    approvals: Option<ApprovalMode>,
    #[validate(length(max = 100), custom(function = "validate_capabilities"))]
    capabilities_off: Option<Vec<String>>,
    #[validate(range(exclusive_min = 0.0))]
    daily_limit: Option<f64>,
}

pub(crate) struct UserPreferences {
    pub(crate) user_id: Uuid,
    pub(crate) approvals: ApprovalMode,
    pub(crate) follow_up: FollowUp,
    pub(crate) capabilities_off: Vec<String>,
    pub(crate) always_allowed_tools: Vec<String>,
    pub(crate) daily_limit: Option<f64>,
}

impl UserPreferences {
    pub(crate) fn new(user_id: Uuid) -> Self {
        Self {
            user_id,
            approvals: ApprovalMode::default(),
            follow_up: FollowUp::default(),
            capabilities_off: Vec::new(),
            always_allowed_tools: Vec::new(),
            daily_limit: None,
        }
    }

    pub(crate) fn apply(&mut self, change: PreferencesChange) {
        if let Some(follow_up) = change.follow_up {
            self.follow_up = follow_up;
        }

        if let Some(approvals) = change.approvals {
            self.approvals = approvals;
        }

        if let Some(capabilities_off) = change.capabilities_off {
            self.capabilities_off = capabilities_off;
        }

        if let Some(daily_limit) = change.daily_limit {
            self.daily_limit = Some(daily_limit);
        }
    }

    pub(crate) fn always_allow(&mut self, tool: &str) {
        if !self
            .always_allowed_tools
            .iter()
            .any(|allowed| allowed == tool)
        {
            self.always_allowed_tools.push(tool.to_owned());
        }
    }

    pub(crate) fn ask_again(&mut self, tool: &str) {
        self.always_allowed_tools.retain(|allowed| allowed != tool);
    }

    pub(crate) fn settings(self, default_daily_limit: f64) -> Settings {
        Settings {
            approvals: self.approvals,
            follow_up: self.follow_up,
            capabilities_off: self.capabilities_off,
            always_allowed_tools: self.always_allowed_tools,
            daily_limit: self.daily_limit.unwrap_or(default_daily_limit),
        }
    }
}
