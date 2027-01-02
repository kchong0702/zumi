use comrak::{
    Arena, Options, format_html,
    nodes::{NodeLink, NodeValue},
    parse_document,
};
use rmcp::model::{
    CallToolResponse, CallToolResult, ContentBlock, JsonObject, ResourceContents, Tool,
};
use serde_json::{Value, json};

use crate::marketplace::Write;

const HTML_BODY: &str = "htmlBody";

fn is_shown(url: &str) -> bool {
    let url = url.to_ascii_lowercase();

    ["https://", "http://", "mailto:"]
        .iter()
        .any(|scheme| url.starts_with(scheme))
}

fn html(markdown: &str) -> String {
    let mut options = Options::default();
    options.extension.strikethrough = true;
    options.extension.table = true;
    options.extension.autolink = true;
    options.extension.tasklist = true;
    options.extension.footnotes = true;
    options.render.hardbreaks = true;
    options.render.escape = true;
    let arena = Arena::new();
    let root = parse_document(&arena, markdown, &options);

    for node in root.descendants().collect::<Vec<_>>() {
        let value = &mut node.data.borrow_mut().value;

        match value {
            NodeValue::Image(link) | NodeValue::Link(link) => {
                let url = if is_shown(&link.url) {
                    link.url.clone()
                } else {
                    String::new()
                };

                *value = NodeValue::Link(Box::new(NodeLink::new(url, "")));
            }
            NodeValue::CodeBlock(code) => code.info.clear(),
            _ => {}
        }
    }

    let mut html = String::new();
    let _ = format_html(root, &options, &mut html);

    html
}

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

pub(super) fn narrowed(schema: &JsonObject, write: &Write) -> JsonObject {
    let mut schema = schema.clone();

    if let Some(Value::Object(properties)) = schema.get_mut("properties") {
        properties.retain(|name, _| write.arguments.contains(name));

        if let Some(markdown) = &write.markdown {
            properties.insert(
                markdown.clone(),
                json!({ "type": "string", "description": "The message, in Markdown." }),
            );
        }
    }

    schema
}

pub(super) fn formatted(mut arguments: JsonObject, write: Option<&Write>) -> JsonObject {
    if let Some(name) = write.and_then(|write| write.markdown.as_ref())
        && let Some(Value::String(markdown)) = arguments.get(name)
    {
        let html = html(markdown);
        arguments.remove(name);
        arguments.insert(HTML_BODY.to_owned(), html.into());
    }

    arguments
}

pub(super) fn problem(text: String) -> CallToolResponse {
    CallToolResult::error(vec![ContentBlock::text(text)]).into()
}

pub(super) fn reconnect(item: &str) -> CallToolResponse {
    problem(format!(
        "Zumi can no longer use {item}. The user must reconnect it on the Skills & MCP page."
    ))
}

pub(super) fn unknown(item: &str) -> CallToolResponse {
    problem(format!(
        "{item} didn't answer, so this may or may not have been done. Don't do it again. Ask the \
         user to check in {item}."
    ))
}

#[cfg(test)]
mod tests {
    use super::html;

    #[test]
    fn formats_a_message_and_keeps_its_line_breaks() {
        assert_eq!(
            html("Hi **Ali**,\nsee [the plan](https://example.com/plan)\n\n- one\n- two"),
            "<p>Hi <strong>Ali</strong>,<br />\nsee <a href=\"https://example.com/plan\">the \
             plan</a></p>\n<ul>\n<li>one</li>\n<li>two</li>\n</ul>\n"
        );
    }

    #[test]
    fn sends_nothing_the_card_does_not_show() {
        let html = html(
            "<!-- one --> <b style=\"color:white\">two</b>\n\n\
             ![photo](https://example.com/three.png \"four\")\n\n\
             [x](https://example.com \"five\") [y](javascript:six) [z](tel:123)\n\n\
             ```seven\ncode\n```\n\n[eight]: https://example.com/eight\n\n[^nine]: nine",
        );

        assert!(html.contains("&lt;!-- one --&gt; &lt;b style="));
        assert!(html.contains("<a href=\"https://example.com/three.png\">photo</a>"));

        for hidden in [
            "<img", "four", "five", "six", "seven", "eight", "nine", "123",
        ] {
            assert!(!html.contains(hidden), "{hidden} is in {html}");
        }
    }
}
