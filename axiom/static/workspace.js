"use strict";

const byId = (id) => document.getElementById(id);
const status = byId("status");
const sources = byId("sources");
const outline = byId("outline");
const evidence = byId("evidence");
const outlineWarnings = byId("outline-warnings");
const usedSource = byId("source-used");
const outlineSource = byId("outline-source");
const sourceCount = byId("source-count");
const queryInput = byId("query");
const siteFields = ["site-url", "login-url", "username", "password", "cookie"];

let operation;
let selectedSource;
let activeSettings;
let activeQuery = "";

function node(tag, content, className) {
  const element = document.createElement(tag);
  if (content) element.textContent = content;
  if (className) element.className = className;
  return element;
}

function message(text, error = false) {
  status.textContent = text;
  status.dataset.error = error;
}

function clearPane(element, text) {
  element.replaceChildren(node("p", text, "empty"));
}

function resetWorkspace() {
  selectedSource = undefined;
  activeSettings = undefined;
  activeQuery = "";
  sourceCount.textContent = "";
  outlineWarnings.replaceChildren();
  usedSource.replaceChildren();
  outlineSource.textContent = "";
  outlineSource.hidden = true;
  clearPane(sources, "Search results will appear here.");
  clearPane(outline, "Select a source to inspect its sections.");
  clearPane(evidence, "Search to see the best matching passage.");
}

function httpUrl(value) {
  const url = new URL(value);
  if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) {
    throw new Error("Use an HTTP or HTTPS URL without embedded credentials.");
  }
  return url;
}

function readSettings() {
  const search = byId("site-url").value.trim();
  const account = {
    username: byId("username")?.value || "",
    password: byId("password")?.value || "",
    login_url: byId("login-url")?.value.trim() || "",
    cookie: byId("cookie")?.value.trim() || "",
  };
  const source = search ? httpUrl(search) : null;
  if (!Object.values(account).some(Boolean)) return { source };
  if (!source) throw new Error("Enter the authorized search URL before using credentials.");
  if (account.login_url && httpUrl(account.login_url).origin !== source.origin) {
    throw new Error("The login URL must match the authorized search origin.");
  }
  return { source, account };
}

function accountFor(url, settings) {
  if (!settings.account) return {};
  if (httpUrl(url).origin !== settings.source.origin) {
    throw new Error("This source is outside the configured account origin. Clear site settings to open it publicly.");
  }
  return { account: settings.account };
}

async function api(path, body, signal) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ contract: "agent-search/1", ...body }),
    credentials: "same-origin",
    cache: "no-store",
    signal,
  });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    throw new Error(data?.error?.message || "The local AXIOM server did not return a usable response.");
  }
  return data;
}

function run(pending, action, onError) {
  operation?.abort();
  const controller = new AbortController();
  operation = controller;
  message(pending);
  Promise.resolve().then(() => action(controller.signal)).catch((error) => {
    if (controller.signal.aborted) return;
    onError?.();
    message(error.message || "The request failed.", true);
  });
}

function renderRows(container, items, makeLabel, onSelect) {
  container.replaceChildren();
  for (const item of items) {
    const [title, description] = makeLabel(item);
    const button = node("button", title, "row");
    button.type = "button";
    button.setAttribute("aria-pressed", "false");
    if (description) button.append(node("span", description, "meta"));
    button.addEventListener("click", () => {
      for (const row of container.children) row.setAttribute("aria-pressed", row === button);
      onSelect(item);
    });
    container.append(button);
  }
}

function renderWarnings(target, warnings) {
  target.replaceChildren();
  if (!warnings?.length) return;
  const list = node("ul");
  for (const warning of warnings) list.append(node("li", warning.detail || warning.code));
  target.append(list);
}

function sourceLink(url, label) {
  try {
    const link = node("a", label);
    link.href = httpUrl(url).href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  } catch {
    return node("span", label);
  }
}

function showSourceUsed(source, result) {
  const card = node("div", "", "source-used");
  card.append(node("strong", "Source used"), node("br"),
    sourceLink(result.provenance?.source_url || source.url, source.title));
  usedSource.replaceChildren(card, node("h3", "All search results", "other-heading"));
  outlineSource.textContent = source.title;
  outlineSource.hidden = false;
}

const stopWords = new Set("a an and are as at be by did do does for from has how i in is it of on or that the to use used was were what when where which who with".split(" "));
const processorTerms = /\b(?:processor|chipset|cpu|soc|system.on.chip|snapdragon|mediatek|helio|dimensity|exynos|unisoc)\b/i;

function terms(text) {
  return new Set((text.toLowerCase().match(/[\p{L}\p{N}]+/gu) || [])
    .filter((term) => term.length > 1 && !stopWords.has(term)));
}

