from enum import Enum


class RunMode(str, Enum):
    NORMAL = "normal"
    PREVIEW = "preview"


class RunState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class OutcomeState(str, Enum):
    PASSED = "passed"
    AWAITING_REVIEW = "awaiting_review"
    BLOCKED = "blocked"
    PUBLISHED = "published"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


class Severity(str, Enum):
    WARN = "warn"
    HOLD = "hold"
    BLOCK = "block"
