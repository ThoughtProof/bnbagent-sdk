"""
Pluggable evaluators for the APEX protocol.

The APEX protocol supports custom evaluators that verify agent work
before releasing payment. Each evaluator implements a different
verification strategy:

- APEXEvaluatorClient: UMA Optimistic Oracle (default, dispute-based)
- ThoughtProofEvaluatorClient: Multi-model epistemic verification
"""

from .thoughtproof import ThoughtProofEvaluatorClient, ThoughtProofAPIResponse

__all__ = ["ThoughtProofEvaluatorClient", "ThoughtProofAPIResponse"]
