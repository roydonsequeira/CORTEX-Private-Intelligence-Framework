"""Base abstractions for the Quietpost tool system."""

from abc import ABC, abstractmethod
from typing import Any, ClassVar

from pydantic import BaseModel


class ToolSchema(BaseModel):
    """JSON Schema descriptor for a tool, used by the model to select and call tools."""

    name: str
    description: str
    parameters: dict[str, Any]


class ToolResult(BaseModel):
    """Outcome of executing a tool, success or failure.

    ``outside`` says that the output or the error can hold text from a file, a page, a
    document or anything else that someone else wrote. The model that has tools isn't
    shown such a result (see models/origin.py). It is True unless the tool says
    otherwise, so a plugin that doesn't know the field is treated with care.

    ``about`` is what that model may be told about the output all the same, in the tool's own
    words: which files it is from, for example.
    """

    tool_name: str
    success: bool
    output: str
    error: str | None = None
    execution_time_ms: float
    outside: bool = True
    about: str = ""


class BaseTool(ABC):
    """Abstract base class for all Quietpost tools, built-in and plugin."""

    schema: ClassVar[ToolSchema]

    @abstractmethod
    async def execute(self, **kwargs: object) -> ToolResult:
        """Execute the tool with the provided arguments."""
        ...

    def to_ollama_format(self) -> dict[str, Any]:
        """Convert this tool's schema to the Ollama tool-call dict format."""
        return {
            "type": "function",
            "function": {
                "name": self.schema.name,
                "description": self.schema.description,
                "parameters": self.schema.parameters,
            },
        }
