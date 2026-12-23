#[expect(
    deprecated,
    reason = "ring is the provider the services' other TLS clients already use"
)]
pub(crate) fn install_provider() {
    let _ = rustls::crypto::ring::default_provider().install_default();
}
