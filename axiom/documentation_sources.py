"""Route architecture questions to verified official documentation pages."""

from axiom.discovery import Candidate
from axiom.extraction.evidence_extractor import sqlite_embedding_query


class SQLiteDocumentation:
    """Offer the SQLite project's primary documentation for embedding questions."""

    matches = staticmethod(sqlite_embedding_query)

    def __call__(self, query, *, search_url, account, deadline):
        if search_url is not None or account is not None or not self.matches(query):
            return ()
        return (
            Candidate("https://www.sqlite.org/about.html", "About SQLite: embedded database",
                      headings=("SQLite in-process library", "SQLite embedded database files"),
                      source_kind="official_docs"),
            Candidate("https://www.sqlite.org/serverless.html", "SQLite Is Serverless",
                      headings=("SQLite embedded database", "Application process and database files"),
                      source_kind="official_docs"),
            Candidate("https://www.sqlite.org/arch.html", "Architecture of SQLite",
                      headings=("SQLite library internals", "SQL bytecode and database architecture"),
                      source_kind="official_docs"),
        )
