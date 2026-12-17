use std::{
    sync::Arc,
    time::{Duration, Instant},
};

use reqwest::{StatusCode, header::HeaderMap};
use serde_json::{Value, json};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use uuid::Uuid;
use zumi_api::{
    RUN_ID, TOOL_CALL_ID,
    config::{Provider, RerankApi, Search},
    schema::Schema,
};

use crate::fakes::{self, FakeKeycloak, FakeProviders};

const ME: Uuid = Uuid::from_u128(1);
const SOMEONE_ELSE: Uuid = Uuid::from_u128(2);
const MY_RUN: Uuid = Uuid::from_u128(11);
const THEIR_RUN: Uuid = Uuid::from_u128(12);
const MY_ENDED_RUN: Uuid = Uuid::from_u128(13);
const MY_OLD_RUN: Uuid = Uuid::from_u128(14);

struct Hub {
    keycloak: Arc<FakeKeycloak>,
    providers: Arc<FakeProviders>,
    address: String,
    options: PgConnectOptions,
}

impl Hub {
    async fn start(options: PgConnectOptions, edit: impl FnOnce(&mut Search)) -> Self {
        Self::start_on(options.clone(), options, edit).await
    }

    async fn start_on(
        options: PgConnectOptions,
        app_options: PgConnectOptions,
        edit: impl FnOnce(&mut Search),
    ) -> Self {
        let keycloak = FakeKeycloak::start().await;
        let providers = FakeProviders::start().await;
        let mut search = fakes::search(&providers.url);
        edit(&mut search);
        Schema::connect(options.clone(), "zumi_api", Duration::from_secs(5))
            .migrate()
            .await
            .unwrap();
        sqlx::query(
            "INSERT INTO zumi_api.runs (id, user_id, agent, scope, created_at, ended_at) VALUES \
             ($1, $2, 'zumi', 'search', now(), NULL), ($3, $4, 'zumi', 'search', now(), NULL), \
             ($5, $2, 'zumi', 'search', now(), now()), \
             ($6, $2, 'zumi', 'search', now() - interval '2 hours', NULL) \
             ON CONFLICT DO NOTHING",
        )
        .bind(MY_RUN)
        .bind(ME)
        .bind(THEIR_RUN)
        .bind(SOMEONE_ELSE)
        .bind(MY_ENDED_RUN)
        .bind(MY_OLD_RUN)
        .execute(
            &PgPoolOptions::new()
                .connect_with(options.clone())
                .await
                .unwrap(),
        )
        .await
        .unwrap();
        let router = zumi_api::app(
            fakes::config(&keycloak, "http://127.0.0.1:9", search),
            Schema::connect(app_options, "zumi_api", Duration::from_secs(5)).pool(),
        )
        .unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap().to_string();
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
        Self {
            keycloak,
            providers,
            address,
            options,
        }
    }

    fn token(&self, user: Uuid) -> String {
        self.keycloak.run_token(user, "openid search")
    }

    async fn post(
        &self,
        token: Option<&str>,
        run: Option<&str>,
        call_id: Option<&str>,
        body: &Value,
    ) -> (StatusCode, HeaderMap, Value) {
        let mut request = reqwest::Client::new()
            .post(format!("http://{}/api/mcp", self.address))
            .header("accept", "application/json, text/event-stream")
            .json(body);
        if let Some(token) = token {
            request = request.bearer_auth(token);
        }
        if let Some(run) = run {
            request = request.header(RUN_ID, run);
        }
        if let Some(call_id) = call_id {
            request = request.header(TOOL_CALL_ID, call_id);
        }
        let response = request.send().await.unwrap();
        let status = response.status();
        let headers = response.headers().clone();
        let text = response.text().await.unwrap();
        (
            status,
            headers,
            serde_json::from_str(&text).unwrap_or(Value::Null),
        )
    }

    async fn call_as(&self, user: Uuid, call_id: Option<&str>, arguments: Value) -> Value {
        let (status, _, body) = self
            .post(
                Some(&self.token(user)),
                Some(&if user == ME { MY_RUN } else { THEIR_RUN }.to_string()),
                call_id,
                &json!({
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": { "name": "web_search", "arguments": arguments },
                }),
            )
            .await;
        assert_eq!(status, StatusCode::OK, "{body}");
        body
    }

    async fn search(&self, query: &str) -> Value {
        self.call_as(ME, None, json!({ "query": query })).await["result"].clone()
    }

