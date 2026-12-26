use std::{sync::Arc, time::Duration};

use reqwest::StatusCode;
use serde_json::{Value, json};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use uuid::Uuid;
use zumi_api::{config::GiteaServer, delete_old_wiki_tokens, schema::Schema};

use crate::common::{self, FakeGitea, FakeKeycloak, GITEA_ADMIN};

const ME: Uuid = Uuid::from_u128(1);
const SOMEONE_ELSE: Uuid = Uuid::from_u128(2);
const MY_RUN: Uuid = Uuid::from_u128(21);
const THEIR_RUN: Uuid = Uuid::from_u128(22);
const ENDED_RUN: Uuid = Uuid::from_u128(23);

struct Api {
    keycloak: Arc<FakeKeycloak>,
    gitea: Arc<FakeGitea>,
    address: String,
}

impl Api {
    async fn start(options: PgConnectOptions, edit: impl FnOnce(&mut GiteaServer)) -> Self {
        let keycloak = FakeKeycloak::start().await;
        let gitea = FakeGitea::start().await;
        let schema = Schema::connect(options.clone(), "zumi_api", Duration::from_secs(5));
        schema.migrate().await.unwrap();

        let mut config = common::config(
            &keycloak,
            "http://127.0.0.1:9",
            common::search("http://127.0.0.1:9"),
        );

        config.gitea.url = gitea.url.parse().unwrap();
        edit(&mut config.gitea);
        let router = common::router(config, schema.pool()).unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap().to_string();
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
        let db = PgPoolOptions::new().connect_with(options).await.unwrap();

        sqlx::query(
            "INSERT INTO zumi_api.runs (id, user_id, scope, ended_at) VALUES \
             ($1, $4, '', NULL), \
             ($2, $5, '', NULL), \
             ($3, $4, '', now())",
        )
        .bind(MY_RUN)
        .bind(THEIR_RUN)
        .bind(ENDED_RUN)
        .bind(ME)
        .bind(SOMEONE_ELSE)
        .execute(&db)
        .await
        .unwrap();

        Self {
            keycloak,
            gitea,
            address,
        }
    }

    async fn wiki_token(&self, caller: &str, body: Value) -> (StatusCode, Value) {
        let response = reqwest::Client::new()
            .post(format!("http://{}/api/wiki-tokens", self.address))
            .bearer_auth(caller)
            .json(&body)
            .send()
            .await
            .unwrap();

        (response.status(), response.json().await.unwrap())
    }

    fn harness(&self) -> String {
        self.keycloak.client_token("zumi-harness")
    }
}

#[sqlx::test(migrations = false)]
async fn hands_each_run_a_token_for_its_users_private_wiki_only(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options, |_| {}).await;

    for (user, run) in [(ME, MY_RUN), (SOMEONE_ELSE, THEIR_RUN), (ME, MY_RUN)] {
        let (status, answer) = api
            .wiki_token(&api.harness(), json!({ "runId": run, "userId": user }))
            .await;

        assert_eq!(status, StatusCode::OK, "{answer}");
        assert_eq!(
            answer["repoUrl"],
            format!("{}/zumi-admin/{user}.git", api.gitea.url)
        );
        assert_eq!(answer["expiresIn"], 86_400);

        let token = answer["accessToken"].as_str().unwrap();

        assert_eq!(api.gitea.repos_open_to(token), [user.to_string()]);
        assert_eq!(api.gitea.scopes(token), json!(["write:repository"]));
        assert_eq!(api.gitea.user(user)["restricted"], true);
    }

    let repos = api.gitea.repos();

    assert_eq!(repos.len(), 2);
    assert!(
        repos.iter().all(|repo| repo["private"] == true),
        "{repos:?}"
    );
    assert_eq!(api.gitea.tokens(), 3);
}

