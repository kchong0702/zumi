use std::{sync::Arc, time::Duration};

use reqwest::{Method, StatusCode};
use serde_json::{Value, json};
use sqlx::{
    PgPool,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use uuid::Uuid;
use zumi_api::{RUN_ID, TOOL_CALL_ID, db};

use crate::common::{self, FakeHarness, FakeKeycloak, REDIRECT_URI};

const ME: Uuid = Uuid::from_u128(1);
const SOMEONE_ELSE: Uuid = Uuid::from_u128(2);
const MY_RUN: Uuid = Uuid::from_u128(11);
const THEIR_RUN: Uuid = Uuid::from_u128(12);

struct Api {
    keycloak: Arc<FakeKeycloak>,
    harness: Arc<FakeHarness>,
    address: String,
    pool: PgPool,
    db: PgPool,
}

impl Api {
    async fn process(&self) -> String {
        let mut config = common::config(
            &self.keycloak,
            &self.harness.url,
            common::search("http://127.0.0.1:9"),
        );

        config.schedules.check_every = Duration::from_millis(50);
        let router = common::router(config, self.pool.clone()).unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap().to_string();
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        address
    }

    async fn start(options: PgConnectOptions) -> Self {
        let keycloak = FakeKeycloak::start().await;
        let harness = FakeHarness::start(Vec::new(), Vec::new()).await;
        let pool = db::connect(options.clone(), "zumi_api", Duration::from_secs(5));
        db::migrate(&pool, "zumi_api").await.unwrap();
        let db = PgPoolOptions::new().connect_with(options).await.unwrap();

        sqlx::query(
            "INSERT INTO zumi_api.run_grants (id, user_id, scope) \
             VALUES ($1, $2, 'schedule'), ($3, $4, 'schedule')",
        )
        .bind(MY_RUN)
        .bind(ME)
        .bind(THEIR_RUN)
        .bind(SOMEONE_ELSE)
        .execute(&db)
        .await
        .unwrap();

        let mut api = Self {
            keycloak,
            harness,
            address: String::new(),
            pool,
            db,
        };

        api.address = api.process().await;

        api
    }

    async fn sign_in(&self, user: Uuid) {
        let (code, verifier) = self.keycloak.authorize(user);

        let response = reqwest::Client::new()
            .post(format!("http://{}/api/auth/session", self.address))
            .json(&json!({
                "code": code,
                "codeVerifier": verifier,
                "redirectUri": REDIRECT_URI,
            }))
            .send()
            .await
            .unwrap();

        assert_eq!(response.status(), StatusCode::OK);
    }

    async fn send(
        &self,
        user: Uuid,
        method: Method,
        path: &str,
        body: Option<Value>,
    ) -> (StatusCode, Value) {
        let mut request = reqwest::Client::new()
            .request(method, format!("http://{}{path}", self.address))
            .bearer_auth(self.keycloak.app_token(user, |_| {}));

        if let Some(body) = body {
            request = request.json(&body);
        }

        let response = request.send().await.unwrap();

        (response.status(), response.json().await.unwrap())
    }

    async fn jobs(&self, user: Uuid) -> Vec<Value> {
        let (status, jobs) = self.send(user, Method::GET, "/api/schedules", None).await;

        assert_eq!(status, StatusCode::OK, "{jobs}");

        jobs.as_array().unwrap().clone()
    }

    async fn change(&self, job: &Value, change: Value) -> (StatusCode, Value) {
        let mut body = change;
        body["version"] = job["version"].clone();
        let path = format!("/api/schedules/{}", job["id"].as_str().unwrap());

        self.send(ME, Method::PATCH, &path, Some(body)).await
    }

    async fn tool_with_scope(
        &self,
        user: Uuid,
        scope: &str,
        call_id: &str,
        tool: &str,
        arguments: Value,
    ) -> Value {
        let run = if user == ME { MY_RUN } else { THEIR_RUN };

        reqwest::Client::new()
            .post(format!("http://{}/api/mcp", self.address))
            .header("accept", "application/json, text/event-stream")
            .header(RUN_ID, run.to_string())
            .header(TOOL_CALL_ID, call_id)
            .bearer_auth(self.keycloak.run_token(user, scope))
            .json(&json!({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": { "name": tool, "arguments": arguments },
            }))
            .send()
            .await
            .unwrap()
            .json()
            .await
            .unwrap()
    }

    async fn tool(&self, user: Uuid, tool: &str, arguments: Value) -> Value {
        let call_id = Uuid::new_v4().to_string();

        self.tool_with_scope(user, "openid schedule", &call_id, tool, arguments)
            .await
    }

    async fn job(&self, when: Value) -> Value {
        let made = self
            .tool(
                ME,
                "create_schedule",
                json!({ "task": "Send me a morning brief", "when": when, "timezone": "UTC" }),
            )
            .await;

        let text = made["result"]["content"][0]["text"].as_str().unwrap();

        let id = text
            .lines()
            .find_map(|line| line.strip_prefix("id: "))
            .unwrap();

        self.jobs(ME)
            .await
            .into_iter()
            .find(|job| job["id"] == id)
            .unwrap()
    }

    async fn make_due(&self, job: &Value, ago: &str) {
        sqlx::query(
            "UPDATE zumi_api.schedules SET next_run_at = now() - $2::text::interval, \
             timing = CASE WHEN timing ? 'date' \
             THEN jsonb_set(timing, '{date}', '\"2020-01-01\"') ELSE timing END \
             WHERE id = $1::text::uuid",
        )
        .bind(job["id"].as_str().unwrap())
        .bind(ago)
        .execute(&self.db)
        .await
        .unwrap();
    }

    fn started(&self) -> Vec<Value> {
        self.harness
            .requests()
            .into_iter()
            .filter(|request| request.path == "/runs")
            .map(|request| request.body.unwrap())
            .collect()
    }

    async fn until_last_run(&self, result: &str) -> Value {
        for _ in 0..100 {
            let job = self.jobs(ME).await.remove(0);

            if job["lastRun"]["result"] == result {
                return job;
            }

            tokio::time::sleep(Duration::from_millis(50)).await;
        }

        panic!("no last run {result}: {:?}", self.jobs(ME).await);
    }
}

fn every_day() -> Value {
    json!({
        "repeats": "weekly",
        "days": ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"],
        "time": "08:00",
    })
}

fn once(date: &str) -> Value {
    json!({ "repeats": "once", "date": date, "time": "08:00" })
}

async fn a_few_checks() {
    tokio::time::sleep(Duration::from_millis(300)).await;
}

#[sqlx::test(migrations = false)]
async fn a_tool_call_makes_one_job_however_often_it_is_sent(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;

    let job = json!({
        "task": "Send me a morning brief",
        "when": { "repeats": "weekly", "days": ["friday", "monday"], "time": "08:00" },
        "timezone": "Asia/Singapore",
    });

    let make = || {
        api.tool_with_scope(
            ME,
            "openid schedule",
            "call-1",
            "create_schedule",
            job.clone(),
        )
    };

    let made = make().await;

    sqlx::query("DELETE FROM zumi_api.tool_idempotency_keys")
        .execute(&api.db)
        .await
        .unwrap();

    let again = make().await;

    let text = made["result"]["content"][0]["text"].as_str().unwrap();

    assert!(text.starts_with("Scheduled."), "{text}");
    assert!(
        text.contains("when: every Monday, Friday at 08:00 (Asia/Singapore)\nnext run: "),
        "{text}"
    );
    assert_eq!(made, again);

    let jobs = api.jobs(ME).await;

    assert_eq!(jobs.len(), 1);
    assert_eq!(jobs[0]["task"], "Send me a morning brief");
    assert_eq!(jobs[0]["when"]["days"], json!(["monday", "friday"]));
    assert_eq!(jobs[0]["timezone"], "Asia/Singapore");
    assert_eq!(jobs[0]["status"], "on");
    assert_eq!(jobs[0]["lastRun"], Value::Null);
}

#[sqlx::test(migrations = false)]
async fn a_tool_call_the_model_can_fix_says_what_is_wrong(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    let weekly = |days: Value, time| json!({ "repeats": "weekly", "days": days, "time": time });

    for (task, when, timezone, problem) in [
        (" ", every_day(), "UTC", "task must have from 1 to 100"),
        (
            "Brief",
            weekly(json!([]), "08:00"),
            "UTC",
            "at least one day",
        ),
        ("Brief", weekly(json!(["monday"]), "8am"), "UTC", "HH:MM"),
        ("Brief", every_day(), "Mars/Base", "IANA name"),
        ("Brief", once("2020-01-01"), "UTC", "already passed"),
        (
            "Brief",
            json!({ "repeats": "monthly", "day": 32, "time": "08:00" }),
            "UTC",
            "from 1 to 31",
        ),
        (
            "Brief",
            json!({ "repeats": "hourly", "time": "08:00" }),
            "UTC",
            "unknown variant `hourly`",
        ),
    ] {
        let answer = api
            .tool(
                ME,
                "create_schedule",
                json!({ "task": task, "when": when, "timezone": timezone }),
            )
            .await;

        assert!(answer.to_string().contains(problem), "{problem}: {answer}");
    }

    assert_eq!(api.jobs(ME).await, [] as [Value; 0]);

    for _ in 0..3 {
        api.job(every_day()).await;
    }

    let full = api
        .tool(
            ME,
            "create_schedule",
            json!({ "task": "Brief", "when": every_day(), "timezone": "UTC" }),
        )
        .await;

    assert!(
        full["error"]["message"]
            .as_str()
            .unwrap()
            .contains("already has 3 jobs"),
        "{full}"
    );
}

#[sqlx::test(migrations = false)]
async fn zumi_lists_changes_pauses_and_deletes_a_job(_: PgPoolOptions, options: PgConnectOptions) {
    let api = Api::start(options).await;
    let job = api.job(every_day()).await;
    let id = job["id"].clone();

    let listed = api.tool(ME, "list_schedules", json!({})).await;

    let changed = api
        .tool(
            ME,
            "update_schedule",
            json!({ "id": id, "when": once("2099-01-31"), "enabled": false }),
        )
        .await;

    let paused = api.jobs(ME).await;
    let deleted = api.tool(ME, "delete_schedule", json!({ "id": id })).await;
    let gone = api.tool(ME, "delete_schedule", json!({ "id": id })).await;

    let text = |answer: &Value| answer["result"]["content"][0]["text"].to_string();

    assert!(text(&listed).contains("every day at 08:00"), "{listed}");
    assert!(text(&changed).contains("the job is paused"), "{changed}");
    assert_eq!(
        (&paused[0]["when"], &paused[0]["status"]),
        (&once("2099-01-31"), &json!("paused"))
    );
    assert!(text(&deleted).contains("Deleted."), "{deleted}");
    assert!(
        gone["error"]["message"]
            .as_str()
            .unwrap()
            .contains("no such job"),
        "{gone}"
    );
    assert_eq!(api.jobs(ME).await, [] as [Value; 0]);
}

#[sqlx::test(migrations = false)]
async fn a_run_without_the_schedule_scope_reaches_no_schedule_tool(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    let job = api.job(every_day()).await;

    for (tool, arguments) in [
        (
            "create_schedule",
            json!({ "task": "Brief", "when": every_day(), "timezone": "UTC" }),
        ),
        ("list_schedules", json!({})),
        (
            "update_schedule",
            json!({ "id": job["id"], "enabled": false }),
        ),
        ("delete_schedule", json!({ "id": job["id"] })),
    ] {
        let answer = api
            .tool_with_scope(ME, "openid search browse", tool, tool, arguments)
            .await;

        assert_eq!(
            answer["error"]["message"], "This run may not use the tool.",
            "{tool}"
        );
    }

    assert_eq!(api.jobs(ME).await, [job]);
}

#[sqlx::test(migrations = false)]
async fn another_users_job_is_out_of_reach_by_route_and_by_tool(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    let job = api.job(every_day()).await;
    let path = format!("/api/schedules/{}", job["id"].as_str().unwrap());

    let (changed, _) = api
        .send(
            SOMEONE_ELSE,
            Method::PATCH,
            &path,
            Some(json!({ "version": 1, "enabled": false })),
        )
        .await;

    let (deleted, _) = api.send(SOMEONE_ELSE, Method::DELETE, &path, None).await;
    let listed = api.tool(SOMEONE_ELSE, "list_schedules", json!({})).await;

    assert_eq!(
        (changed, deleted),
        (StatusCode::NOT_FOUND, StatusCode::NOT_FOUND)
    );
    assert_eq!(
        listed["result"]["content"][0]["text"],
        "The user has no scheduled jobs."
    );

    for (tool, arguments) in [
        (
            "update_schedule",
            json!({ "id": job["id"], "enabled": false }),
        ),
        ("delete_schedule", json!({ "id": job["id"] })),
    ] {
        let answer = api.tool(SOMEONE_ELSE, tool, arguments).await;

        assert!(answer["error"].is_object(), "{tool}: {answer}");
    }

    assert_eq!(api.jobs(SOMEONE_ELSE).await, [] as [Value; 0]);
    assert_eq!(api.jobs(ME).await, [job]);
}

#[sqlx::test(migrations = false)]
async fn a_missed_job_starts_one_run_as_the_user_across_two_processes(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    api.process().await;
    let job = api.job(every_day()).await;

    sqlx::query(
        "INSERT INTO zumi_api.preferences \
         (user_id, approvals, capabilities_off, always_allowed_tools, daily_limit) \
         VALUES ($1, 'ask', '{research}', '{gmail_send_message}', 2.5)",
    )
    .bind(ME)
    .execute(&api.db)
    .await
    .unwrap();

    api.make_due(&job, "3 days").await;
    let running = api.until_last_run("started").await;
    a_few_checks().await;
    *api.harness.run_status.lock().unwrap() = "finished";
    let ended = api.until_last_run("worked").await;

    let started = api.started();

    assert_eq!(started.len(), 1);

    let run = started[0]["runId"].as_str().unwrap();

    assert_eq!(
        started[0]["messages"],
        json!([{ "id": run, "role": "user", "content": "Send me a morning brief" }])
    );
    assert_eq!(
        started[0]["forwardedProps"],
        json!({
            "source": "schedule",
            "timezone": "UTC",
            "approvals": "ask",
            "followUp": "queue",
            "capabilitiesOff": ["research"],
            "alwaysAllowedTools": ["gmail_send_message"],
            "dailyLimit": 2.5,
        })
    );

    let requests = api.harness.requests();

    let opened = requests
        .iter()
        .find(|request| request.path == "/threads")
        .unwrap();

    assert_eq!(opened.body, Some(json!({ "kind": "general" })));
    assert_eq!(opened.claims["sub"], ME.to_string());
    assert_eq!(running["nextRunAt"], job["nextRunAt"]);
    assert_eq!(
        (&ended["status"], &ended["version"]),
        (&json!("on"), &job["version"])
    );
}

#[sqlx::test(migrations = false)]
async fn a_firing_keeps_how_the_one_before_ended(_: PgPoolOptions, options: PgConnectOptions) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    let job = api.job(every_day()).await;

    api.make_due(&job, "1 second").await;
    api.until_last_run("started").await;
    *api.harness.run_status.lock().unwrap() = "error";
    api.until_last_run("failed").await;
    *api.harness.run_status.lock().unwrap() = "finished";
    api.make_due(&job, "1 second").await;
    api.until_last_run("worked").await;

    let kept: Vec<(String, String)> =
        sqlx::query_as("SELECT id::text, status FROM zumi_api.schedule_runs ORDER BY created_at")
            .fetch_all(&api.db)
            .await
            .unwrap();

    let started = api.started();
    let run = |place: usize| started[place]["runId"].as_str().unwrap().to_owned();

    assert_eq!(
        kept,
        [(run(0), "failed".to_owned()), (run(1), "worked".to_owned())]
    );
}