    async fn db(&self) -> sqlx::PgPool {
        PgPoolOptions::new()
            .connect_with(self.options.clone())
            .await
            .unwrap()
    }

    async fn stored(&self) -> Vec<(Uuid, String, String)> {
        let db = self.db().await;
        sqlx::query_as(
            "SELECT user_id, tool_call_id, tool FROM zumi_api.tool_results ORDER BY created_at",
        )
        .fetch_all(&db)
        .await
        .unwrap()
    }
}

fn text(result: &Value) -> &str {
    result["content"][0]["text"].as_str().unwrap()
}

fn keyed(search: &mut Search) {
    search.exa.api_key = "exa-key".into();
    search.brave.api_key = "brave-key".into();
}

fn reranked(search: &mut Search) {
    keyed(search);
    search.rerank.url = search.exa.url.replace("/exa", "/tei");
}

fn results(result: &Value) -> Vec<(&str, &str)> {
    result["structuredContent"]["results"]
        .as_array()
        .unwrap()
        .iter()
        .map(|hit| (hit["title"].as_str().unwrap(), hit["url"].as_str().unwrap()))
        .collect()
}

fn exa_pages(pages: &[(&str, &str)]) -> Value {
    json!({
        "results": pages
            .iter()
            .map(|(title, url)| json!({ "title": title, "url": url, "highlights": [format!("About {title}")] }))
            .collect::<Vec<_>>(),
    })
}

#[sqlx::test(migrations = false)]
async fn lists_web_search_as_a_read_only_tool(_: PgPoolOptions, options: PgConnectOptions) {
    let hub = Hub::start(options, |search| search.max_results = 7).await;

    let (status, _, body) = hub
        .post(
            Some(&hub.token(ME)),
            Some(&MY_RUN.to_string()),
            None,
            &json!({ "jsonrpc": "2.0", "id": 1, "method": "tools/list" }),
        )
        .await;

    assert_eq!(status, StatusCode::OK);
    let tools = body["result"]["tools"].as_array().unwrap();
    assert_eq!(tools.len(), 1);
    assert_eq!(tools[0]["name"], "web_search");
    assert_eq!(tools[0]["annotations"]["readOnlyHint"], true);
    assert_eq!(
        tools[0]["inputSchema"]["required"],
        json!(["query"]),
        "{}",
        tools[0]["inputSchema"]
    );
    let count = &tools[0]["inputSchema"]["properties"]["count"];
    assert_eq!(count["minimum"], 1, "{count}");
    assert_eq!(count["maximum"], 7, "{count}");
}

#[sqlx::test(migrations = false)]
async fn asks_exa_first_with_its_key_and_the_count_for_highlights(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let hub = Hub::start(options, keyed).await;

    let result = hub
        .call_as(
            ME,
            None,
            json!({ "query": "analytical engine", "count": 3 }),
        )
        .await["result"]
        .clone();

    assert_eq!(hub.providers.asked_providers(), ["exa"]);
    let asked = &hub.providers.asked()[0];
    assert_eq!(asked.headers["x-api-key"], "exa-key");
    assert_eq!(
        asked.body,
        Some(json!({
            "query": "analytical engine",
            "type": "auto",
            "numResults": 3,
            "contents": { "highlights": { "maxCharacters": 30 } },
        }))
    );
    assert_eq!(result["isError"], false);
    assert_eq!(result["structuredContent"]["provider"], "exa");
    assert_eq!(result["structuredContent"]["fallbackQuality"], false);
    assert_eq!(
        result["structuredContent"]["results"],
        json!([
            {
                "title": "The Analytical Engine",
                "url": "https://exa.example/engine",
                "text": "The Analytical Engine was a proposed mechanical computer. [...] Babbage designed it.",
            },
            {
                "title": "https://exa.example/untitled",
                "url": "https://exa.example/untitled",
                "text": "",
            },
        ])
    );
    assert_eq!(
        text(&result),
        "Results for: analytical engine\nProvider: Exa\n\n\
         1. The Analytical Engine\nURL: https://exa.example/engine\nSnippet:\n\
         The Analytical Engine was a proposed mec\n[cut: 44 more characters]\n\n\
         2. https://exa.example/untitled\nURL: https://exa.example/untitled\nSnippet:\n\n"
    );
}