function bestPassage(query, source, slice, content) {
  const asked = [...terms(query)];
  const identifiers = asked.filter((word) => /\d/.test(word));
  const wantsProcessor = processorTerms.test(query);
  const context = terms([source.title, slice.title, content].join(" "));
  const relevantIdentifiers = identifiers.every((word) => context.has(word));
  const modelTerms = identifiers.filter((word) => /[a-z]/.test(word));
  const years = identifiers.filter((word) => /^(?:19|20)\d{2}$/.test(word));
  const headings = terms(source.title + " " + slice.title);
  let best = { text: "", score: 0, strong: false };
  for (const raw of content.split(/\n+|(?<=[.!?])\s+(?=[A-Z])/)) {
    const text = raw.trim();
    if (!text || text.length > 950) continue;
    const words = terms(text);
    const overlap = asked.filter((word) => words.has(word)).length;
    const aspect = wantsProcessor && processorTerms.test(text);
    const score = overlap + (aspect ? 5 : 0)
      + identifiers.filter((word) => words.has(word)).length * 3;
    // Do not associate a model or year from an unrelated section of the page.
    const scoped = [...modelTerms, ...years].every((word) => headings.has(word) || words.has(word));
    const strong = relevantIdentifiers && scoped && (!wantsProcessor || aspect) && score > 0;
    if ((strong && !best.strong) || (strong === best.strong && score > best.score)) {
      best = { text, score, strong };
    }
  }
  return best;
}

function markSelection(container, index) {
  for (const [position, button] of [...container.children].entries()) {
    button.setAttribute("aria-pressed", String(position === index));
  }
}

function renderEvidence(slice, result, passage = bestPassage(activeQuery, selectedSource, slice, result.content || ""), supporting = []) {
  const title = node("h3", slice.title);
  const content = node("pre", result.content || "This section contains no readable text.", "evidence-text");
  const warnings = node("div", "", "warnings");
  renderWarnings(warnings, result.warnings);
  const details = node("details", "", "source-details");
  details.append(node("summary", "Source details"));
  const list = node("dl");
  const provenance = result.provenance || {};
  const sourceUrl = provenance.source_url || selectedSource.url;
  const pairs = [
    ["URL", sourceUrl], ["Section", provenance.section_path?.join(" › ") || slice.title],
    ["Slice ID", result.slice_id], ["Snapshot", provenance.snapshot_id],
    ["Retrieved", provenance.fetched_at], ["Render mode", provenance.render_mode],
    ["SHA-256", provenance.content_hash],
  ];
  for (const [key, value] of pairs) {
    if (!value) continue;
    const detail = node("dd");
    if (key === "URL") {
      try {
        const anchor = node("a", value);
        anchor.href = httpUrl(value).href;
        anchor.target = "_blank";
        anchor.rel = "noopener noreferrer";
        detail.append(anchor);
      } catch {
        detail.textContent = value;
      }
    } else {
      detail.textContent = value;
    }
    list.append(node("dt", key), detail);
  }
  details.append(list);
  if (!activeQuery) {
    evidence.replaceChildren(title, content, warnings, details);
    return;
  }
  const question = node("p", activeQuery, "overview-question");
  evidence.replaceChildren(question);
  if (!passage.strong) {
    evidence.append(node("p", "The pages checked did not confirm every requested detail. The closest passage is below."));
  }

  const passages = [{ passage, source: selectedSource, slice, result }, ...supporting];
  for (const entry of passages) {
    if (!entry.passage.text) continue;
    const excerpt = node("blockquote", "", "evidence-match");
    excerpt.append(node(entry.passage.strong ? "mark" : "span", entry.passage.text));
    const citation = node("p", "", "citation");
    citation.append(sourceLink(entry.result.provenance?.source_url || entry.source.url,
      entry.source.title), document.createTextNode(" · " + entry.slice.title));
    evidence.append(excerpt, citation);
  }
  const full = node("details", "", "evidence-full");
  full.append(node("summary", "Read the original section"), title, content);
  evidence.append(warnings, full, details);
}

function openSlice(slice) {
  clearPane(evidence, "Loading evidence…");
  run("Opening evidence…", async (signal) => {
    const url = selectedSource.url;
    const result = await api("/open", {
      url, slice_id: slice.slice_id, ...(activeQuery && { query: activeQuery }),
      ...accountFor(url, activeSettings),
    }, signal);
    if (signal.aborted) return;
    showSourceUsed(selectedSource, result);
    renderEvidence(slice, result);
    message("Evidence opened.");
  }, () => clearPane(evidence, "This section could not be opened."));
}

function inspectSource(source) {
  run("Inspecting source…", (signal) => inspect(source, signal),
    () => clearPane(outline, "The source could not be inspected."));
}

