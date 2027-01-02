use rmcp::model::{CallToolResult, ContentBlock, ResourceContents, Tool};

pub(super) fn readable(result: &CallToolResult) -> String {
    let texts: Vec<&str> = result
        .content
        .iter()
        .filter_map(|block| match block {
            ContentBlock::Text(text) => Some(text.text.as_str()),
            ContentBlock::Resource(resource) => match &resource.resource {
                ResourceContents::TextResourceContents { text, .. } => Some(text.as_str()),
                _ => None,
            },
            _ => None,
        })
        .collect();

    if !texts.is_empty() {
        return texts.join("\n");
    }

    result
        .structured_content
        .as_ref()
        .map_or_else(|| "The answer has no text.".to_owned(), ToString::to_string)
}

pub(super) fn writes(tool: &Tool) -> bool {
    tool.annotations
        .as_ref()
        .is_some_and(|annotations| annotations.read_only_hint == Some(false))
}

pub(super) fn problem(text: String) -> CallToolResult {
    CallToolResult::error(vec![ContentBlock::text(text)])
}