#[sqlx::test(migrations = false)]
async fn asks_tavily_with_its_key_and_the_count_for_basic_passages(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let hub = Hub::start(options, |search| {
        search.tavily.api_key = "tavily-key".into();
    })
    .await;

    let result = hub
        .call_as(
            ME,
            None,
            json!({ "query": "analytical engine", "count": 4 }),
        )
        .await["result"]
        .clone();

    assert_eq!(hub.providers.asked_providers(), ["tavily"]);
    let asked = &hub.providers.asked()[0];
    assert_eq!(asked.headers["authorization"], "Bearer tavily-key");
    assert_eq!(
        asked.body,
        Some(json!({
            "query": "analytical engine",
            "max_results": 4,
            "search_depth": "basic",
            "include_answer": false,
            "include_raw_content": false,
        }))
    );
    assert_eq!(result["structuredContent"]["provider"], "tavily");
    assert_eq!(
        result["structuredContent"]["results"],
        json!([{
            "title": "Tavily result",
            "url": "https://tavily.example/a",
            "text": "A passage about the engine [...] Another passage",
        }])
    );
    assert!(
        text(&result)
            .starts_with("Results for: analytical engine\nProvider: Tavily\n\n1. Tavily result\n"),
        "{}",
        text(&result)
    );
}

#[sqlx::test(migrations = false)]
async fn asks_the_providers_in_the_configured_order(_: PgPoolOptions, options: PgConnectOptions) {
    for (case, failing, asked, provider) in [
        ("Brave answers", None, &["brave"][..], "brave"),
        (
            "Brave's quota is used up",
            Some("brave"),
            &["brave", "tavily"][..],
            "tavily",
        ),
    ] {
        let hub = Hub::start(options.clone(), |search| {
            keyed(search);
            search.tavily.api_key = "tavily-key".into();
            search.order = vec![Provider::Brave, Provider::Tavily, Provider::Exa];
        })
        .await;
        if let Some(failing) = failing {
            hub.providers.fail(failing, StatusCode::TOO_MANY_REQUESTS);
        }

        let result = hub.search("engine").await;

        assert_eq!(hub.providers.asked_providers(), asked, "{case}");
        assert_eq!(result["structuredContent"]["provider"], provider, "{case}");
    }
}

#[sqlx::test(migrations = false)]
async fn falls_back_past_tavily_on_a_plan_limit(_: PgPoolOptions, options: PgConnectOptions) {
    let hub = Hub::start(options, |search| {
        keyed(search);
        search.tavily.api_key = "tavily-key".into();
    })
    .await;
    hub.providers.fail("exa", StatusCode::PAYMENT_REQUIRED);
    hub.providers
        .fail("tavily", StatusCode::from_u16(432).unwrap());

    let result = hub.search("engine").await;

    assert_eq!(hub.providers.asked_providers(), ["exa", "tavily", "brave"]);
    assert_eq!(result["structuredContent"]["provider"], "brave");
}

#[sqlx::test(migrations = false)]
async fn reranks_the_deeper_results_and_returns_the_best_count(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let hub = Hub::start(options, reranked).await;
    hub.providers.answer_with(
        "exa",
        exa_pages(&[
            ("First", "https://a.example/1"),
            ("Second", "https://a.example/2"),
            ("First again", "https://a.example/1"),
            ("Third", "https://a.example/3"),
        ]),
    );

    let result = hub
        .call_as(ME, None, json!({ "query": "engine", "count": 2 }))
        .await["result"]
        .clone();

    assert_eq!(hub.providers.asked_providers(), ["exa", "rerank"]);
    let asked = hub.providers.asked();
    assert_eq!(asked[0].body.as_ref().unwrap()["numResults"], 20);
    assert_eq!(
        asked[1].body,
        Some(json!({
            "query": "engine",
            "texts": ["First\nAbout First", "Second\nAbout Second", "Third\nAbout Third"],
            "truncate": true,
        }))
    );
    assert_eq!(
        results(&result),
        [
            ("Third", "https://a.example/3"),
            ("Second", "https://a.example/2")
        ]
    );
}

#[sqlx::test(migrations = false)]
async fn cuts_each_preview_the_reranker_reads(_: PgPoolOptions, options: PgConnectOptions) {
    let hub = Hub::start(options, reranked).await;
    hub.providers.answer_with(
        "exa",
        json!({ "results": [{ "title": "Long", "url": "https://a.example/long", "highlights": ["abcdefghijklmnopqrstuvwxyz"] }] }),
    );

    hub.search("engine").await;

    assert_eq!(
        hub.providers.asked()[1].body.as_ref().unwrap()["texts"],
        json!(["Long\nabcdefghijkl"])
    );
}

