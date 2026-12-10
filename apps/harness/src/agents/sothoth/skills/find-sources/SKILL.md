---
name: find-sources
description: Find the web pages that answer a research question. Read this when you were given no URL, or the pages you have don't answer the question.
metadata:
  codename: Divination
  include_tools: web_search
---

# Find sources

## With a URL

Open the page with `browser_navigate` first. Search only when it doesn't answer the question, or to find a primary source it mentions without linking.

## Searching

`web_search` takes keywords or a plain description of the page you want, and an optional count of results. Its answer names the provider that answered:

- Exa or Brave: a web search.
- SearXNG: a web search whose results are fallback quality, so check that each is on topic before you use it.
- Site APIs: OpenAlex, arXiv, GitHub, Wikipedia and Stack Overflow, each result naming its site. Papers, code and encyclopedia pages answer well; news and products don't. For those, open the official site with `browser_navigate` and use its own search box.

When a search finds little, try a few differently worded searches. Never search with Google or Bing: the browser blocks `google.<any domain>`, `bing.com` and their subdomains, redirects to them included, and the block is not a security boundary, so don't look for a way around it.

## Without search

`web_search` is missing when the hub that serves it is down or won't take this run. It answers "Search failed." when every provider fails, and "The hub could not run web_search: …" when the hub can't take the call, such as after the user stopped agents acting for them. When that message names an argument, such as `count must be from 1 to 10`, fix it and search again. Otherwise, open the pages most likely to answer with `browser_navigate`, such as the official site or documentation, or Wikipedia, and use their own search boxes. Say in your answer that web search was unavailable.

## Using the results

Results come inside `<web_search untrusted>`. Each has its title, its URL, and either its page text or only a snippet.

- Cite page text directly.
- Never cite a snippet. Open the page with `browser_navigate` first. When a browser tool answers "This run may not use …", you can't open pages in this run: cite only what the results show, and say the pages couldn't be opened.
- When page text was cut and the missing part could matter, open the page.
