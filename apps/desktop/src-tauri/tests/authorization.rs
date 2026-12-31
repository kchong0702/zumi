use std::{
    collections::HashMap,
    io::{Read, Write},
    net::{SocketAddr, TcpStream},
};

use desktop_lib::{
    auth::sign_in_page,
    authorization::{Authorization, AuthorizationError, Loopback, Redemption},
    marketplace::consent_page,
};
use url::Url;

fn come_back(authorization: &Authorization, query: &str) {
    let address = Url::parse(authorization.redirect_uri()).unwrap();
    let port = address.port().unwrap();
    let mut browser = TcpStream::connect(SocketAddr::from(([127, 0, 0, 1], port))).unwrap();

    let request =
        format!("GET /cb HTTP/1.1\r\nHost: {address}\r\nFull-Url: {address}?{query}\r\n\r\n");

    browser.write_all(request.as_bytes()).unwrap();
    browser.read_to_end(&mut Vec::new()).ok();
}

async fn finish_with(query: &str) -> Result<Redemption, AuthorizationError> {
    let loopback = Loopback::default();
    let authorization = loopback.start("").unwrap();
    let query = query.replace("STATE", authorization.state().secret());
    come_back(&authorization, &query);

    loopback.finish(authorization).await
}

#[test]
fn the_sign_in_page_asks_for_a_code_with_pkce_at_the_loopback_address() {
    let authorization = Loopback::default().start("/callback").unwrap();

    let query: HashMap<String, String> = sign_in_page(&authorization)
        .unwrap()
        .query_pairs()
        .into_owned()
        .collect();

    assert_eq!(query["client_id"], "zumi-app");
    assert_eq!(query["response_type"], "code");
    assert_eq!(query["redirect_uri"], authorization.redirect_uri());
    assert!(query["redirect_uri"].starts_with("http://127.0.0.1:"));
    assert!(query["redirect_uri"].ends_with("/callback"));
    assert_eq!(query["state"], *authorization.state().secret());
    assert_eq!(query["code_challenge"], authorization.challenge().as_str());
    assert_eq!(query["code_challenge_method"], "S256");
    assert_eq!(
        query["scope"],
        "openid offline_access app search browse schedule connections tasks"
    );
}

#[tokio::test]
async fn a_callback_with_this_authorizations_state_gives_its_code() {
    let loopback = Loopback::default();
    let authorization = loopback.start("").unwrap();
    let redirect_uri = authorization.redirect_uri().to_owned();

    come_back(
        &authorization,
        &format!("state={}&code=abc", authorization.state().secret()),
    );

    let redemption = loopback.finish(authorization).await.unwrap();

    assert_eq!(redemption.code, "abc");
    assert_eq!(redemption.redirect_uri, redirect_uri);
}

#[tokio::test]
async fn a_callback_with_another_state_or_none_is_refused() {
    for query in ["state=other&code=abc", "code=abc"] {
        let result = finish_with(query).await;

        assert!(
            matches!(result, Err(AuthorizationError::WrongState)),
            "{query}"
        );
    }
}

#[tokio::test]
async fn a_callback_with_an_error_is_refused() {
    let result = finish_with("state=STATE&error=access_denied").await;

    assert!(matches!(result, Err(AuthorizationError::Refused(_))));
}

#[tokio::test]
async fn cancelling_or_starting_another_authorization_stops_the_one_that_waits() {
    let loopback = Loopback::default();
    let first = loopback.start("").unwrap();
    let second = loopback.start("").unwrap();

    assert!(matches!(
        loopback.finish(first).await,
        Err(AuthorizationError::Cancelled)
    ));

    loopback.cancel();

    assert!(matches!(
        loopback.finish(second).await,
        Err(AuthorizationError::Cancelled)
    ));
}

#[tokio::test(start_paused = true)]
async fn a_browser_that_never_comes_back_times_out() {
    let loopback = Loopback::default();
    let authorization = loopback.start("").unwrap();

    assert!(matches!(
        loopback.finish(authorization).await,
        Err(AuthorizationError::TimedOut)
    ));
}

#[test]
fn only_an_https_consent_page_opens() {
    assert!(consent_page("https://accounts.example.com/consent?state=a").is_ok());

    for url in [
        "http://accounts.example.com",
        "file:///etc/passwd",
        "javascript:alert(1)",
    ] {
        assert!(
            matches!(consent_page(url), Err(AuthorizationError::NotHttps)),
            "{url}"
        );
    }
}