#[sqlx::test(migrations = false)]
async fn reranks_with_a_cohere_api(_: PgPoolOptions, options: PgConnectOptions) {
    let hub = Hub::start(options, |search| {
        keyed(search);
        search.rerank.url = search.exa.url.replace("/exa", "/cohere");
        search.rerank.api = RerankApi::Cohere;
        search.rerank.model = "baai/bge-reranker-v2-m3".into();
        search.rerank.api_key = "rerank-key".into();
    })
    .await;
    hub.providers.answer_with(
        "exa",
        exa_pages(&[
            ("First", "https://a.example/1"),
            ("Second", "https://a.example/2"),
            ("Third", "https://a.example/3"),
        ]),
    );

    let result = hub
        .call_as(ME, None, json!({ "query": "engine", "count": 2 }))
        .await["result"]
        .clone();

    let asked = &hub.providers.asked()[1];
    assert_eq!(asked.provider, "cohere_rerank");
    assert_eq!(asked.headers["authorization"], "Bearer rerank-key");
    assert_eq!(
        asked.body,
        Some(json!({
            "model": "baai/bge-reranker-v2-m3",
            "query": "engine",
            "documents": ["First\nAbout First", "Second\nAbout Second", "Third\nAbout Third"],
        }))
    );
    assert_eq!(
        results(&result),
        [
            ("Third", "https://a.example/3"),
            ("Second", "https://a.example/2")
        ]
    );
}

#[sqlx::test(migrations = false)]
async fn keeps_the_providers_order_when_the_reranker_fails_or_hangs(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    for case in ["fails", "hangs"] {
        let hub = Hub::start(options.clone(), |search| {
            reranked(search);
            search.rerank.timeout = Duration::from_millis(200);
        })
        .await;
        hub.providers.answer_with(
            "exa",
            exa_pages(&[
                ("First", "https://a.example/1"),
                ("Second", "https://a.example/2"),
                ("Third", "https://a.example/3"),
            ]),
        );
        if case == "fails" {
            hub.providers
                .fail("rerank", StatusCode::INTERNAL_SERVER_ERROR);
        } else {
            hub.providers.hang("rerank");
        }

        let started = Instant::now();
        let result = hub
            .call_as(ME, None, json!({ "query": "engine", "count": 2 }))
            .await["result"]
            .clone();

        assert!(
            started.elapsed() < Duration::from_secs(3),
            "{case}: took {:?}",
            started.elapsed()
        );
        assert_eq!(hub.providers.asked_providers(), ["exa", "rerank"], "{case}");
        assert_eq!(result["isError"], false, "{case}");
        assert_eq!(
            results(&result),
            [
                ("First", "https://a.example/1"),
                ("Second", "https://a.example/2")
            ],
            "{case}"
        );
    }
}

#[sqlx::test(migrations = false)]
async fn drops_repeated_urls_without_a_reranker(_: PgPoolOptions, options: PgConnectOptions) {
    let hub = Hub::start(options, keyed).await;
    hub.providers.answer_with(
        "exa",
        exa_pages(&[
            ("First", "https://a.example/1"),
            ("First again", "https://a.example/1"),
            ("Second", "https://a.example/2"),
        ]),
    );

    let result = hub
        .call_as(ME, None, json!({ "query": "engine", "count": 3 }))
        .await["result"]
        .clone();

    assert_eq!(hub.providers.asked_providers(), ["exa"]);
    assert_eq!(
        results(&result),
        [
            ("First", "https://a.example/1"),
            ("Second", "https://a.example/2")
        ]
    );
}

type Fallback = (
    &'static str,
    fn(&mut Search),
    &'static [(&'static str, StatusCode)],
    &'static [&'static str],
    &'static str,
);