#[sqlx::test(migrations = false)]
async fn a_start_a_crash_cut_off_goes_on_under_its_run_id(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    let job = api.job(every_day()).await;
    let run = Uuid::from_u128(77);

    sqlx::query(
        "INSERT INTO zumi_api.schedule_runs (id, schedule_id, status, attempts, run_after) \
         SELECT $1, id, 'starting', 1, now() FROM zumi_api.schedules",
    )
    .bind(run)
    .execute(&api.db)
    .await
    .unwrap();

    let running = api.until_last_run("started").await;

    let started = api.started();

    assert_eq!(started.len(), 1);
    assert_eq!(started[0]["runId"], run.to_string());
    assert_eq!(running["nextRunAt"], job["nextRunAt"]);
}

#[sqlx::test(migrations = false)]
async fn a_one_off_is_listed_as_done_once_it_ran_and_a_new_time_brings_it_back(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    let job = api.job(once("2099-01-31")).await;

    api.make_due(&job, "1 second").await;
    let done = api.until_last_run("started").await;

    let (_, renamed) = api
        .change(&done, json!({ "task": "Send me the news" }))
        .await;

    let (status, back) = api
        .change(&renamed, json!({ "when": once("2099-02-01") }))
        .await;

    assert_eq!(
        (&done["status"], &done["nextRunAt"]),
        (&json!("done"), &Value::Null)
    );
    assert_eq!(renamed["status"], "done");
    assert_eq!(status, StatusCode::OK, "{back}");
    assert_eq!(
        (&back["status"], &back["nextRunAt"]),
        (&json!("on"), &json!("2099-02-01T08:00:00Z"))
    );
    assert_eq!(api.started().len(), 1);
}

