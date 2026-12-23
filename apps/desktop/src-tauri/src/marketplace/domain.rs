use url::Url;

use crate::authorization::AuthorizationError;

/// The consent page at `url`, refusing one that is not https.
pub fn consent_page(url: &str) -> Result<Url, AuthorizationError> {
    let page = Url::parse(url)?;

    if page.scheme() != "https" {
        return Err(AuthorizationError::NotHttps);
    }

    Ok(page)
}