#[sqlx::test(migrations = false)]
async fn falls_back_in_order_when_a_provider_has_no_key_or_fails(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let cases: [Fallback; 6] = [
        (
            "no Exa key",
            |search| search.brave.api_key = "brave-key".into(),
            &[],
            &["brave"],
            "brave",
        ),
        (
            "Exa out of credits",
            keyed,
            &[("exa", StatusCode::PAYMENT_REQUIRED)],
            &["exa", "brave"],
            "brave",
        ),
        (
            "Exa key refused",
            keyed,
            &[("exa", StatusCode::UNAUTHORIZED)],
            &["exa", "brave"],
            "brave",
        ),
        (
            "Brave out of quota",
            |search| {
                keyed(search);
                search.searxng.url = search.exa.url.replace("/exa", "/searxng");
            },
            &[
                ("exa", StatusCode::TOO_MANY_REQUESTS),
                ("brave", StatusCode::TOO_MANY_REQUESTS),
            ],
            &["exa", "brave", "searxng"],
            "searxng",
        ),
        (
            "SearXNG down",
            |search| search.searxng.url = search.exa.url.replace("/exa", "/searxng"),
            &[("searxng", StatusCode::BAD_GATEWAY)],
            &["searxng"],
            "site_apis",
        ),
        ("no keys and no SearXNG", |_| {}, &[], &[], "site_apis"),
    ];
    for (case, edit, failing, asked, provider) in cases {
        let hub = Hub::start(options.clone(), edit).await;
        for (failing, status) in failing {
            hub.providers.fail(failing, *status);
        }

        let result = hub.search("engine").await;

        let mut asked_providers = hub.providers.asked_providers();
        let mut sites = asked_providers.split_off(asked.len());
        sites.sort_unstable();
        assert_eq!(asked_providers, asked, "{case}");
        let expected_sites: &[&str] = if provider == "site_apis" {
            &["arxiv", "github", "openalex", "stackexchange", "wikipedia"]
        } else {
            &[]
        };
        assert_eq!(sites, expected_sites, "{case}");
        assert_eq!(result["structuredContent"]["provider"], provider, "{case}");
        assert_eq!(
            result["structuredContent"]["fallbackQuality"],
            provider == "searxng",
            "{case}"
        );
    }
}

#[sqlx::test(migrations = false)]
async fn gives_each_provider_that_never_answers_only_the_search_timeout(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let hub = Hub::start(options, |search| {
        keyed(search);
        search.searxng.url = search.exa.url.replace("/exa", "/searxng");
        search.timeout = Duration::from_millis(200);
    })
    .await;
    for provider in ["exa", "brave", "searxng", "github"] {
        hub.providers.hang(provider);
    }

    let started = Instant::now();
    let result = hub
        .call_as(ME, None, json!({ "query": "engine", "count": 10 }))
        .await["result"]
        .clone();

    assert!(
        started.elapsed() < Duration::from_secs(3),
        "took {:?}",
        started.elapsed()
    );
    assert_eq!(result["structuredContent"]["provider"], "site_apis");
    let sites: Vec<&str> = result["structuredContent"]["results"]
        .as_array()
        .unwrap()
        .iter()
        .map(|hit| hit["site"].as_str().unwrap())
        .collect();
    assert_eq!(
        sites,
        [
            "openalex",
            "arxiv",
            "wikipedia",
            "stack_overflow",
            "openalex",
            "arxiv"
        ]
    );
}

#[sqlx::test(migrations = false)]
async fn marks_searxng_results_as_fallback_quality(_: PgPoolOptions, options: PgConnectOptions) {
    let hub = Hub::start(options, |search| {
        search.searxng.url = search.exa.url.replace("/exa", "/searxng");
    })
    .await;

    let result = hub.search("engine").await;

    assert_eq!(
        hub.providers.asked()[0].query.as_deref(),
        Some("q=engine&format=json")
    );
    assert_eq!(result["structuredContent"]["fallbackQuality"], true);
    assert!(
        text(&result).starts_with("Results for: engine\nProvider: SearXNG, fallback quality: "),
        "{}",
        text(&result)
    );
}

#[sqlx::test(migrations = false)]
async fn asks_the_site_apis_when_searxng_finds_nothing(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let hub = Hub::start(options, |search| {
        search.searxng.url = search.exa.url.replace("/exa", "/searxng");
    })
    .await;
    hub.providers.answer_with(
        "searxng",
        json!({
            "query": "engine",
            "number_of_results": 0,
            "results": [],
            "answers": [],
            "corrections": [],
            "infoboxes": [],
            "suggestions": [],
            "unresponsive_engines": [["duckduckgo", "CAPTCHA"], ["brave", "too many requests"]]
        }),
    );

    let result = hub.search("engine").await;

    assert_eq!(hub.providers.asked_providers()[0], "searxng");
    assert_eq!(result["structuredContent"]["provider"], "site_apis");
    assert_eq!(result["structuredContent"]["fallbackQuality"], false);
}

