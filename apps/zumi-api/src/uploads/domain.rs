use uuid::Uuid;

pub(super) const HTML: &str = "text/html";

pub(super) fn key(user: Uuid, hash: &str) -> String {
    format!("uploads/{user}/{hash}")
}

pub(super) fn media_type(content: &[u8], html: bool) -> Option<&'static str> {
    if content.starts_with(b"%PDF-") {
        return Some("application/pdf");
    }

    let text = std::str::from_utf8(content).ok()?;

    if text.trim().is_empty() || text.contains('\0') {
        return None;
    }

    Some(if html {
        HTML
    } else {
        "text/plain; charset=utf-8"
    })
}