#[sqlx::test(migrations = false)]
async fn finishes_a_wiki_that_was_left_half_made(_: PgPoolOptions, options: PgConnectOptions) {
    let api = Api::start(options, |_| {}).await;

    for (creations, user, run) in [(0, ME, MY_RUN), (1, SOMEONE_ELSE, THEIR_RUN)] {
        *api.gitea.creations_until_outage.lock().unwrap() = Some(creations);
        let body = json!({ "runId": run, "userId": user });
        let (interrupted, _) = api.wiki_token(&api.harness(), body.clone()).await;
        let (finished, answer) = api.wiki_token(&api.harness(), body).await;

        assert_eq!(interrupted, StatusCode::BAD_GATEWAY, "{creations}");
        assert_eq!(finished, StatusCode::OK, "{creations}: {answer}");

        let token = answer["accessToken"].as_str().unwrap();

        assert_eq!(api.gitea.repos_open_to(token), [user.to_string()]);
    }
}

#[sqlx::test(migrations = false)]
async fn gives_no_token_to_other_callers_or_for_a_run_that_is_not_the_users_or_has_ended(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options, |_| {}).await;
    let harness = api.harness();
    let my_run = json!({ "runId": MY_RUN, "userId": ME });

    for (case, caller, body, expected, code) in [
        (
            "the user's own app",
            api.keycloak.app_token(ME, |_| {}),
            my_run.clone(),
            StatusCode::FORBIDDEN,
            "forbidden",
        ),
        (
            "another service",
            api.keycloak.client_token("zumi-channel"),
            my_run,
            StatusCode::FORBIDDEN,
            "forbidden",
        ),
        (
            "another user's run",
            harness.clone(),
            json!({ "runId": THEIR_RUN, "userId": ME }),
            StatusCode::NOT_FOUND,
            "not_found",
        ),
        (
            "an unknown run",
            harness.clone(),
            json!({ "runId": Uuid::from_u128(99), "userId": ME }),
            StatusCode::NOT_FOUND,
            "not_found",
        ),
        (
            "an ended run",
            harness.clone(),
            json!({ "runId": ENDED_RUN, "userId": ME }),
            StatusCode::CONFLICT,
            "run_ended",
        ),
        (
            "no user",
            harness,
            json!({ "runId": MY_RUN }),
            StatusCode::UNPROCESSABLE_ENTITY,
            "invalid_request",
        ),
    ] {
        let (status, answer) = api.wiki_token(&caller, body).await;

        assert_eq!(status, expected, "{case}");
        assert_eq!(answer["code"], code, "{case}");
    }

    assert_eq!(api.gitea.tokens(), 0);
}

#[tokio::test]
async fn deletes_only_the_old_tokens_it_made_and_goes_on_after_a_failure() {
    let gitea = FakeGitea::start().await;
    let old = Duration::from_hours(25);
    let new = Duration::from_hours(23);
    let name = |number| Uuid::from_u128(number).to_string();
    let users: Vec<String> = (1..=4).map(name).collect();

    for user in &users {
        gitea.add_user(user);
        gitea.add_token(user, &name(10), old);
        gitea.add_token(user, &name(11), old);
        gitea.add_token(user, &name(12), old);
        gitea.add_token(user, &name(13), new);
        gitea.add_token(user, "their own", old);
    }

    gitea.add_token(GITEA_ADMIN, &name(10), old);
    *gitea.undeletable.lock().unwrap() = Some(users[0].clone());

    let keycloak = FakeKeycloak::start().await;

    let mut config = common::config(
        &keycloak,
        "http://127.0.0.1:9",
        common::search("http://127.0.0.1:9"),
    );

    config.gitea.url = gitea.url.parse().unwrap();
    let outcome = delete_old_wiki_tokens(config).await;

    assert_eq!(
        outcome.unwrap_err().to_string(),
        "3 wiki token calls to Gitea failed"
    );
    assert_eq!(gitea.token_names(&users[0]).len(), 5);

    for user in &users[1..] {
        assert_eq!(gitea.token_names(user), [&name(13), "their own"]);
    }

    assert_eq!(gitea.token_names(GITEA_ADMIN), [name(10)]);
}

#[sqlx::test(migrations = false)]
async fn answers_wiki_unavailable_when_gitea_refuses_the_service(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options, |gitea| gitea.password = "wrong".into()).await;

    let (status, answer) = api
        .wiki_token(&api.harness(), json!({ "runId": MY_RUN, "userId": ME }))
        .await;

    assert_eq!(status, StatusCode::BAD_GATEWAY);
    assert_eq!(answer["code"], "wiki_unavailable");
}
