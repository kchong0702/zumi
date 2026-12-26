use std::{sync::Arc, time::Duration};

use reqwest::{Response, StatusCode};
use serde_json::{Value, json};
use uuid::Uuid;
use zumi_api::schema::Schema;

use crate::common::{self, FakeGitea, FakeHarness, FakeKeycloak};

const ME: Uuid = Uuid::from_u128(1);
const SOMEONE_ELSE: Uuid = Uuid::from_u128(2);
const PODS: &str = "k8s/pods.md";
const PODS_NOTE: &str = "---\ntags: [k8s]\n---\n\n# How pods work\n\n\
    A pod runs containers. [src_aaaaaaaaaaaa:1-2] They share a network. \
    [src_bbbbbbbbbbbb:3] It runs containers. [src_aaaaaaaaaaaa:1-2]\n\n\
    ![[img_cccccccccccc.png|400]]\n\n![[pod-network.svg]]\n\n![[gone.png]]\n";
const DOCS_SNAPSHOT: &str = "---\nid: src_aaaaaaaaaaaa\nmachine_read:\n- 2\n---\n\n\
    [1] A pod runs one or more containers.\n[2] They start together.\n[3] Unused.\n";
const IDEAS_NOTE: &str = "No heading here

<!-- experiment modulo-hits -->
> [!experiment] Experiment · supported
> My remark
>
> run_12 · Python · sandbox · 1.2 s
<!-- /experiment modulo-hits -->

<!-- experiment without-a-result -->
<!-- /experiment without-a-result -->

<!-- experiment sorted-set -->\r
> run_7 · Python · sandbox · 0.4 s\r
<!-- /experiment sorted-set -->\r
";

const SOURCES: &str = r#"[
    {
        "id": "img_cccccccccccc",
        "kind": "image",
        "title": "A pod",
        "address": "https://images.test/pod",
        "author": "Ada",
        "licence": "CC BY 4.0",
        "foundBy": "agent",
        "fetchedAt": "2026-12-01T00:00:00Z",
        "checkedAt": null,
        "fileId": null
    },
    {
        "id": "src_aaaaaaaaaaaa",
        "kind": "page",
        "title": "Pods",
        "address": "https://k8s.test/pods",
        "author": null,
        "licence": null,
        "foundBy": "user",
        "fetchedAt": "2026-12-01T00:00:00Z",
        "checkedAt": "2026-12-08T00:00:00Z",
        "fileId": "abc"
    }
]"#;

struct Env {
    keycloak: Arc<FakeKeycloak>,
    gitea: Arc<FakeGitea>,
    harness: Arc<FakeHarness>,
    address: String,
}

impl Env {
    async fn start() -> Self {
        let keycloak = FakeKeycloak::start().await;
        let gitea = FakeGitea::start().await;
        let harness = FakeHarness::start(Vec::new(), Vec::new()).await;

        let mut config = common::config(
            &keycloak,
            &harness.url,
            common::search("http://127.0.0.1:9"),
        );

        config.gitea.url = gitea.url.parse().unwrap();

        let unused = Schema::connect(
            "postgresql://localhost/unused".parse().unwrap(),
            "zumi_api",
            Duration::from_secs(1),
        );

        let router = common::router(config, unused.pool()).unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap().to_string();
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        Self {
            keycloak,
            gitea,
            harness,
            address,
        }
    }

    fn write_pods(&self) {
        let commit = |path, content| {
            self.gitea
                .commit(ME, path, content, "2026-12-20T10:00:00+08:00");
        };

        commit(PODS, PODS_NOTE);
        commit("sources/src_aaaaaaaaaaaa.md", DOCS_SNAPSHOT);
        commit("media/img_cccccccccccc.png", "png");
        commit("k8s/pod-network.svg", "<svg/>");
        *self.harness.answer.lock().unwrap() = Some((StatusCode::OK, SOURCES));
    }

    async fn fetch(&self, user: Uuid, path: &str) -> Response {
        reqwest::Client::new()
            .get(format!("http://{}{path}", self.address))
            .bearer_auth(self.keycloak.app_token(user, |_| {}))
            .send()
            .await
            .unwrap()
    }