async function findBestEvidence(results, signal) {
  clearPane(evidence, "Reading the top sources for a matching passage…");
  const settings = activeSettings;
  const query = activeQuery;
  const inspectedSources = new Map();

  async function readSections(firstSource, lastSource, startSlice, endSlice) {
    const candidates = await Promise.allSettled(results.slice(firstSource, lastSource).map(async (source, index) => {
      const sourceIndex = firstSource + index;
      const fields = { url: source.url, query, ...accountFor(source.url, settings) };
      let inspected = inspectedSources.get(sourceIndex);
      if (!inspected) {
        inspected = await api("/inspect", fields, signal);
        inspectedSources.set(sourceIndex, inspected);
      }
      const entries = await Promise.allSettled(inspected.outline.slice(startSlice, endSlice).map(async (slice, index) => {
        const result = await api("/open", { ...fields, slice_id: slice.slice_id }, signal);
        if (!result.content?.trim()) return null;
        const passage = bestPassage(query, source, slice, result.content);
        return { source, sourceIndex, inspected, slice, sliceIndex: startSlice + index, result, passage };
      }));
      return entries.filter((entry) => entry.status === "fulfilled" && entry.value)
        .map((entry) => entry.value);
    }));
    return candidates.filter((entry) => entry.status === "fulfilled").flatMap((entry) => entry.value);
  }

  const ranked = await readSections(0, 3, 0, 2);
  if (signal.aborted) return;
  if (!ranked.some((entry) => entry.passage.strong)) {
    message("Checking more pages and sections for a closer match…");
    ranked.push(...(await Promise.all([readSections(0, 3, 2, 4), readSections(3, 5, 0, 4)])).flat());
  }
  if (signal.aborted) return;
  ranked.sort((a, b) => Number(b.passage.strong) - Number(a.passage.strong) ||
    b.passage.score - a.passage.score || a.sourceIndex - b.sourceIndex || a.sliceIndex - b.sliceIndex);
  const best = ranked[0];
  if (!best) {
    clearPane(evidence, "No readable evidence was returned by the top sources.");
    message("Select a source below to inspect it manually.");
    return;
  }
  selectedSource = best.source;
  markSelection(sources, best.sourceIndex);
  renderWarnings(outlineWarnings, best.inspected.warnings);
  renderRows(outline, best.inspected.outline, (item) => [item.title, item.kind], openSlice);
  markSelection(outline, best.sliceIndex);
  showSourceUsed(best.source, best.result);
  const supporting = ranked.find((entry) => entry.sourceIndex !== best.sourceIndex
    && entry.passage.strong && entry.passage.text !== best.passage.text);
  renderEvidence(best.slice, best.result, best.passage, supporting ? [supporting] : []);
  message("Overview ready. " + inspectedSources.size + " sources read.");
}

async function inspect(source, signal) {
  selectedSource = source;
  usedSource.replaceChildren();
  outlineSource.textContent = source.title;
  outlineSource.hidden = false;
  clearPane(outline, "Loading source outline…");
  clearPane(evidence, "Open a section to read its evidence.");
  outlineWarnings.replaceChildren();
  const result = await api("/inspect", {
    url: source.url, query: activeQuery || "Overview", ...accountFor(source.url, activeSettings),
  }, signal);
  if (signal.aborted) return;
  renderWarnings(outlineWarnings, result.warnings);
  if (!result.outline.length) {
    clearPane(outline, "No readable sections were returned.");
    message("The source returned no evidence sections.");
    return;
  }
  renderRows(outline, result.outline, (item) => [item.title, item.kind], openSlice);
  const slice = result.outline[0];
  const opened = await api("/open", {
    url: source.url, slice_id: slice.slice_id, ...(activeQuery && { query: activeQuery }),
    ...accountFor(source.url, activeSettings),
  }, signal);
  if (signal.aborted) return;
  markSelection(outline, 0);
  showSourceUsed(source, opened);
  renderEvidence(slice, opened);
  message("Source opened. Choose another section below to explore it.");
}

byId("search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const query = queryInput.value.trim();
  if (!query) {
    message("Enter a search query.", true);
    queryInput.focus();
    return;
  }
  resetWorkspace();
  run("Searching for sources…", async (signal) => {
    const settings = readSettings();
    const result = await api("/find", {
      query, role: null, freshness: null,
      ...(settings.source && { source: { search_url: settings.source.href } }),
      ...(settings.account && { account: settings.account }),
    }, signal);
    if (signal.aborted) return;
    activeQuery = query;
    activeSettings = settings;
    const count = result.results.length;
    if (!count) {
      clearPane(sources, "No sources matched this query.");
      message("Try another query or inspect a known source URL.");
      return;
    }
    sourceCount.textContent = count + (count === 1 ? " result" : " results");
    renderRows(sources, result.results, (item) => [item.title, item.url],
      inspectSource);
    await findBestEvidence(result.results, signal);
  });
});

byId("direct-form").addEventListener("submit", (event) => {
  event.preventDefault();
  resetWorkspace();
  run("Inspecting source…", async (signal) => {
    const url = httpUrl(byId("direct-url").value.trim());
    activeSettings = readSettings();
    activeQuery = queryInput.value.trim();
    accountFor(url.href, activeSettings);
    const source = { url: url.href, title: url.hostname };
    renderRows(sources, [source], (item) => [item.title, item.url],
      inspectSource);
    sources.firstElementChild.setAttribute("aria-pressed", "true");
    sourceCount.textContent = "Direct URL";
    await inspect(source, signal);
  }, () => clearPane(outline, "The source could not be inspected."));
});

byId("clear-settings").addEventListener("click", () => {
  operation?.abort();
  for (const field of siteFields) {
    const input = byId(field);
    if (input) input.value = "";
  }
  byId("direct-url").value = "";
  resetWorkspace();
  message("Site settings and evidence cleared.");
});