#[sqlx::test(migrations = false)]
async fn asks_every_site_api_and_interleaves_their_results(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let hub = Hub::start(options, |_| {}).await;
    hub.providers.fail("github", StatusCode::FORBIDDEN);

    let result = hub
        .call_as(
            ME,
            None,
            json!({ "query": "analytical engine", "count": 6 }),
        )
        .await["result"]
        .clone();

    let queries: Vec<(&str, String)> = hub
        .providers
        .asked()
        .into_iter()
        .map(|asked| (asked.provider, asked.query.unwrap()))
        .collect();
    for expected in [
        ("openalex", "search=analytical+engine&per_page=6"),
        (
            "arxiv",
            "search_query=all%3Aanalytical+engine&max_results=6",
        ),
        ("github", "q=analytical+engine&per_page=6"),
        ("wikipedia", "q=analytical+engine&limit=6"),
        (
            "stackexchange",
            "q=analytical+engine&site=stackoverflow&order=desc&sort=relevance&pagesize=6",
        ),
    ] {
        assert!(
            queries.contains(&(expected.0, expected.1.to_owned())),
            "{expected:?} not in {queries:?}"
        );
    }
    assert_eq!(result["structuredContent"]["provider"], "site_apis");
    assert_eq!(
        result["structuredContent"]["results"],
        json!([
            {
                "title": "Sketch of the Analytical Engine",
                "url": "https://doi.org/10.1000/engine",
                "text": "The analytical engine",
                "site": "openalex",
            },
            {
                "title": "Analytical Engines\n  Revisited",
                "url": "http://arxiv.org/abs/2601.00001v1",
                "text": "Notes on the engine.",
                "site": "arxiv",
            },
            {
                "title": "Analytical engine",
                "url": format!("{}/wikipedia/wiki/Analytical_engine%3F", hub.providers.url),
                "text": "Proposed mechanical computer",
                "site": "wikipedia",
            },
            {
                "title": "How did the engine loop?",
                "url": "https://stackoverflow.com/q/1",
                "text": "7 votes, answered",
                "site": "stack_overflow",
            },
            {
                "title": "Notes",
                "url": "https://openalex.org/W2",
                "text": "",
                "site": "openalex",
            },
            {
                "title": "Second Paper",
                "url": "http://arxiv.org/abs/2601.00002v1",
                "text": "Second summary.",
                "site": "arxiv",
            },
        ])
    );
    assert!(
        text(&result).contains("\n1. Sketch of the Analytical Engine\nURL: https://doi.org/10.1000/engine\nSite: openalex\nSnippet:\nThe analytical engine\n"),
        "{}",
        text(&result)
    );
}

#[sqlx::test(migrations = false)]
async fn says_search_failed_naming_each_failure(_: PgPoolOptions, options: PgConnectOptions) {
    let hub = Hub::start(options, |_| {}).await;
    for site in ["openalex", "arxiv", "github", "wikipedia", "stackexchange"] {
        hub.providers.fail(site, StatusCode::SERVICE_UNAVAILABLE);
    }

    let result = hub.search("engine").await;

    assert_eq!(result["isError"], true);
    assert_eq!(result.get("structuredContent"), None);
    assert_eq!(
        text(&result),
        "Search failed. exa: no key; tavily: no key; brave: no key; searxng: no URL; site_apis: \
         openalex: answered 503 Service Unavailable, arxiv: answered 503 Service Unavailable, \
         github: answered 503 Service Unavailable, wikipedia: answered 503 Service Unavailable, \
         stack_overflow: answered 503 Service Unavailable"
    );
}

#[sqlx::test(migrations = false)]
async fn refuses_a_count_outside_the_limits(_: PgPoolOptions, options: PgConnectOptions) {
    let hub = Hub::start(options, keyed).await;

    for count in [0, 11, 256, -1] {
        let body = hub
            .call_as(ME, None, json!({ "query": "engine", "count": count }))
            .await;

        assert_eq!(body["error"]["code"], -32602, "{body}");
        assert_eq!(body["error"]["message"], "count must be from 1 to 10");
    }
    assert_eq!(hub.providers.asked_providers(), Vec::<&str>::new());
}

