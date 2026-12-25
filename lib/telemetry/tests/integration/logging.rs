use telemetry::{Error, filter};

#[test]
fn a_disabled_target_stays_off_whatever_the_level() {
    let filter = filter("trace,noisy=debug", &["noisy"]).unwrap();

    assert!(filter.to_string().contains("noisy=off"), "{filter}");
}

#[test]
fn refuses_a_level_that_is_not_a_filter() {
    let error = Error::from(filter("info=loud", &[]).unwrap_err());

    assert_eq!(error.to_string(), "the log level is not a valid filter");
}