    async fn get(&self, user: Uuid, path: &str) -> (StatusCode, Value) {
        let response = self.fetch(user, path).await;

        (response.status(), response.json().await.unwrap())
    }
}

#[tokio::test]
async fn lists_the_users_notes_newest_first() {
    let env = Env::start().await;
    env.write_pods();

    for (path, content, committed) in [
        ("ideas.md", IDEAS_NOTE, "2026-12-22T00:00:00Z"),
        (
            "k8s/net/services.md",
            "# Services\n",
            "2026-12-01T00:00:00Z",
        ),
        ("experiments/one.md", "# One\n", "2026-12-22T00:00:00Z"),
        (".obsidian/plugin.md", "# Plugin\n", "2026-12-22T00:00:00Z"),
    ] {
        env.gitea.commit(ME, path, content, committed);
    }

    env.gitea.commit(
        SOMEONE_ELSE,
        "secret.md",
        "# Secret\n",
        "2026-12-22T00:00:00Z",
    );

    let (status, notes) = env.get(ME, "/api/wiki/notes").await;

    assert_eq!(status, StatusCode::OK, "{notes}");
    assert_eq!(
        notes,
        json!([
            {
                "path": "ideas.md",
                "subject": null,
                "title": "ideas",
                "updatedAt": "2026-12-22T00:00:00Z",
                "sourceCount": 0,
                "experiments": [
                    { "name": "modulo-hits", "run": "run_12" },
                    { "name": "sorted-set", "run": "run_7" },
                ],
            },
            {
                "path": PODS,
                "subject": "k8s",
                "title": "How pods work",
                "updatedAt": "2026-12-20T10:00:00+08:00",
                "sourceCount": 2,
                "experiments": [],
            },
            {
                "path": "k8s/net/services.md",
                "subject": "k8s",
                "title": "Services",
                "updatedAt": "2026-12-01T00:00:00Z",
                "sourceCount": 0,
                "experiments": [],
            },
        ])
    );
}

#[tokio::test]
async fn lists_more_notes_than_gitea_reads_at_once() {
    let env = Env::start().await;

    for note in 0..120 {
        env.gitea.commit(
            ME,
            &format!("k8s/{note}.md"),
            "# Note\n",
            "2026-12-01T00:00:00Z",
        );
    }

    let (status, notes) = env.get(ME, "/api/wiki/notes").await;

    assert_eq!(status, StatusCode::OK, "{notes}");

    let mut paths: Vec<&str> = notes
        .as_array()
        .unwrap()
        .iter()
        .map(|note| note["path"].as_str().unwrap())
        .collect();

    paths.sort_unstable();
    paths.dedup();

    assert_eq!(paths.len(), 120);
}

#[tokio::test]
async fn lists_nothing_before_the_first_note() {
    let env = Env::start().await;
    env.gitea.open(SOMEONE_ELSE);

    for (case, user) in [("no wiki", ME), ("an empty wiki", SOMEONE_ELSE)] {
        let answer = env.get(user, "/api/wiki/notes").await;

        assert_eq!(answer, (StatusCode::OK, json!([])), "{case}");
    }
}