#[sqlx::test(migrations = false)]
async fn a_paused_job_skips_its_time_and_goes_on_from_now(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    let daily = api.job(every_day()).await;
    let (_, paused) = api.change(&daily, json!({ "enabled": false })).await;
    let one_off = api.job(once("2099-01-31")).await;
    let (_, one_off) = api.change(&one_off, json!({ "enabled": false })).await;

    sqlx::query(
        "UPDATE zumi_api.schedules SET timing = jsonb_set(timing, '{date}', '\"2020-01-01\"') \
         WHERE timing->>'repeats' = 'once'",
    )
    .execute(&api.db)
    .await
    .unwrap();

    a_few_checks().await;
    let (_, resumed) = api.change(&paused, json!({ "enabled": true })).await;
    let (passed, refusal) = api.change(&one_off, json!({ "enabled": true })).await;

    assert_eq!(
        (&paused["status"], &paused["nextRunAt"]),
        (&json!("paused"), &Value::Null)
    );
    assert_eq!(resumed["nextRunAt"], daily["nextRunAt"]);
    assert_eq!(
        (passed, &refusal["code"]),
        (StatusCode::UNPROCESSABLE_ENTITY, &json!("time_passed"))
    );
    assert_eq!(api.started(), [] as [Value; 0]);
}

