use comrak::{
    Arena, Options, format_html,
    nodes::{NodeLink, NodeValue},
    parse_document,
};

fn is_shown(url: &str) -> bool {
    let url = url.to_ascii_lowercase();

    ["https://", "http://", "mailto:"]
        .iter()
        .any(|scheme| url.starts_with(scheme))
}

pub(super) fn html(markdown: &str) -> String {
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