#[tokio::test]
async fn opens_a_note_with_what_it_cites_and_shows() {
    let env = Env::start().await;
    env.write_pods();

    let (status, note) = env.get(ME, "/api/wiki/notes/k8s/pods.md").await;

    assert_eq!(status, StatusCode::OK, "{note}");
    assert_eq!(note["title"], "How pods work");
    assert_eq!(note["content"], PODS_NOTE);
    assert_eq!(
        note["citations"],
        json!([
            {
                "marker": "[src_aaaaaaaaaaaa:1-2]",
                "sourceId": "src_aaaaaaaaaaaa",
                "quote": "A pod runs one or more containers.\nThey start together.",
                "machineRead": true,
            },
            {
                "marker": "[src_bbbbbbbbbbbb:3]",
                "sourceId": "src_bbbbbbbbbbbb",
                "quote": null,
                "machineRead": false,
            },
        ])
    );

    let sources: Value = serde_json::from_str(SOURCES).unwrap();

    assert_eq!(note["sources"], json!([sources[1], sources[0]]));
    assert_eq!(
        note["visuals"],
        json!([
            {
                "target": "img_cccccccccccc.png",
                "path": "media/img_cccccccccccc.png",
                "sourceId": "img_cccccccccccc",
            },
            {
                "target": "pod-network.svg",
                "path": "k8s/pod-network.svg",
                "sourceId": null,
            },
        ])
    );

    let requests = env.harness.requests();

    assert_eq!(requests.len(), 1);
    assert_eq!(
        (requests[0].path.as_str(), requests[0].query.as_deref()),
        (
            "/sources",
            Some("id=src_aaaaaaaaaaaa&id=src_bbbbbbbbbbbb&id=img_cccccccccccc")
        )
    );
    assert_eq!(requests[0].claims["sub"], ME.to_string());
}

#[tokio::test]
async fn gives_a_visuals_file() {
    let env = Env::start().await;
    env.write_pods();

    let response = env.fetch(ME, "/api/wiki/files/k8s/pod-network.svg").await;

    assert_eq!(response.status(), StatusCode::OK);
    assert_eq!(response.headers()["content-type"], "image/svg+xml");
    assert_eq!(response.headers()["x-content-type-options"], "nosniff");
    assert_eq!(response.text().await.unwrap(), "<svg/>");
}

#[tokio::test]
async fn never_opens_another_users_wiki_or_a_path_outside_the_repo() {
    let env = Env::start().await;
    env.write_pods();

    env.gitea
        .commit(SOMEONE_ELSE, "mine.md", "# Mine\n", "2026-12-22T00:00:00Z");

    env.gitea
        .commit(ME, ".gitattributes", "*.png", "2026-12-22T00:00:00Z");

    env.gitea.commit_as(
        ME,
        "k8s/link.md",
        "/etc/passwd",
        "2026-12-22T00:00:00Z",
        "120000",
    );

    let outside = format!("..%2F..%2F{SOMEONE_ELSE}%2Fmedia%2Fmine.md");

    for (user, path) in [
        (SOMEONE_ELSE, PODS),
        (ME, "mine.md"),
        (ME, outside.as_str()),
        (ME, "k8s%2F..%2Fk8s%2Fpods.md"),
        (ME, "k8s/link.md"),
        (ME, ".gitattributes"),
        (ME, "%FF"),
    ] {
        for route in ["notes", "files"] {
            let (status, answer) = env.get(user, &format!("/api/wiki/{route}/{path}")).await;

            assert_eq!(status, StatusCode::NOT_FOUND, "{route} {path}");
            assert_eq!(answer["code"], "not_found", "{route} {path}");
        }
    }

    let (status, _) = env
        .get(ME, "/api/wiki/notes/sources/src_aaaaaaaaaaaa.md")
        .await;

    assert_eq!(status, StatusCode::NOT_FOUND);
}

#[tokio::test]
async fn refuses_the_wiki_without_an_app_token() {
    let env = Env::start().await;
    env.write_pods();

    for path in ["notes", "notes/k8s/pods.md", "files/k8s/pod-network.svg"] {
        let response = reqwest::get(format!("http://{}/api/wiki/{path}", env.address))
            .await
            .unwrap();

        assert_eq!(response.status(), StatusCode::UNAUTHORIZED, "{path}");
    }
}

#[tokio::test]
async fn answers_502_when_a_notes_sources_cannot_be_loaded() {
    let env = Env::start().await;
    env.write_pods();
    *env.harness.answer.lock().unwrap() = Some((StatusCode::INTERNAL_SERVER_ERROR, "Traceback"));

    let (status, answer) = env.get(ME, "/api/wiki/notes/k8s/pods.md").await;

    assert_eq!(status, StatusCode::BAD_GATEWAY);
    assert_eq!(answer["code"], "note_sources_not_loaded");
}
