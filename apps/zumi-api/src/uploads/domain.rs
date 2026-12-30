use uuid::Uuid;

pub(super) const HTML: &str = "text/html";
const WORD: &str = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
const WORD_BODY: &[u8] = b"word/document.xml";

pub(super) fn key(user: Uuid, hash: &str) -> String {
    format!("uploads/{user}/{hash}")
}

pub(super) fn picture(content: &[u8]) -> Option<&'static str> {
    match content {
        [0x89, b'P', b'N', b'G', b'\r', b'\n', 0x1a, b'\n', ..] => Some("image/png"),
        [0xff, 0xd8, 0xff, ..] => Some("image/jpeg"),
        [b'G', b'I', b'F', b'8', b'7' | b'9', b'a', ..] => Some("image/gif"),
        [
            b'R',
            b'I',
            b'F',
            b'F',
            _,
            _,
            _,
            _,
            b'W',
            b'E',
            b'B',
            b'P',
            ..,
        ] => Some("image/webp"),
        _ => None,
    }
}

fn is_word(content: &[u8]) -> bool {
    content.starts_with(b"PK\x03\x04")
        && content
            .windows(WORD_BODY.len())
            .any(|part| part == WORD_BODY)
}

pub(super) fn document(content: &[u8], html: bool) -> Option<&'static str> {
    if content.starts_with(b"%PDF-") {
        return Some("application/pdf");
    }

    if is_word(content) {
        return Some(WORD);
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
