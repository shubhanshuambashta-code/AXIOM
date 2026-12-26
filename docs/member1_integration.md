# Member 2 integration

Register `axiom.api.find.create_find_blueprint(discovery)` on the Flask app. The blueprint accepts the official `agent-search/1` request and emits the official response. It has no dependency on the app factory, rendering, extraction or snapshot implementation.

Implement the callable `Discovery(query, *, search_url, account, deadline)` defined in `axiom.discovery`. The deadline is an absolute monotonic timestamp. The callable returns at most 60 normalized `Candidate` objects. Search URL and account are request-local. The shared fetcher must use the exact supplied search target, discover how the site accepts queries, validate destinations and redirects, scope credentials to the authorized site, and honor the deadline. Account data must stay out of logs, cache keys and ranking text. Use an opaque access scope if caching authenticated results.

A candidate contains its URL, title, snippet, headings, confirmed publication date, optional versions and optional links. The publication date excludes crawl timestamps. Keep outgoing links as data for later use. Member 2 owns snapshots and slice identifiers. Member 1 can rank metadata before the full page is available.

Discovery should return an empty iterable when no sources match. A blocked search may raise `DiscoveryBlocked`. Transport errors and timeouts degrade to an empty result when no other provider can run. The callable must bound its own network work, including DNS, redirects and rendering. Treat document and search result text as untrusted data throughout.

The published contract specifies the optional search URL. The generated search interface's wire format still needs an authorized sample. The local contract tests use a discovery double for that interface.