#[sqlx::test(migrations = false)]
async fn an_edit_over_a_newer_version_changes_nothing(_: PgPoolOptions, options: PgConnectOptions) {
    let api = Api::start(options).await;
    let job = api.job(every_day()).await;

    let (_, renamed) = api
        .change(&job, json!({ "task": "Send me the news" }))
        .await;

    let (stale, refusal) = api
        .change(&job, json!({ "task": "Water the plants" }))
        .await;

    assert_eq!(renamed["nextRunAt"], job["nextRunAt"]);
    assert_eq!(
        (stale, &refusal["code"]),
        (StatusCode::CONFLICT, &json!("job_changed"))
    );
    assert_eq!(api.jobs(ME).await, [renamed]);
}

#[sqlx::test(migrations = false)]
async fn a_job_whose_user_must_sign_in_again_says_so_and_stays_scheduled(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    api.keycloak.disable(ME);
    let job = api.job(every_day()).await;

    api.make_due(&job, "1 second").await;
    let refused = api.until_last_run("sign_in_needed").await;

    assert_eq!(
        (&refused["status"], &refused["nextRunAt"]),
        (&json!("on"), &job["nextRunAt"])
    );
    assert_eq!(api.started(), [] as [Value; 0]);
}

#[sqlx::test(migrations = false)]
async fn a_job_the_harness_never_takes_is_given_up_until_its_next_time(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    let job = api.job(every_day()).await;
    *api.harness.answer.lock().unwrap() = Some((StatusCode::SERVICE_UNAVAILABLE, "{}"));

    api.make_due(&job, "1 second").await;
    let given_up = api.until_last_run("unavailable").await;

    let opened = |api: &Api| {
        api.harness
            .requests()
            .iter()
            .filter(|request| request.path == "/threads")
            .count()
    };

    let tries = opened(&api);
    a_few_checks().await;

    assert_eq!((tries, opened(&api)), (2, 2));
    assert_eq!(
        (&given_up["status"], &given_up["nextRunAt"]),
        (&json!("on"), &job["nextRunAt"])
    );
}

