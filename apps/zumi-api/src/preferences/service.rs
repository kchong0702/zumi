use sqlx::PgPool;
use uuid::Uuid;

use crate::{config, domain::Settings};

use super::{domain::UserPreferences, repository::PreferencesRepository};

#[derive(Clone)]
pub(crate) struct Preferences {
    pool: PgPool,
    pub(crate) default_daily_limit: f64,
    pub(crate) channel_client_id: String,
}

impl Preferences {
    pub(crate) fn new(pool: PgPool, config: config::Preferences) -> Self {
        Self {
            pool,
            default_daily_limit: config.default_daily_limit,
            channel_client_id: config.channel_client_id,
        }
    }

    pub(crate) fn default_daily_limit(&self) -> f64 {
        self.default_daily_limit
    }

    pub(crate) async fn settings(&self, user_id: Uuid) -> Result<Settings, sqlx::Error> {
        let saved = PreferencesRepository::new(&mut *self.pool.acquire().await?)
            .find(user_id)
            .await?;

        Ok(saved
            .unwrap_or_else(|| UserPreferences::new(user_id))
            .settings(self.default_daily_limit))
    }

    pub(crate) async fn change(
        &self,
        user_id: Uuid,
        change: impl FnOnce(&mut UserPreferences),
    ) -> Result<Settings, sqlx::Error> {
        let mut transaction = self.pool.begin().await?;
        let mut preferences = PreferencesRepository::new(&mut transaction);

        preferences.lock(user_id).await?;

        let mut saved = preferences
            .find(user_id)
            .await?
            .unwrap_or_else(|| UserPreferences::new(user_id));

        change(&mut saved);
        preferences.update(&saved).await?;
        transaction.commit().await?;

        Ok(saved.settings(self.default_daily_limit))
    }
}
