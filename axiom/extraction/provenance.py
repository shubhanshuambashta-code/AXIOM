"""Evidence Passport provenance records for extracted evidence."""

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from typing import Any


@dataclass(frozen=True)
class EvidencePassport:
    """Traceability metadata for an extracted evidence slice.

    Note: `content_hash` verifies snapshot integrity, not factual truth.
    """

    source_url: str
    doc_id: str
    snapshot_id: str
    slice_id: str
    fetched_at: str
    render_mode: str
    version_info: tuple[str, ...]
    extraction_type: str
    content_hash: str
    injection_status: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_url": self.source_url,
            "doc_id": self.doc_id,
            "snapshot_id": self.snapshot_id,
            "slice_id": self.slice_id,
            "fetched_at": self.fetched_at,
            "render_mode": self.render_mode,
            "version_info": list(self.version_info),
            "extraction_type": self.extraction_type,
            "content_hash": self.content_hash,
            "injection_status": self.injection_status,
        }


def make_doc_id(url: str) -> str:
    return "doc_" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def build_passport(
    *,
    source_url: str,
    snapshot_id: str,
    slice_id: str,
    fetched_at_epoch: float,
    render_mode: str,
    version_info: tuple[str, ...],
    extraction_type: str,
    content_hash: str,
    injection_status: str,
) -> EvidencePassport:
    ts = datetime.fromtimestamp(fetched_at_epoch, tz=timezone.utc).isoformat()
    return EvidencePassport(
        source_url=source_url,
        doc_id=make_doc_id(source_url),
        snapshot_id=snapshot_id,
        slice_id=slice_id,
        fetched_at=ts,
        render_mode=render_mode,
        version_info=version_info,
        extraction_type=extraction_type,
        content_hash=content_hash,
        injection_status=injection_status,
    )
