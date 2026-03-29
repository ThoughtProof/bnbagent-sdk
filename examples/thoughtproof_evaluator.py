"""
Example: Using ThoughtProof as an APEX job evaluator.

ThoughtProof provides multi-model epistemic verification for AI agent outputs.
Instead of UMA Optimistic Oracle disputes, ThoughtProof uses adversarial
consensus (Grok + Gemini + DeepSeek + Sonnet) to verify reasoning quality
before releasing payment.

Setup:
    pip install bnbagent-sdk eth-account requests

    export BSC_RPC_URL="https://bsc-testnet.bnbchain.org"
    export PRIVATE_KEY="0x..."
    export THOUGHTPROOF_EVALUATOR="0x..."

Usage:
    python examples/thoughtproof_evaluator.py
"""

import logging
import os
import sys

from web3 import Web3

from bnbagent.apex.evaluators.thoughtproof import (
    ThoughtProofEvaluatorClient,
    FailureCost,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
logger = logging.getLogger(__name__)


def main():
    rpc_url = os.environ.get("BSC_RPC_URL", "https://bsc-testnet.bnbchain.org")
    private_key = os.environ.get("PRIVATE_KEY")
    evaluator_addr = os.environ.get("THOUGHTPROOF_EVALUATOR")

    if not private_key or not evaluator_addr:
        print("Set PRIVATE_KEY and THOUGHTPROOF_EVALUATOR env vars")
        sys.exit(1)

    w3 = Web3(Web3.HTTPProvider(rpc_url))
    assert w3.is_connected(), f"Cannot connect to {rpc_url}"

    # Initialize the ThoughtProof evaluator (same pattern as APEXEvaluatorClient)
    evaluator = ThoughtProofEvaluatorClient(
        web3=w3,
        contract_address=evaluator_addr,
        private_key=private_key,
    )

    # Check contract status
    stats = evaluator.get_stats()
    threshold = evaluator.get_default_threshold()
    logger.info(f"Contract: threshold={threshold}, stats={stats}")

    # ── Example 1: Full pipeline (API → sign → submit) ──
    job_contract = "0x3464e64dD53bC093c53050cE5114062765e9F1b6"
    job_id = 1

    result = evaluator.verify_and_submit(
        job_contract=job_contract,
        job_id=job_id,
        claim=(
            "The agent analyzed BTC/USDT and recommends a long position at $67,500 "
            "based on the 200-day MA crossover and increasing volume. Historical "
            "backtesting shows 73% win rate for this pattern since 2020."
        ),
        speed="standard",        # $0.02 per verification
        domain="financial",
        two_phase=True,          # Store first, finalize separately
    )

    logger.info(f"Verification: confidence={result['confidence']:.3f} passed={result['passed']}")

    # Finalize (triggers complete/reject on the job contract)
    if result["passed"]:
        fin = evaluator.finalize(job_contract, job_id)
        logger.info(f"Finalized: tx={fin.get('transactionHash')}")

    # ── Example 2: Query verification status ──
    info = evaluator.get_verification(job_contract, job_id)
    logger.info(
        f"On-chain: confidence={info.confidence} passed={info.passed} "
        f"finalized={info.finalized} job_call_succeeded={info.job_call_succeeded}"
    )

    # ── Example 3: Set per-contract threshold ──
    # High-risk contracts get stricter verification
    evaluator.set_contract_tier(job_contract, FailureCost.HIGH)  # threshold 800
    effective = evaluator.get_effective_threshold(job_contract)
    logger.info(f"Effective threshold for {job_contract}: {effective}")


if __name__ == "__main__":
    main()
