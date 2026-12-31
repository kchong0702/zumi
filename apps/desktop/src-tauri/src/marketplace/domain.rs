use url::Url;

use crate::authorization::AuthorizationError;

pub fn consent_page(url: &str) -> Result<Url, AuthorizationError> {
    let page = Url::parse(url)?;

    if page.scheme() != "https" {
        return Err(AuthorizationError::NotHttps);
    }

    Ok(page)
}
