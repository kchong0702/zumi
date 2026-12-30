use sqlx::PgConnection;
use uuid::Uuid;

use super::domain::Account;

pub(crate) struct ConnectedAccountRepository<'c> {
    connection: &'c mut PgConnection,
}

impl<'c> ConnectedAccountRepository<'c> {
    pub(crate) fn new(connection: &'c mut PgConnection) -> Self {
        Self { connection }
    }

    pub(crate) async fn find(
        &mut self,
        user_id: Uuid,
        provider: &str,
    ) -> Result<Option<Account>, sqlx::Error> {
        sqlx::query_as!(
            Account,
            "SELECT user_id, provider, account AS name, scopes, tokens, nonce, expires_at, \
             reconnect_needed FROM connected_accounts WHERE user_id = $1 AND provider = $2 \
             FOR UPDATE",
            user_id,
            provider
        )
        .fetch_optional(&mut *self.connection)
        .await
    }

    pub(crate) async fn find_all_by_user(
        &mut self,
        user_id: Uuid,
    ) -> Result<Vec<Account>, sqlx::Error> {
        sqlx::query_as!(
            Account,
            "SELECT user_id, provider, account AS name, scopes, tokens, nonce, expires_at, \
             reconnect_needed FROM connected_accounts WHERE user_id = $1",
            user_id
        )
        .fetch_all(&mut *self.connection)
        .await
    }

    pub(crate) async fn find_by_account(
        &mut self,
        provider: &str,
        name: &str,
    ) -> Result<Option<Account>, sqlx::Error> {
        sqlx::query_as!(
            Account,
            "SELECT user_id, provider, account AS name, scopes, tokens, nonce, expires_at, \
             reconnect_needed FROM connected_accounts WHERE provider = $1 AND account = $2 \
             LIMIT 1",
            provider,
            name
        )
        .fetch_optional(&mut *self.connection)
        .await
    }

    pub(crate) async fn insert(&mut self, account: &Account) -> Result<(), sqlx::Error> {
        sqlx::query!(
            "INSERT INTO connected_accounts \
             (user_id, provider, account, scopes, tokens, nonce, expires_at, reconnect_needed) \
             VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
            account.user_id,
            account.provider,
            account.name,
            &account.scopes,
            account.tokens,
            account.nonce,
            account.expires_at,
            account.reconnect_needed
        )
        .execute(&mut *self.connection)
        .await?;

        Ok(())
    }

    pub(crate) async fn update(
        &mut self,
        account: &Account,
        expected_nonce: &[u8],
    ) -> Result<bool, sqlx::Error> {
        let updated = sqlx::query!(
            "UPDATE connected_accounts \
             SET tokens = $3, nonce = $4, expires_at = $5, reconnect_needed = $6 \
             WHERE user_id = $1 AND provider = $2 AND nonce = $7",
            account.user_id,
            account.provider,
            account.tokens,
            account.nonce,
            account.expires_at,
            account.reconnect_needed,
            expected_nonce
        )
        .execute(&mut *self.connection)
        .await?;

        Ok(updated.rows_affected() > 0)
    }

    pub(crate) async fn delete(
        &mut self,
        user_id: Uuid,
        provider: &str,
    ) -> Result<Option<Account>, sqlx::Error> {
        sqlx::query_as!(
            Account,
            "DELETE FROM connected_accounts WHERE user_id = $1 AND provider = $2 \
             RETURNING user_id, provider, account AS name, scopes, tokens, nonce, expires_at, \
             reconnect_needed",
            user_id,
            provider
        )
        .fetch_optional(&mut *self.connection)
        .await
    }
}
