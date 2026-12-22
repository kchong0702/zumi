use keyring::{Entry, Error, Result};

fn entry() -> Result<Entry> {
    Entry::new("com.zumi.desktop", "session")
}

pub(super) fn load() -> Result<Option<String>> {
    match entry()?.get_password() {
        Err(Error::NoEntry) => Ok(None),
        result => result.map(Some),
    }
}

pub(super) fn store(session_token: &str) -> Result<()> {
    entry()?.set_password(session_token)
}

pub(super) fn delete() -> Result<()> {
    match entry()?.delete_credential() {
        Err(Error::NoEntry) => Ok(()),
        result => result,
    }
}
