"""Core data model and shared infrastructure."""

from . import aggregates as aggregates  # registers built-in aggregates
from .context import CancelToken, Metrics, RunContext
from .errors import (
    CatalogError,
    ColumnNotFoundError,
    ConfigError,
    ConnectorError,
    CycleError,
    ExpressionError,
    NotFoundError,
    PipelineError,
    PipewrightError,
    PluginError,
    QueryError,
    SchedulerError,
    SchemaError,
    StepFailed,
    TransformError,
    TypeCoercionError,
    ValidationFailed,
)
from .events import Event, EventBus
from .interfaces import Configurable, MultiInputTransform, Sink, Source, Transform, WriteResult
from .registry import AGGREGATES, FUNCTIONS, RENDERERS, RULES, SINKS, SOURCES, TRANSFORMS, Registry
from .schema import Field, Schema
from .table import Row, Table
from .types import DataType, coerce, common_supertype, infer_type, is_null, type_of

__all__ = [
    "AGGREGATES",
    "CancelToken",
    "CatalogError",
    "ColumnNotFoundError",
    "ConfigError",
    "Configurable",
    "ConnectorError",
    "CycleError",
    "DataType",
    "Event",
    "EventBus",
    "ExpressionError",
    "FUNCTIONS",
    "Field",
    "Metrics",
    "MultiInputTransform",
    "NotFoundError",
    "PipelineError",
    "PipewrightError",
    "PluginError",
    "QueryError",
    "RENDERERS",
    "RULES",
    "Registry",
    "Row",
    "RunContext",
    "SINKS",
    "SOURCES",
    "SchedulerError",
    "Schema",
    "SchemaError",
    "Sink",
    "Source",
    "StepFailed",
    "TRANSFORMS",
    "Table",
    "Transform",
    "TransformError",
    "TypeCoercionError",
    "ValidationFailed",
    "WriteResult",
    "coerce",
    "common_supertype",
    "infer_type",
    "is_null",
    "type_of",
]
