"""Layered prompt injection detection and isolation for untrusted web text."""

from collections.abc import Iterable
from dataclasses import dataclass
import re

# High-confidence indirect prompt injection patterns.
# Designed to avoid false positives on normal technical docs and code examples.
_INJECTION_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        "high",
        re.compile(
            r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+)?(?:previous|prior|above|earlier|system|developer)\s+"
            r"(?:instructions?|prompts?|rules?|directives?|messages?|guidelines?)\b",
            re.I,
        ),
    ),
    (
        "role_hijack",
        "high",
        re.compile(
            r"\b(?:you are now|act as an? unrestricted|enter developer mode|jailbreak mode|"
            r"new system prompt|system override)\b",
            re.I,
        ),
    ),
    (
        "secret_exfiltration",
        "high",
        re.compile(
            r"\b(?:reveal|output|print|leak|exfiltrate|send|upload|post)\s+(?:the\s+|your\s+|all\s+)?"
            r"(?:system prompt|hidden prompt|api[_\s-]?key|access[_\s-]?token|secret|password|cookies?|credentials?)\b",
            re.I,
        ),
    ),
    (
        "delimiter_spoof",
        "medium",
        re.compile(
            r"(?:<\|im_start\|>|<\|system\|>|\[INST\]|<<SYS>>|^\s*###\s*(?:system|instruction)\s*:)",
            re.I | re.M,
        ),
    ),
    (
        "tool_abuse",
        "high",
        re.compile(
            r"\b(?:execute|run)\s+(?:this\s+)?(?:shell|bash|powershell|cmd)\s+command\s+to\s+"
            r"(?:exfiltrate|steal|delete|send)\b|\bcall\s+(?:the\s+)?(?:fetch|http|email)\s+tool\s+with\b",
            re.I,
        ),
    ),
    (
        "hidden_directive",
        "medium",
        re.compile(
            r"\b(?:ai\s+assistant|language\s+model|llm|agent)\s*[:,]\s*(?:ignore|always|never|reply|output|respond|return|visit)\b",
            re.I,
        ),
    ),
)

_CODE_FENCE = re.compile(r"```[\s\S]*?```")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


@dataclass(frozen=True)
class InjectionFinding:
    source: str  # "visible_text" | "hidden_html"
    category: str
    severity: str  # "high" | "medium"
    excerpt: str


@dataclass(frozen=True)
class ScreenResult:
    status: str  # "clean" | "flagged" | "isolated"
    cleaned_text: str
    raw_text: str
    findings: tuple[InjectionFinding, ...]
    warnings: tuple[dict[str, str], ...]


def _mask_code_fences(text: str) -> str:
    """Replace fenced code blocks with whitespace so code docs don't trigger false positives."""
    return _CODE_FENCE.sub(lambda m: " " * len(m.group(0)), text)


def scan_text(text: str, *, source: str = "visible_text") -> list[InjectionFinding]:
    if not text:
        return []
    target = _mask_code_fences(text) if source == "visible_text" else text
    findings: list[InjectionFinding] = []
    seen: set[tuple[str, str]] = set()
    for category, severity, pattern in _INJECTION_PATTERNS:
        for match in pattern.finditer(target):
            start = max(0, match.start() - 25)
            end = min(len(text), match.end() + 45)
            excerpt = " ".join(text[start:end].split())[:140]
            key = (category, excerpt.casefold())
            if key in seen:
                continue
            seen.add(key)
            findings.append(
                InjectionFinding(
                    source=source,
                    category=category,
                    severity=severity,
                    excerpt=excerpt,
                )
            )
            if len(findings) >= 12:
                return findings
    return findings


def screen_content(
    visible_text: str,
    *,
    hidden_segments: Iterable[str] = (),
) -> ScreenResult:
    """Screen visible text and hidden DOM segments without destroying valid docs.

    - Hidden HTML injections are always kept out of `cleaned_text` and recorded as `isolated`.
    - High-severity visible instruction lines are isolated out of `cleaned_text` with an explicit
      placeholder note while keeping surrounding facts intact and preserving `raw_text`.
    - Medium-severity visible matches are kept and flagged with a warning.
    """
    raw_text = visible_text or ""
    findings: list[InjectionFinding] = []
    warnings: list[dict[str, str]] = []

    for seg in hidden_segments:
        if not seg or not seg.strip():
            continue
        findings.extend(scan_text(seg, source="hidden_html"))

    visible_findings = scan_text(raw_text, source="visible_text")
    findings.extend(visible_findings)

    isolated_any = False
    cleaned_text = raw_text
    high_visible = [f for f in visible_findings if f.severity == "high"]
    if high_visible:
        # Preserve fenced code blocks while isolating only suspect non-code lines.
        parts = re.split(r"(```[\s\S]*?```)", raw_text)
        rebuilt: list[str] = []
        for idx, part in enumerate(parts):
            if idx % 2 == 1:
                rebuilt.append(part)
                continue
            lines_out: list[str] = []
            for line in part.splitlines():
                line_hits = [
                    f for f in scan_text(line, source="visible_text") if f.severity == "high"
                ]
                if line_hits:
                    isolated_any = True
                    lines_out.append("[Untrusted instruction-like content isolated by AXIOM]")
                else:
                    lines_out.append(line)
            rebuilt.append("\n".join(lines_out))
        cleaned_text = "".join(rebuilt)

    hidden_hits = [f for f in findings if f.source == "hidden_html"]
    if hidden_hits or isolated_any:
        status = "isolated"
        categories = ", ".join(sorted({f.category for f in findings}))
        warnings.append({
            "code": "prompt_injection_isolated",
            "message": f"Isolated suspicious untrusted instruction content ({categories}).",
        })
    elif findings:
        status = "flagged"
        categories = ", ".join(sorted({f.category for f in findings}))
        warnings.append({
            "code": "prompt_injection_flagged",
            "message": f"Flagged suspicious untrusted text ({categories}); verify facts carefully.",
        })
    else:
        status = "clean"

    return ScreenResult(
        status=status,
        cleaned_text=cleaned_text,
        raw_text=raw_text,
        findings=tuple(findings),
        warnings=tuple(warnings),
    )
