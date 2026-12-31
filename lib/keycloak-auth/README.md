# keycloak-auth

A Rust crate that checks a Zumi user's Keycloak token and exchanges it for a token aimed at the next service, so the channel service and the Zumi API never write their own auth. It builds on [`axum-keycloak-auth`](https://crates.io/crates/axum-keycloak-auth) for key discovery, caching and validation, and adds the RFC 8693 token exchange.

## What it checks

`Keycloak::verify` accepts a token only when all of these hold:

- The signature is RS256, from a key in the realm's JWKS. Keys are discovered at `url`, cached, and fetched again for an unknown key ID.
- The issuer is `<public_url>/realms/<realm>`. Keycloak names its public URL as issuer, even when a service reaches it by another name inside the Docker network.
- The audience is the service's own `client_id`, and `typ` is `Bearer`.
- `exp`, `nbf` and `iat` pass, with the library's 60 seconds of clock skew.
- `sub` is a UUID, the user's Keycloak id, and the token has no `client_id` claim. Keycloak's `service_account` client scope puts that claim in service-account tokens, so every client with a service account must keep that scope.

## Using it

```toml
keycloak-auth = { path = "../../lib/keycloak-auth" }
```

Build one `Keycloak` inside the Tokio runtime and keep it in the router state as `Arc<Keycloak>`.

```rust
let http = reqwest::Client::builder()
    .connect_timeout(Duration::from_secs(10))
    .timeout(Duration::from_secs(30))
    .build()?;
let keycloak = Arc::new(Keycloak::new(config, http)?);
let app = Router::new().route("/me", get(me)).with_state(keycloak);
```

- **Handlers.** Take `user: User` as an argument. The extractor reads `Authorization: Bearer <token>`, verifies it and rejects with `401` when it fails: `WWW-Authenticate: Bearer` and no body when there is no bearer token or the token isn't a user's, and `Bearer error="invalid_token"` with `{"error":"invalid_token"}` when the token fails the check. `User` holds the user's `id`, the `token` that proved it, its `expires_at` and the `scopes` in its `scope` claim.
- **Another audience.** `keycloak.with_audience("zumi-mcp")` returns a `Keycloak` that accepts tokens for that audience instead of `client_id`, and shares the realm's cached keys.
- **Service accounts.** `keycloak.verify_client(token).await` checks a token the same way but accepts only a service account's, and returns its `client_id` claim. A user's token fails with `VerifyError::NotAClient`.
- **Socket messages.** Call `keycloak.verify(token).await` on a token that arrived in a message instead of a header.
- **Exchange.** `keycloak.exchange(&user, "zumi-harness").await` posts a token-exchange request as the service's client, with its credentials in the form body, and returns an `AccessToken` for that audience. Send it with `as_str()`. `AccessToken` holds the token as a `secrecy::SecretString`, so it prints as `[REDACTED]` and logs never hold a token. When Keycloak no longer accepts the user's token, for example after they signed out, it answers `Invalid token` and `exchange` returns `ExchangeError::InvalidToken`. Any other refusal is `ExchangeError::Refused` with Keycloak's status and body.
- **Client token.** `keycloak.client_token().await` returns the service's own `AccessToken` from a client-credentials grant, for calls to other services as itself. It keeps the token, shared by every clone and `with_audience` copy, and fetches a new one 30 seconds before Keycloak's `expires_in` runs out. A refusal is `ClientTokenError::Refused` with Keycloak's status and body, and nothing is kept.

`Config` deserializes from the service's settings: `url` (Keycloak as the service reaches it), `public_url`, `realm`, `client_id` and `client_secret`. Realm, clients and audiences are in [The realm](../../README.md#the-realm).

## Checks

```bash
pnpm exec nx run keycloak-auth:test
```

```bash
pnpm exec nx run keycloak-auth:lint
```

## Layout

The code follows [the Rust coding guidelines](../../apps/channel-service/docs/development/coding-guidelines.md).

| Path                               | What it holds                                                                                                                                                              |
| ---------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `src/config.rs`                    | `Config`, the crate's settings                                                                                                                                             |
| `src/user.rs`                      | `User`, the verified user both `verify` and the exchange use                                                                                                               |
| `src/keycloak.rs`, `src/keycloak/` | Talking to Keycloak: the `Keycloak` client, the token exchange, the client token, `AccessToken` and the errors                                                             |
| `src/verify.rs`, `src/verify/`     | Checking incoming tokens: `verify`, `verify_client`, the `User` extractor and `VerifyError`                                                                                |
| `tests/integration/`               | One test program, one file per feature (`verify.rs`, `extractor.rs`, `audience.rs`, `exchange.rs`, `client_token.rs`); `common.rs` starts a fake Keycloak and signs tokens |
| `tests/fixtures/keys/`             | The signing key the tests use, as a PEM private key and its public JWK; the apps' tests share it                                                                           |

Modules are files named after the module, never `mod.rs`; the workspace lints enforce it.
