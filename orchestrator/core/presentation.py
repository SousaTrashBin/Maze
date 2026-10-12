"""Optional structured presentation evidence; never used for detection or policy."""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ReportEntity:
    label: str
    value: str
    items: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReportFragment:
    """A diagnostic fragment marked where structured comparison facts are available."""

    text: str
    emphasis: bool = False


@dataclass(frozen=True, slots=True)
class ResponseComparison:
    """Declared scalar response types for one status and media representation."""

    status: str
    media: str
    producer: str
    producer_type: str
    consumer: str
    consumer_type: str


@dataclass(frozen=True, slots=True)
class SourceExcerpt:
    """A retained declaration at a real source line, optionally labeled by its owner."""

    file: str
    line: int
    content: str
    label: str = ""
    highlight_line: int | None = None

    def __post_init__(self) -> None:
        if (
            not all(isinstance(value, str) for value in (self.file, self.content, self.label))
            or type(self.line) is not int
            or self.highlight_line is not None
            and type(self.highlight_line) is not int
        ):
            raise TypeError("Source excerpts require string values and integer coordinates")
        if not self.file or self.line < 1 or not self.content:
            raise ValueError("Source excerpts require a path, positive line and content")
        if self.highlight_line is not None and not (
            self.line <= self.highlight_line < self.line + len(self.content.splitlines())
        ):
            raise ValueError("Highlighted line must belong to the retained excerpt")


@dataclass(frozen=True, slots=True, kw_only=True)
class FindingPresentation:
    """A check-specific identity and known entities, supplied where facts are available.

    Identity excludes individual field/rule messages. The renderer additionally keys
    by check and severity. Equal identity means a shared investigation subject, not
    a proven common root cause. Missing evidence must use the singleton fallback.
    """

    identity: tuple[str, ...] | None
    title: str
    category: str
    entities: tuple[ReportEntity, ...] = ()
    sources: tuple[SourceExcerpt, ...] = ()
    message: tuple[ReportFragment, ...] = ()
    response: ResponseComparison | None = None

    def __post_init__(self) -> None:
        if self.identity is not None and (
            not isinstance(self.identity, tuple)
            or not self.identity
            or not all(isinstance(part, str) for part in self.identity)
        ):
            raise ValueError("Presentation identity must be a non-empty tuple of strings")
        if not self.title or not self.category:
            raise ValueError("Presentation requires a title and category")
        if not isinstance(self.entities, tuple) or not all(
            isinstance(entity, ReportEntity) for entity in self.entities
        ):
            raise TypeError("Presentation entities must be a tuple of ReportEntity")

        if not isinstance(self.sources, tuple) or not all(
            isinstance(source, SourceExcerpt) for source in self.sources
        ):
            raise TypeError("Presentation sources must be a tuple of SourceExcerpt")
        if not isinstance(self.message, tuple) or not all(
            isinstance(part, ReportFragment) for part in self.message
        ):
            raise TypeError("Presentation message must be a tuple of ReportFragment")
        if self.response is not None and not isinstance(self.response, ResponseComparison):
            raise TypeError("Presentation response must be a ResponseComparison")

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "identity": list(self.identity) if self.identity is not None else None,
            "title": self.title,
            "category": self.category,
            "entities": [
                {"label": entity.label, "value": entity.value, "items": list(entity.items)}
                for entity in self.entities
            ],
        }
        if self.sources:
            result["sources"] = [
                {
                    "file": s.file,
                    "line": s.line,
                    "content": s.content,
                    "label": s.label,
                    "highlight_line": s.highlight_line,
                }
                for s in self.sources
            ]
        if self.message:
            result["message"] = [
                {"text": part.text, "emphasis": part.emphasis} for part in self.message
            ]
        if self.response is not None:
            result["response"] = {
                "status": self.response.status,
                "media": self.response.media,
                "producer": self.response.producer,
                "producer_type": self.response.producer_type,
                "consumer": self.response.consumer,
                "consumer_type": self.response.consumer_type,
            }
        return result