#[sqlx::test(migrations = false)]
async fn returns_the_stored_result_for_a_repeated_tool_call_id(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let hub = Hub::start(options, keyed).await;

    let first = hub
        .call_as(ME, Some("call-1"), json!({ "query": "engine" }))
        .await;
    hub.providers.fail("exa", StatusCode::PAYMENT_REQUIRED);
    let repeated = hub
        .call_as(ME, Some("call-1"), json!({ "query": "engine" }))
        .await;

    assert_eq!(hub.providers.asked_providers(), ["exa"]);
    assert_eq!(repeated["result"], first["result"]);
    assert_eq!(repeated["result"]["structuredContent"]["provider"], "exa");
    assert_eq!(
        hub.stored().await,
        [(ME, "call-1".to_owned(), "web_search".to_owned())]
    );
}

#[sqlx::test(migrations = false)]
async fn runs_the_tool_again_for_another_user_other_arguments_or_no_call_id(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let hub = Hub::start(options, keyed).await;

    hub.call_as(ME, Some("call-1"), json!({ "query": "engine" }))
        .await;
    hub.call_as(SOMEONE_ELSE, Some("call-1"), json!({ "query": "engine" }))
        .await;
    let other_query = hub
        .call_as(ME, Some("call-1"), json!({ "query": "loom" }))
        .await;
    hub.call_as(ME, None, json!({ "query": "engine" })).await;
    hub.call_as(ME, Some(""), json!({ "query": "engine" }))
        .await;

    assert_eq!(
        hub.providers.asked_providers(),
        ["exa", "exa", "exa", "exa", "exa"]
    );
    assert_eq!(
        other_query["result"]["content"][0]["text"]
            .as_str()
            .unwrap()
            .lines()
            .next(),
        Some("Results for: loom")
    );
    assert_eq!(
        hub.stored().await,
        [
            (ME, "call-1".to_owned(), "web_search".to_owned()),
            (SOMEONE_ELSE, "call-1".to_owned(), "web_search".to_owned()),
        ]
    );
}

#[sqlx::test(migrations = false)]
async fn treats_an_idempotency_key_over_255_bytes_as_none(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let hub = Hub::start(options, keyed).await;
    let longest = "k".repeat(255);
    let too_long = "k".repeat(256);

    for call_id in [&longest, &longest, &too_long, &too_long] {
        hub.call_as(ME, Some(call_id), json!({ "query": "engine" }))
            .await;
    }

    assert_eq!(hub.providers.asked_providers(), ["exa", "exa", "exa"]);
    assert_eq!(hub.stored().await, [(ME, longest, "web_search".to_owned())]);
}

#[sqlx::test(migrations = false)]
async fn keeps_no_failed_search_so_a_rerun_searches_again(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let hub = Hub::start(options, |search| search.exa.api_key = "exa-key".into()).await;
    hub.providers.fail("exa", StatusCode::INTERNAL_SERVER_ERROR);
    for site in ["openalex", "arxiv", "github", "wikipedia", "stackexchange"] {
        hub.providers.fail(site, StatusCode::SERVICE_UNAVAILABLE);
    }

    let failed = hub
        .call_as(ME, Some("call-1"), json!({ "query": "engine" }))
        .await;
    let retried = hub
        .call_as(ME, Some("call-1"), json!({ "query": "engine" }))
        .await;

    assert_eq!(failed["result"]["isError"], true);
    assert_eq!(retried["result"]["isError"], true);
    assert_eq!(
        hub.providers
            .asked_providers()
            .iter()
            .filter(|provider| **provider == "exa")
            .count(),
        2
    );
    assert_eq!(hub.stored().await, []);
}

#[sqlx::test(migrations = false)]
async fn searches_and_answers_when_tool_results_cannot_be_read_or_written(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    for (case, break_storage) in [
        ("no tool_results table", "DROP TABLE zumi_api.tool_results"),
        (
            "inserts refused",
            "ALTER TABLE zumi_api.tool_results ADD CONSTRAINT refused CHECK (false) NOT VALID",
        ),
    ] {
        let hub = Hub::start(options.clone(), keyed).await;
        sqlx::query(break_storage)
            .execute(&hub.db().await)
            .await
            .unwrap();

        let started = Instant::now();
        let body = hub
            .call_as(ME, Some("call-1"), json!({ "query": "engine" }))
            .await;

        assert!(
            started.elapsed() < Duration::from_secs(5),
            "{case}: took {:?}",
            started.elapsed()
        );
        assert_eq!(body["result"]["isError"], false, "{case}: {body}");
        assert_eq!(
            body["result"]["structuredContent"]["provider"], "exa",
            "{case}"
        );
        assert_eq!(hub.providers.asked_providers(), ["exa"], "{case}");
        sqlx::query("DROP SCHEMA zumi_api CASCADE")
            .execute(&hub.db().await)
            .await
            .unwrap();
    }
}

