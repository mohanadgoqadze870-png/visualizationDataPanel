from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class SourceMeta:
    source: str
    fetched_at: datetime
    endpoint: str
    license_note: str
    stale: bool = False
