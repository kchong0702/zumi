use std::collections::HashMap;

use desktop_lib::auth::{AuthError, Authorization};

const CALLBACK: &str = "http://127.0.0.1:4000/callback";

fn query(authorization: &Authorization) -> HashMap<String, String> {
    authorization.url().query_pairs().into_owned().collect()
}

#[test]
fn the_page_asks_for_a_code_with_pkce_at_the_loopback_address() {
    let query = query(&Authorization::new(4000).unwrap());

    assert_eq!(query["client_id"], "zumi-app");
    assert_eq!(query["response_type"], "code");
    assert_eq!(query["redirect_uri"], CALLBACK);
    assert_eq!(query["code_challenge_method"], "S256");
    assert_eq!(
        query["scope"],
        "openid offline_access app search browse schedule"
    );
}

#[test]
fn a_callback_with_this_sign_ins_state_gives_its_code() {
    let authorization = Authorization::new(4000).unwrap();
    let state = &query(&authorization)["state"];

    let redemption = authorization
        .redeem(&format!("{CALLBACK}?state={state}&code=abc"))
        .unwrap();

    assert_eq!(redemption.code, "abc");
    assert_eq!(redemption.redirect_uri, CALLBACK);
}

#[test]
fn a_callback_with_another_state_or_none_is_refused() {
    for callback in ["?state=other&code=abc", "?code=abc"] {
        let result = Authorization::new(4000)
            .unwrap()
            .redeem(&format!("{CALLBACK}{callback}"));

        assert!(matches!(result, Err(AuthError::WrongState)), "{callback}");
    }
}

#[test]
fn a_callback_with_an_error_is_refused() {
    let authorization = Authorization::new(4000).unwrap();
    let state = &query(&authorization)["state"];

    let result = authorization.redeem(&format!("{CALLBACK}?state={state}&error=access_denied"));

    assert!(matches!(result, Err(AuthError::Refused(_))));
}