#[sqlx::test(migrations = false)]
async fn pausing_moving_or_deleting_a_job_that_waits_to_start_stops_it(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    let paused = api.job(every_day()).await;
    let moved = api.job(every_day()).await;
    let deleted = api.job(every_day()).await;

    sqlx::query(
        "INSERT INTO zumi_api.schedule_runs (id, schedule_id, status, attempts, run_after) \
         SELECT gen_random_uuid(), id, 'starting', 1, now() + interval '250 ms' \
         FROM zumi_api.schedules",
    )
    .execute(&api.db)
    .await
    .unwrap();

    let (_, paused) = api.change(&paused, json!({ "enabled": false })).await;

    let (_, moved) = api
        .change(&moved, json!({ "when": once("2099-01-31") }))
        .await;

    let path = format!("/api/schedules/{}", deleted["id"].as_str().unwrap());
    let (status, _) = api.send(ME, Method::DELETE, &path, None).await;
    tokio::time::sleep(Duration::from_millis(600)).await;

    assert_eq!(status, StatusCode::OK);
    assert_eq!(paused["lastRun"]["result"], "unavailable");
    assert_eq!(moved["lastRun"]["result"], "unavailable");
    assert_eq!(api.started(), [] as [Value; 0]);
    assert_eq!(api.jobs(ME).await, [moved, paused]);
}

#[sqlx::test(migrations = false)]
async fn a_one_off_that_cannot_start_is_missed_and_not_done(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let api = Api::start(options).await;
    api.sign_in(ME).await;
    let job = api.job(once("2099-01-31")).await;
    *api.harness.answer.lock().unwrap() = Some((StatusCode::SERVICE_UNAVAILABLE, "{}"));

    api.make_due(&job, "1 second").await;
    let starting = api.until_last_run("starting").await;
    let missed = api.until_last_run("unavailable").await;

    assert_eq!(starting["status"], "on");
    assert_eq!(
        (&missed["status"], &missed["nextRunAt"]),
        (&json!("missed"), &Value::Null)
    );
}
