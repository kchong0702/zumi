use std::time::Duration;

use sqlx::PgPool;
use uuid::Uuid;

use super::domain::{RunGrant, SealedToken, Session};

#[derive(Clone)]
pub(crate) struct SessionRepository {
    pool: PgPool,
}

impl SessionRepository {
    pub(crate) fn new(pool: PgPool) -> Self {
        Self { pool }
    }

    pub(crate) async fn find_by_token_hash(
        &self,
        token_hash: &[u8],
    ) -> Result<Option<Session>, sqlx::Error> {
        let row = sqlx::query!(
            r#"
            SELECT sessions.user_id,
                sessions.last_used_at, sessions.expires_at,
                offline_tokens.ciphertext, offline_tokens.nonce
            FROM sessions JOIN offline_tokens USING (user_id)
            WHERE sessions.token_hash = $1 AND sessions.expires_at > now()
        "#,
            token_hash
        )
        .fetch_optional(&self.pool)
        .await?;

        Ok(row.map(|row| Session {
            user_id: row.user_id,
            token_hash: token_hash.to_vec(),
            last_used_at: row.last_used_at,
            expires_at: row.expires_at,
            offline_token: SealedToken {
                ciphertext: row.ciphertext,
                nonce: row.nonce,
            },
        }))
    }

    pub(crate) async fn insert(
        &self,
        session: &Session,
    ) -> Result<Option<SealedToken>, sqlx::Error> {
        let user = session.user_id;
        let offline_token = &session.offline_token;
        let mut transaction = self.pool.begin().await?;

        sqlx::query!(
            "SELECT pg_advisory_xact_lock(hashtextextended($1::uuid::text, 0))",
            user
        )
        .execute(&mut *transaction)
        .await?;

        let replaced = sqlx::query!(
            "SELECT ciphertext, nonce FROM offline_tokens WHERE user_id = $1",
            user
        )
        .fetch_optional(&mut *transaction)
        .await?;

        sqlx::query!(
            "INSERT INTO offline_tokens (user_id, ciphertext, nonce) VALUES ($1, $2, $3) \
             ON CONFLICT (user_id) DO UPDATE SET ciphertext = $2, nonce = $3, updated_at = now()",
            user,
            offline_token.ciphertext,
            offline_token.nonce
        )
        .execute(&mut *transaction)
        .await?;

        sqlx::query!(
            "INSERT INTO sessions (user_id, token_hash, last_used_at, expires_at) \
             VALUES ($1, $2, $3, $4)",
            user,
            session.token_hash,
            session.last_used_at,
            session.expires_at
        )
        .execute(&mut *transaction)
        .await?;

        transaction.commit().await?;

        Ok(replaced.map(|row| SealedToken {
            ciphertext: row.ciphertext,
            nonce: row.nonce,
        }))
    }

    pub(crate) async fn update(&self, session: &Session) -> Result<bool, sqlx::Error> {
        let updated = sqlx::query!(
            "UPDATE sessions SET last_used_at = $2, expires_at = $3 \
             WHERE token_hash = $1 AND expires_at > now()",
            session.token_hash,
            session.last_used_at,
            session.expires_at
        )
        .execute(&self.pool)
        .await?;

        Ok(updated.rows_affected() == 1)
    }

    pub(crate) async fn delete(&self, token_hash: &[u8]) -> Result<(), sqlx::Error> {
        sqlx::query!("DELETE FROM sessions WHERE token_hash = $1", token_hash)
            .execute(&self.pool)
            .await?;

        Ok(())
    }
}

#[derive(Clone)]
pub(crate) struct OfflineTokenRepository {
    pool: PgPool,
}

impl OfflineTokenRepository {
    pub(crate) fn new(pool: PgPool) -> Self {
        Self { pool }
    }

    pub(crate) async fn find_by_user(
        &self,
        user_id: Uuid,
    ) -> Result<Option<SealedToken>, sqlx::Error> {
        let row = sqlx::query!(
            "SELECT ciphertext, nonce FROM offline_tokens WHERE user_id = $1",
            user_id
        )
        .fetch_optional(&self.pool)
        .await?;

        Ok(row.map(|row| SealedToken {
            ciphertext: row.ciphertext,
            nonce: row.nonce,
        }))
    }

    pub(crate) async fn update(
        &self,
        user_id: Uuid,
        offline_token: &SealedToken,
        expected: &[u8],
    ) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "UPDATE offline_tokens SET ciphertext = $3, nonce = $4, updated_at = now() \
             WHERE user_id = $1 AND ciphertext = $2",
            user_id,
            expected,
            offline_token.ciphertext,
            offline_token.nonce
        )
        .execute(&self.pool)
        .await?;

        Ok(())
    }
}

#[derive(Clone)]
pub(crate) struct RunGrantRepository {
    pool: PgPool,
}

impl RunGrantRepository {
    pub(crate) fn new(pool: PgPool) -> Self {
        Self { pool }
    }

    pub(crate) async fn find(
        &self,
        id: Uuid,
        max_age: Duration,
    ) -> Result<Option<RunGrant>, sqlx::Error> {
        let row = sqlx::query!(
            r#"
            SELECT run_grants.user_id, run_grants.scope,
                run_grants.ended_at IS NULL AND run_grants.created_at > now() - $2::interval AS "active!",
                run_grants.ended_at,
                offline_tokens.ciphertext AS "ciphertext?", offline_tokens.nonce AS "nonce?"
            FROM run_grants LEFT JOIN offline_tokens USING (user_id)
            WHERE run_grants.id = $1
        "#,
            id,
            max_age as _
        )
        .fetch_optional(&self.pool)
        .await?;

        Ok(row.map(|row| RunGrant {
            id,
            user_id: row.user_id,
            scope: row.scope,
            active: row.active,
            ended_at: row.ended_at,
            offline_token: row
                .ciphertext
                .zip(row.nonce)
                .map(|(ciphertext, nonce)| SealedToken { ciphertext, nonce }),
        }))
    }

    pub(crate) async fn find_active(
        &self,
        id: Uuid,
        user_id: Uuid,
        max_age: Duration,
    ) -> Result<Option<bool>, sqlx::Error> {
        sqlx::query_scalar!(
            r#"
            SELECT ended_at IS NULL AND created_at > now() - $3::interval AS "active!" FROM run_grants
            WHERE id = $1 AND user_id = $2
        "#,
            id,
            user_id,
            max_age as _
        )
        .fetch_optional(&self.pool)
        .await
    }

    pub(crate) async fn insert(
        &self,
        id: Uuid,
        user_id: Uuid,
        scope: &str,
    ) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "INSERT INTO run_grants (id, user_id, scope) VALUES ($1, $2, $3) \
             ON CONFLICT (id) DO NOTHING",
            id,
            user_id,
            scope
        )
        .execute(&self.pool)
        .await?;

        Ok(())
    }

    pub(crate) async fn update(&self, grant: &RunGrant) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "UPDATE run_grants SET ended_at = $2 WHERE id = $1 AND ended_at IS NULL",
            grant.id,
            grant.ended_at
        )
        .execute(&self.pool)
        .await?;

        Ok(())
    }
}
