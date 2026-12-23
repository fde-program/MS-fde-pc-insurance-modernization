from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class ModelRequest:
    feature: str
    prompt_version: str
    input_text: str
    max_output_units: int = 300
    metadata: dict[str, str] = field(default_factory=dict)
    # System-level instructions, kept apart from the (untrusted) input text.
    instructions: str = ""


@dataclass(frozen=True, slots=True)
class ModelResult:
    provider: str
    model: str
    output_text: str
    input_units: int
    output_units: int
    estimated_cost_usd: float
    fallback_used: bool
    citations: tuple[str, ...] = ()
    # Named reason when fallback_used is True (for example "timeout"); empty otherwise.
    fallback_reason: str = ""
    # Input and output tokens exactly as the provider reported them. None means not (validly)
    # reported, which 0 in the fields above cannot say. Set by the Week 3 gateway only.
    reported_units: tuple[int | None, int | None] = (None, None)


class ModelGateway(Protocol):
    def complete(self, request: ModelRequest) -> ModelResult: ...


@dataclass(frozen=True, slots=True)
class EmbeddingResult:
    """One embedding call's outcome. A fallback has an empty vector and a named reason."""

    provider: str
    model: str
    vector: tuple[float, ...]
    input_units: int
    fallback_used: bool
    fallback_reason: str = ""


class Embedder(Protocol):
    """Turns already-sanitized text into a vector (Week 2 policy wording search).

    Every implementation must refuse text that fails the shared privacy check and must
    never raise to the caller: failures come back as a fallback result.
    """

    model_id: str
    dimensions: int
    normalize: bool

    def embed(self, text: str) -> EmbeddingResult: ...


@dataclass(frozen=True, slots=True)
class RetrievalHit:
    evidence_number: str
    title: str
    excerpt: str
    score: float


class EvidenceRetriever(Protocol):
    def search(self, claim_number: str, query: str, *, limit: int = 5) -> list[RetrievalHit]: ...


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    permission: str


class WorkflowCheckpointStore(Protocol):
    """Checkpoint store for long-running claim workflows; no orchestration runtime is wired in."""

    def save(self, run_id: str, state: dict[str, Any]) -> None: ...

    def load(self, run_id: str) -> dict[str, Any] | None: ...
