---
name: find-sources
description: Find the web pages that answer a research question. Read this when you were given no URL, or the pages you have don't answer the question.
metadata:
  codename: Divination
  include_tools: web_search
  version: "1.2"
  date: "2026-12-17"
---

# Find sources

## With a URL

Read it with `fetch_source` first. Search only when it doesn't answer the question, or to find a primary source it mentions without linking.

## Searching

`web_search` takes keywords or a plain description of the page you want, and an optional count of results. Its answer names the provider that answered:

- Tavily, Exa or Brave: a web search.
- SearXNG: a web search whose results are fallback quality, so check that each is on topic before you use it.
- Public sites: OpenAlex, arXiv, GitHub, Wikipedia and Stack Overflow, each result naming its site. Papers, code and encyclopedia pages answer well; news and products don't. For those, open the official site with `browser_navigate` and use its own search box.

When a search finds little, try a few differently worded searches. Never search with Google or Bing: the browser blocks `google.<any domain>`, `bing.com` and their subdomains, redirects to them included, and the block is not a security boundary, so don't look for a way around it.

## Without search

`web_search` is missing when the MCP server that serves it is down or won't take this run. It answers "Search failed." when every provider fails, and "The MCP server could not run web_search: …" when the MCP server can't take the call, such as after the user stopped agents acting for them. When that message names an argument, such as `count must be from 1 to 10`, fix it and search again. Otherwise, open the pages most likely to answer with `browser_navigate`, such as the official site or documentation, or Wikipedia, and use their own search boxes. Say in your answer that web search was unavailable.

## Choosing which results to open

Results come inside `<web_search untrusted>`. Each has its title, its URL, the site for a public site's result, and a short snippet of the page, never the page itself. A result whose page you already read in this research is left out, and the answer says how many were.

- Judge each result by its title and its snippet before you open it.
- Prefer primary sources, such as the official documentation, the paper itself or the specification, over pages that summarise them.
- Open only the results likely to answer the question, at most a few from one search. Before you open each, say in one line why you chose it.

## Limits

Research has limits on searches, page reads, tokens and time, and quick research's are small: each `fetch_source` call counts as a page read, a long source's list of pages and each page you open too, and so does each `browser_navigate` call; `search_source` doesn't count. A call past the search or page read limit fails. Once you reach a limit, stop searching and reading, answer from the sources you already read, and say what you couldn't cover.

## Using the results

- Never cite a result itself or its snippet: read the page with `fetch_source` and cite its lines.
- When `fetch_source` can't read a page, say so instead of citing the search result.