#[sqlx::test(migrations = false)]
async fn accepts_only_a_run_token_for_an_open_run_of_its_user(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let hub = Hub::start(options, keyed).await;
    let list = json!({ "jsonrpc": "2.0", "id": 1, "method": "tools/list" });
    let run_token = hub.token(ME);
    let app_token = hub.keycloak.app_token(ME, |_| {});
    let (my_run, their_run, ended, old, unknown) = (
        MY_RUN.to_string(),
        THEIR_RUN.to_string(),
        MY_ENDED_RUN.to_string(),
        MY_OLD_RUN.to_string(),
        Uuid::from_u128(99).to_string(),
    );

    for (case, token, run, expected, code) in [
        (
            "no token",
            None,
            Some(&my_run),
            StatusCode::UNAUTHORIZED,
            None,
        ),
        (
            "not a JWT",
            Some("garbage"),
            Some(&my_run),
            StatusCode::UNAUTHORIZED,
            None,
        ),
        (
            "an app token for zumi-api",
            Some(app_token.as_str()),
            Some(&my_run),
            StatusCode::UNAUTHORIZED,
            None,
        ),
        (
            "no Run-Id",
            Some(run_token.as_str()),
            None,
            StatusCode::FORBIDDEN,
            Some("forbidden"),
        ),
        (
            "another user's run",
            Some(run_token.as_str()),
            Some(&their_run),
            StatusCode::FORBIDDEN,
            Some("forbidden"),
        ),
        (
            "an unknown run",
            Some(run_token.as_str()),
            Some(&unknown),
            StatusCode::FORBIDDEN,
            Some("forbidden"),
        ),
        (
            "an ended run",
            Some(run_token.as_str()),
            Some(&ended),
            StatusCode::FORBIDDEN,
            Some("run_ended"),
        ),
        (
            "a run older than runs.max_age",
            Some(run_token.as_str()),
            Some(&old),
            StatusCode::FORBIDDEN,
            Some("run_ended"),
        ),
        (
            "the user's open run",
            Some(run_token.as_str()),
            Some(&my_run),
            StatusCode::OK,
            None,
        ),
    ] {
        let (status, headers, body) = hub.post(token, run.map(String::as_str), None, &list).await;

        assert_eq!(status, expected, "{case}: {body}");
        if expected == StatusCode::UNAUTHORIZED {
            assert!(
                headers["www-authenticate"]
                    .to_str()
                    .unwrap()
                    .starts_with("Bearer"),
                "{case}"
            );
        }
        if let Some(code) = code {
            assert_eq!(body["code"], code, "{case}");
        }
    }
    assert_eq!(hub.providers.asked_providers(), Vec::<&str>::new());
}

#[sqlx::test(migrations = false)]
async fn refuses_web_search_to_a_run_token_without_the_search_scope(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let hub = Hub::start(options, keyed).await;

    let (status, _, body) = hub
        .post(
            Some(&hub.keycloak.run_token(ME, "openid browse")),
            Some(&MY_RUN.to_string()),
            None,
            &json!({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": { "name": "web_search", "arguments": { "query": "engine" } },
            }),
        )
        .await;

    assert_eq!(status, StatusCode::OK);
    assert_eq!(body["error"]["code"], -32600, "{body}");
    assert_eq!(body["error"]["message"], "This run may not use the tool.");
    assert_eq!(hub.providers.asked_providers(), Vec::<&str>::new());
}

#[sqlx::test(migrations = false)]
async fn refuses_every_call_while_postgres_is_unreachable(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let hub = Hub::start_on(options.clone(), options.port(9), keyed).await;

    let (status, _, body) = hub
        .post(
            Some(&hub.token(ME)),
            Some(&MY_RUN.to_string()),
            None,
            &json!({ "jsonrpc": "2.0", "id": 1, "method": "tools/list" }),
        )
        .await;

    assert_eq!(status, StatusCode::SERVICE_UNAVAILABLE);
    assert_eq!(body["code"], "unavailable");
}
