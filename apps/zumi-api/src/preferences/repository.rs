use sqlx::PgConnection;
use uuid::Uuid;

use super::domain::UserPreferences;

pub(crate) struct PreferencesRepository<'c> {
    connection: &'c mut PgConnection,
}

impl<'c> PreferencesRepository<'c> {
    pub(crate) fn new(connection: &'c mut PgConnection) -> Self {
        Self { connection }
    }

    pub(crate) async fn lock(&mut self, user_id: Uuid) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "SELECT pg_advisory_xact_lock(hashtextextended('preferences ' || $1::uuid::text, 0))",
            user_id
        )
        .execute(&mut *self.connection)
        .await?;

        Ok(())
    }

    pub(crate) async fn find(
        &mut self,
        user_id: Uuid,
    ) -> Result<Option<UserPreferences>, sqlx::Error> {
        sqlx::query!(
            r#"
                SELECT approvals, follow_up, capabilities_off, always_allowed_tools,
                    daily_limit::float8 AS daily_limit
                FROM preferences WHERE user_id = $1
            "#,
            user_id
        )
        .fetch_optional(&mut *self.connection)
        .await?
        .map(|row| {
            Ok(UserPreferences {
                user_id,
                approvals: row
                    .approvals
                    .parse()
                    .map_err(|error: strum::ParseError| sqlx::Error::Decode(error.into()))?,
                follow_up: row
                    .follow_up
                    .parse()
                    .map_err(|error: strum::ParseError| sqlx::Error::Decode(error.into()))?,
                capabilities_off: row.capabilities_off,
                always_allowed_tools: row.always_allowed_tools,
                daily_limit: row.daily_limit,
            })
        })
        .transpose()
    }

    pub(crate) async fn update(
        &mut self,
        preferences: &UserPreferences,
    ) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "INSERT INTO preferences \
             (user_id, approvals, follow_up, capabilities_off, always_allowed_tools, daily_limit) \
             VALUES ($1, $2, $3, $4, $5, $6::float8) ON CONFLICT (user_id) DO UPDATE \
             SET approvals = $2, follow_up = $3, capabilities_off = $4, \
             always_allowed_tools = $5, daily_limit = $6::float8, updated_at = now()",
            preferences.user_id,
            <&str>::from(preferences.approvals),
            <&str>::from(preferences.follow_up),
            &preferences.capabilities_off,
            &preferences.always_allowed_tools,
            preferences.daily_limit
        )
        .execute(&mut *self.connection)
        .await?;

        Ok(())
    }
}
