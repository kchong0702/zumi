use reqwest::{RequestBuilder, StatusCode, header::CONTENT_TYPE};
use serde_json::json;
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use uuid::Uuid;

use crate::sources::{Api, ENDED_RUN, ME, MY_RUN, SOMEONE_ELSE, THEIR_RUN, answer};

const NOTES: &str = "Pods run containers.";
const NOTES_HASH: &str = "4a01dd5e11271f5ca375bb09c3d5e30f183eda7d8e1a80119658eca5fb08a345";

impl Api {
    fn upload(&self, declared: &str, content: impl Into<reqwest::Body>) -> RequestBuilder {
        self.client
            .post(format!("http://{}/api/uploads", self.address))
            .bearer_auth(self.keycloak.app_token(ME, |_| {}))
            .header(CONTENT_TYPE, declared)
            .body(content)
    }

    fn read(&self, token: &str, hash: &str, run: Uuid) -> RequestBuilder {
        self.client
            .get(format!("http://{}/api/uploads/{hash}", self.address))
            .bearer_auth(token)
            .header("Run-Id", run.to_string())
    }
}

#[sqlx::test(migrations = false)]
async fn a_run_reads_the_file_its_user_uploaded(_: PgPoolOptions, options: PgConnectOptions) {
    let api = Api::start(options, |_| {}).await;
    let run_token = api.keycloak.run_token(ME, "openid");

    let (status, kept) = answer(api.upload("", NOTES)).await;

    assert_eq!(status, StatusCode::OK, "{kept}");
    assert_eq!(kept, json!({ "sha256": NOTES_HASH }));

    let file = api
        .read(&run_token, NOTES_HASH, MY_RUN)
        .send()
        .await
        .unwrap();

    assert_eq!(file.status(), StatusCode::OK);
    assert_eq!(file.headers()[CONTENT_TYPE], "text/plain; charset=utf-8");
    assert_eq!(file.text().await.unwrap(), NOTES);
}

#[sqlx::test(migrations = false)]
async fn a_files_kind_comes_from_its_bytes(_: PgPoolOptions, options: PgConnectOptions) {
    let api = Api::start(options, |_| {}).await;
    let run_token = api.keycloak.run_token(ME, "openid");

    for (declared, content, expected) in [
        ("image/png", &b"%PDF-1.7 \xff"[..], "application/pdf"),
        ("text/html", b"<p>Pods</p>", "text/html"),
        ("application/pdf", b"{}", "text/plain; charset=utf-8"),
    ] {
        let (_, kept) = answer(api.upload(declared, content)).await;

        let file = api
            .read(&run_token, kept["sha256"].as_str().unwrap(), MY_RUN)
            .send()
            .await
            .unwrap();

        assert_eq!(file.headers()[CONTENT_TYPE], expected);
    }
}

#[sqlx::test(migrations = false)]
async fn refuses_a_file_the_research_agent_cannot_read(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options, |_| {}).await;

    for (case, content, expected, code) in [
        (
            "a picture",
            b"\x89PNG\r\n\x1a\n".to_vec(),
            StatusCode::UNSUPPORTED_MEDIA_TYPE,
            "unsupported_file",
        ),
        (
            "text with a zero byte",
            b"a\0b".to_vec(),
            StatusCode::UNSUPPORTED_MEDIA_TYPE,
            "unsupported_file",
        ),
        (
            "an empty file",
            b" \n".to_vec(),
            StatusCode::UNSUPPORTED_MEDIA_TYPE,
            "unsupported_file",
        ),
        (
            "a file over the limit",
            vec![b'x'; 65],
            StatusCode::PAYLOAD_TOO_LARGE,
            "file_too_large",
        ),
    ] {
        let (status, body) = answer(api.upload("text/plain", content)).await;

        assert_eq!(status, expected, "{case}");
        assert_eq!(body["code"], code, "{case}");
    }

    assert_eq!(api.bucket.objects(), 0);
}

#[sqlx::test(migrations = false)]
async fn hands_a_file_only_to_an_open_run_of_the_user_who_uploaded_it(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options, |_| {}).await;
    let mine = api.keycloak.run_token(ME, "openid");
    let theirs = api.keycloak.run_token(SOMEONE_ELSE, "openid");
    let harness = api.keycloak.client_token("zumi-harness");
    answer(api.upload("", NOTES)).await;

    let (_, source) = answer(api.keep(
        &harness,
        "f51dccf858a36af391a44bbdcc92d16f85a7ba6814c725d3cb484c29ef44890f",
        MY_RUN,
        ME,
    ))
    .await;

    let source_hash = source["url"].as_str().unwrap().rsplit('/').next().unwrap();

    for (case, request, expected) in [
        (
            "another user",
            api.read(&theirs, NOTES_HASH, THEIR_RUN),
            StatusCode::NOT_FOUND,
        ),
        (
            "a source a run kept",
            api.read(&mine, source_hash, MY_RUN),
            StatusCode::NOT_FOUND,
        ),
        (
            "a path outside the user's files",
            api.read(&mine, &format!("..%2F{ME}%2F{NOTES_HASH}"), MY_RUN),
            StatusCode::NOT_FOUND,
        ),
        (
            "another user's run",
            api.read(&mine, NOTES_HASH, THEIR_RUN),
            StatusCode::FORBIDDEN,
        ),
        (
            "an ended run",
            api.read(&mine, NOTES_HASH, ENDED_RUN),
            StatusCode::FORBIDDEN,
        ),
        (
            "the app's token",
            api.read(&api.keycloak.app_token(ME, |_| {}), NOTES_HASH, MY_RUN),
            StatusCode::UNAUTHORIZED,
        ),
    ] {
        assert_eq!(request.send().await.unwrap().status(), expected, "{case}");
    }
}

#[sqlx::test(migrations = false)]
async fn answers_uploads_unavailable_when_the_bucket_is_down(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options, |sources| {
        sources.url = "http://127.0.0.1:9".parse().unwrap();
    })
    .await;

    let run_token = api.keycloak.run_token(ME, "openid");

    for request in [
        api.upload("", NOTES),
        api.read(&run_token, NOTES_HASH, MY_RUN),
    ] {
        let (status, body) = answer(request).await;

        assert_eq!(status, StatusCode::BAD_GATEWAY);
        assert_eq!(body["code"], "uploads_unavailable");
    }
}
