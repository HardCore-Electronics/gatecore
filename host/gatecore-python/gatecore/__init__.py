"""GateCore Python SDK (alpha). GC01 v0.3 over USB CDC-ACM."""
from .client import GateCore, GateCoreError

__all__ = ["GateCore", "GateCoreError"]
__version__ = "0.1.0a0"
