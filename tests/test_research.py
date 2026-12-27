import asyncio

from axiom.research import check_coverage, research


def test_research_retries_and_separates_requested_year_from_actual_launch_year():
    product = "https://example.org/specs"
    announcement = "https://example.org/launch"
    searches = []
    deeper_started = asyncio.Event()
    query = "Which processor was used in the Oppo A5X in 2017?"

    async def post(route, **fields):
        if route == "/find":
            searches.append(fields["query"])
            if len(searches) > 1:
                await asyncio.wait_for(deeper_started.wait(), timeout=1)
            return {"results": [{"url": product, "title": "OPPO A5X 5G specifications"}]
                    if len(searches) == 1 else [{"url": announcement, "title": "OPPO A5X 5G launch"}]}
        if route == "/inspect":
            return {"outline": [{"title": "Overview", "slice_id": "intro"},
                                {"title": "Controls", "slice_id": "features"},
                                {"title": "Chipset", "slice_id": "processor"}]}
        if fields["url"] == product and fields["slice_id"] == "processor":
            deeper_started.set()
        quotes = {
            (product, "processor"): "The MediaTek Dimensity 6300 chipset powers the device.",
            (announcement, "intro"): "The device was launched on 23 May 2025.",
        }
        return {"slice_id": fields["slice_id"],
                "content": quotes.get((fields["url"], fields["slice_id"]), "Product information.")}

    result = asyncio.run(research(query, None, post))
    assert len(searches) == 2 and "2017" not in searches[1]
    assert result["coverage"] == {"matched": ["a5x", "processor"], "unverified": ["2017"],
                                  "other_launch_years": ["2025"]}
    cited = {q["slice_id"] for source in result["evidence"] for q in source["passages"]}
    assert cited == {"intro", "processor"}


def test_coverage_flags_conflicting_chips_only_for_same_variant():
    def source(variant, processor):
        return {"title": f"OPPO A5X {variant} specifications",
                "passages": [{"section": "Chipset", "quote": processor}]}

    a = source("5G", "MediaTek Dimensity 6300 processor.")
    b = source("4G", "Snapdragon 6s 4G Gen 1 processor.")
    c = source("5G", "MediaTek Dimensity 7300 processor.")
    query = "Which processor does the OPPO A5X use?"
    assert "different_processor_claims_for" not in check_coverage(query, [a, b])
    assert check_coverage(query, [a, b, c])["different_processor_claims_for"] == ["5g"]


def test_official_oppo_launch_keeps_citations_without_repeating_a_wrong_year_search():
    spec = "https://www.oppo.com/en/smartphones/series-a/a5x/specs/"
    press = "https://www.oppo.com/in/newsroom/press/launch/"
    calls = []

    async def post(route, **fields):
        calls.append(route)
        if route == "/find":
            return {"results": [{"url": spec, "title": "OPPO A5X specifications"},
                                {"url": press, "title": "OPPO A5X launch"}]}
        if route == "/inspect":
            return {"outline": [{"title": "Device", "slice_id": "details"}]}
        quote = ("Snapdragon 6s 4G Gen 1 processor." if fields["url"] == spec
                 else "OPPO launched the A5X on 23 May 2025.")
        return {"slice_id": "details", "content": quote}

    result = asyncio.run(research("Which processor was used in the OPPO A5X in 2017?", None, post))
    assert calls.count("/find") == 1
    assert {row["url"] for row in result["evidence"]} == {spec, press}
    assert result["coverage"]["unverified"] == ["2017"]
    assert result["coverage"]["other_launch_years"] == ["2025"]


def test_sqlite_checks_embedding_evidence_instead_of_background():
    from axiom.extraction.compact_evidence import select_quotes

    query = "How does SQLite work as an embedded database?"
    packet = {"section": "Embedding", "slice_id": "test", "content":
              "SQLite is used on phones and in browsers. "
              "The library runs within the same process as the application. "
              "There is no separate server process."}
    quotes = select_quotes(query, [packet])
    assert len(quotes) == 2
    assert all("phones" not in item["quote"] for item in quotes)
    result = check_coverage(query, [{"title": "SQLite", "passages": quotes}])
    assert result == {"matched": ["in-process", "no separate server"], "unverified": ["direct file access"]}
