"""Pluggable Execution Adapter Layer (`execution/`)."""

from execution.manual_adapter import ManualExecutionAdapter
from execution.paper_adapter import PaperExecutionAdapter
from execution.miniqmt_adapter import MiniQMTExecutionAdapter

__all__ = ["ManualExecutionAdapter", "PaperExecutionAdapter", "MiniQMTExecutionAdapter"]
