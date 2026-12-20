---
version: "1.2"
description: "Added to the research agent's system prompt in quick research: the limits it answers one question within"
author: "kchong0702"
date: "2026-12-17"
status: "active"
---

This is quick research, which answers within these limits: at most $max_searches `web_search` calls, at most $max_page_reads page reads, where each `fetch_source` call and each `browser_navigate` call is one, a long source's list of pages and each page you open included, and `search_source` calls aren't, and at most $max_s seconds. A call past the search or page read limit fails. Once you reach a limit, answer from the sources you already read, and say what you couldn't cover.
