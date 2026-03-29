"""
ThoughtProof Evaluator — multi-model epistemic verification for APEX jobs.

Verifies agent reasoning quality before settlement using adversarial
multi-model consensus (Grok + Gemini + DeepSeek + Sonnet pipeline).

Architecture:
    1. Agent submits work on ERC-8183 job
    2. ThoughtProof API runs multi-model verification off-chain
    3. Signed attestation submitted on-chain
    4. Job completes or rejects based on confidence score

Two-phase settlement:
    - storeVerification(): Store result on-chain (no job contract call)
    - finalize(): Call complete/reject on job contract (permissionless)

Usage:
    from bnbagent.apex.evaluators.thoughtproof import ThoughtProofEvaluatorClient

    evaluator = ThoughtProofEvaluatorClient(
        web3=w3,
        contract_address="0x...",
        private_key="0x...",
        verifier_signer_key="0x...",
    )

    # Full pipeline: API → sign → submit on-chain
    result = evaluator.verify_and_submit(
        job_contract="0x...",
        job_id=42,
        claim="Agent claims the analysis is correct because...",
    )

See: https://github.com/ThoughtProof/erc8183-evaluator
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import requests
from eth_account import Account
from eth_account.messages import encode_defunct
from web3 import Web3
from web3.contract import Contract

from ...core.contract_mixin import ContractClientMixin

if TYPE_CHECKING:
    from ...wallets.wallet_provider import WalletProvider

logger = logging.getLogger(__name__)

# ────────────────────────────────────────────
# ABI — matches ThoughtProofEvaluator.sol v1.3.0
# ────────────────────────────────────────────

THOUGHTPROOF_EVALUATOR_ABI = [
    # Write
    {
        "type": "function", "name": "submitVerification", "stateMutability": "nonpayable",
        "inputs": [
            {"name": "jobContract", "type": "address"},
            {"name": "jobId", "type": "uint256"},
            {"name": "confidence", "type": "uint256"},
            {"name": "verifierCount", "type": "uint256"},
            {"name": "epistemicBlockHash", "type": "bytes32"},
            {"name": "signature", "type": "bytes"},
        ], "outputs": [],
    },
    {
        "type": "function", "name": "storeVerification", "stateMutability": "nonpayable",
        "inputs": [
            {"name": "jobContract", "type": "address"},
            {"name": "jobId", "type": "uint256"},
            {"name": "confidence", "type": "uint256"},
            {"name": "verifierCount", "type": "uint256"},
            {"name": "epistemicBlockHash", "type": "bytes32"},
            {"name": "signature", "type": "bytes"},
        ], "outputs": [],
    },
    {
        "type": "function", "name": "finalize", "stateMutability": "nonpayable",
        "inputs": [
            {"name": "jobContract", "type": "address"},
            {"name": "jobId", "type": "uint256"},
        ], "outputs": [],
    },
    # Read
    {
        "type": "function", "name": "getVerification", "stateMutability": "view",
        "inputs": [
            {"name": "jobContract", "type": "address"},
            {"name": "jobId", "type": "uint256"},
        ],
        "outputs": [{
            "name": "", "type": "tuple",
            "components": [
                {"name": "jobContract", "type": "address"},
                {"name": "jobId", "type": "uint256"},
                {"name": "confidence", "type": "uint256"},
                {"name": "verifierCount", "type": "uint256"},
                {"name": "epistemicBlockHash", "type": "bytes32"},
                {"name": "passed", "type": "bool"},
                {"name": "threshold", "type": "uint256"},
                {"name": "jobCallSucceeded", "type": "bool"},
                {"name": "timestamp", "type": "uint256"},
                {"name": "finalized", "type": "bool"},
            ],
        }],
    },
    {
        "type": "function", "name": "isVerified", "stateMutability": "view",
        "inputs": [{"name": "jobContract", "type": "address"}, {"name": "jobId", "type": "uint256"}],
        "outputs": [{"name": "", "type": "bool"}],
    },
    {
        "type": "function", "name": "isFinalized", "stateMutability": "view",
        "inputs": [{"name": "jobContract", "type": "address"}, {"name": "jobId", "type": "uint256"}],
        "outputs": [{"name": "", "type": "bool"}],
    },
    {
        "type": "function", "name": "getEffectiveThreshold", "stateMutability": "view",
        "inputs": [{"name": "jobContract", "type": "address"}],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "type": "function", "name": "totalVerifications", "stateMutability": "view",
        "inputs": [], "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "type": "function", "name": "totalCompleted", "stateMutability": "view",
        "inputs": [], "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "type": "function", "name": "totalRejected", "stateMutability": "view",
        "inputs": [], "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "type": "function", "name": "defaultThreshold", "stateMutability": "view",
        "inputs": [], "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "type": "function", "name": "verifierSigner", "stateMutability": "view",
        "inputs": [], "outputs": [{"name": "", "type": "address"}],
    },
    # Admin
    {
        "type": "function", "name": "setConfig", "stateMutability": "nonpayable",
        "inputs": [
            {"name": "_defaultThreshold", "type": "uint256"},
            {"name": "_minVerifiers", "type": "uint256"},
            {"name": "_verifierSigner", "type": "address"},
        ], "outputs": [],
    },
    {
        "type": "function", "name": "setContractTier", "stateMutability": "nonpayable",
        "inputs": [
            {"name": "jobContract", "type": "address"},
            {"name": "tier", "type": "uint8"},
        ], "outputs": [],
    },
    # Events
    {
        "type": "event", "name": "VerificationSubmitted",
        "inputs": [
            {"name": "jobContract", "type": "address", "indexed": True},
            {"name": "jobId", "type": "uint256", "indexed": True},
            {"name": "confidence", "type": "uint256", "indexed": False},
            {"name": "verifierCount", "type": "uint256", "indexed": False},
            {"name": "passed", "type": "bool", "indexed": False},
            {"name": "epistemicBlockHash", "type": "bytes32", "indexed": False},
        ],
    },
    {
        "type": "event", "name": "VerificationFinalized",
        "inputs": [
            {"name": "jobContract", "type": "address", "indexed": True},
            {"name": "jobId", "type": "uint256", "indexed": True},
            {"name": "jobCallSucceeded", "type": "bool", "indexed": False},
        ],
    },
    # Errors
    {"type": "error", "name": "Unauthorized", "inputs": []},
    {"type": "error", "name": "InvalidSignature", "inputs": []},
    {"type": "error", "name": "SignatureAlreadyUsed", "inputs": []},
    {"type": "error", "name": "AlreadyVerified", "inputs": []},
    {"type": "error", "name": "AlreadyFinalized", "inputs": []},
    {"type": "error", "name": "NotStored", "inputs": []},
    {"type": "error", "name": "BelowMinVerifiers", "inputs": []},
]


# ────────────────────────────────────────────
# Data classes
# ────────────────────────────────────────────

@dataclass
class ThoughtProofAPIResponse:
    """Parsed response from ThoughtProof verification API."""
    status: str              # "ALLOW", "BLOCK", "UNCERTAIN"
    confidence: float        # 0.0 - 1.0
    mdi: float               # Model Diversity Index
    passed: bool
    blocked: bool
    verifier_count: int
    objections: list[str] = field(default_factory=list)
    epistemic_block: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)


@dataclass
class VerificationInfo:
    """On-chain verification result."""
    job_contract: str
    job_id: int
    confidence: int          # basis points (* 1000)
    verifier_count: int
    epistemic_block_hash: bytes
    passed: bool
    threshold: int
    job_call_succeeded: bool
    timestamp: int
    finalized: bool


class FailureCost:
    """Threshold tiers matching contract FailureCost enum."""
    NEGLIGIBLE = 0  # 500
    LOW = 1         # 600
    MODERATE = 2    # 700
    HIGH = 3        # 800
    CRITICAL = 4    # 900


# ────────────────────────────────────────────
# API + Signature helpers
# ────────────────────────────────────────────

THOUGHTPROOF_API_URL = "https://api.thoughtproof.ai/v1/check"


def _call_api(
    claim: str,
    speed: str = "standard",
    domain: str = "general",
    api_url: str = THOUGHTPROOF_API_URL,
    timeout: int = 60,
) -> ThoughtProofAPIResponse:
    """Call the ThoughtProof verification API."""
    resp = requests.post(api_url, json={"claim": claim, "speed": speed, "domain": domain}, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    return ThoughtProofAPIResponse(
        status=data.get("status", "UNCERTAIN"),
        confidence=float(data.get("confidence", 0)),
        mdi=float(data.get("mdi", 0)),
        passed=data.get("status") == "ALLOW",
        blocked=data.get("status") == "BLOCK",
        verifier_count=int(data.get("verifierCount", data.get("verifier_count", 0))),
        objections=data.get("objections", []),
        epistemic_block=data.get("epistemicBlock", {}),
        raw=data,
    )


def _sign_verification(
    signer_key: str,
    job_contract: str,
    job_id: int,
    confidence: int,
    verifier_count: int,
    eb_hash: bytes,
    chain_id: int,
) -> bytes:
    """
    Generate EIP-191 signature matching the contract's verification scheme.

    Contract verifies: ecrecover(keccak256("\\x19...\\n32" + keccak256(abi.encodePacked(
        jobContract, jobId, confidence, verifierCount, epistemicBlockHash, chainid
    ))))
    """
    data_hash = Web3.solidity_keccak(
        ["address", "uint256", "uint256", "uint256", "bytes32", "uint256"],
        [Web3.to_checksum_address(job_contract), job_id, confidence, verifier_count, eb_hash, chain_id],
    )
    message = encode_defunct(primitive=data_hash)
    signed = Account.sign_message(message, private_key=signer_key)
    return signed.signature


def _compute_eb_hash(epistemic_block: dict) -> bytes:
    """Deterministic keccak256 of epistemic block JSON."""
    canonical = json.dumps(epistemic_block, sort_keys=True, separators=(",", ":"))
    return Web3.keccak(text=canonical)


# ────────────────────────────────────────────
# Client
# ────────────────────────────────────────────

class ThoughtProofEvaluatorClient(ContractClientMixin):
    """
    APEX-compatible evaluator client using ThoughtProof multi-model verification.

    Drop-in alternative to APEXEvaluatorClient — same inheritance pattern
    (ContractClientMixin), same transaction management, different verification logic.

    Instead of UMA Optimistic Oracle disputes, ThoughtProof uses adversarial
    multi-model consensus to verify reasoning quality before settlement.
    """

    def __init__(
        self,
        web3: Web3,
        contract_address: str,
        private_key: str | None = None,
        abi: list | None = None,
        wallet_provider: "WalletProvider | None" = None,
        verifier_signer_key: str | None = None,
        api_url: str = THOUGHTPROOF_API_URL,
    ):
        self.w3 = web3
        self.address = Web3.to_checksum_address(contract_address)
        self.contract: Contract = self.w3.eth.contract(
            address=self.address, abi=abi or THOUGHTPROOF_EVALUATOR_ABI,
        )
        self._private_key = private_key
        self._wallet_provider = wallet_provider
        self._verifier_signer_key = verifier_signer_key or private_key
        self._api_url = api_url

        if wallet_provider is not None:
            self._account = wallet_provider.address
        else:
            self._account = (
                self.w3.eth.account.from_key(private_key).address if private_key else None
            )

    def _send_tx(self, fn, value: int = 0, gas: int = 500_000) -> dict[str, Any]:
        """500k gas is sufficient for evaluator operations."""
        return super()._send_tx(fn, value=value, gas=gas)

    # ── High-Level Pipeline ──

    def verify_and_submit(
        self,
        job_contract: str,
        job_id: int,
        claim: str,
        speed: str = "standard",
        domain: str = "general",
        two_phase: bool = False,
    ) -> dict[str, Any]:
        """
        Full verification pipeline: API call → sign → submit on-chain.

        Args:
            job_contract: ERC-8183 job contract address
            job_id: Job ID to evaluate
            claim: The claim/reasoning to verify
            speed: "fast" ($0.008), "standard" ($0.02), or "deep" ($0.08)
            domain: "general", "financial", "medical", "legal", "code"
            two_phase: If True, store only — call finalize() separately

        Returns:
            Dict with api_result, confidence, passed, tx_hash
        """
        job_contract = Web3.to_checksum_address(job_contract)
        logger.info(f"[ThoughtProof] Verifying job {job_id} on {job_contract}")

        # 1. API verification
        api_result = _call_api(claim=claim, speed=speed, domain=domain, api_url=self._api_url)

        # 2. Convert to basis points
        confidence_bps = int(api_result.confidence * 1000)

        # 3. Hash epistemic block
        eb_hash = _compute_eb_hash(api_result.epistemic_block)

        # 4. Sign
        if not self._verifier_signer_key:
            raise RuntimeError("verifier_signer_key required")

        sig = _sign_verification(
            self._verifier_signer_key, job_contract, job_id,
            confidence_bps, api_result.verifier_count, eb_hash,
            self.w3.eth.chain_id,
        )

        # 5. Submit
        method = self.store_verification if two_phase else self.submit_verification
        tx = method(job_contract, job_id, confidence_bps, api_result.verifier_count, eb_hash, sig)

        logger.info(
            f"[ThoughtProof] Job {job_id}: confidence={api_result.confidence:.3f} "
            f"passed={api_result.passed} tx={tx.get('transactionHash', 'N/A')}"
        )

        return {
            "api_result": api_result,
            "confidence": api_result.confidence,
            "confidence_bps": confidence_bps,
            "passed": api_result.passed,
            "verifier_count": api_result.verifier_count,
            "epistemic_block_hash": eb_hash.hex(),
            "tx_hash": tx.get("transactionHash"),
            "tx_status": tx.get("status"),
            "two_phase": two_phase,
        }

    # ── Write Functions ──

    def submit_verification(
        self, job_contract: str, job_id: int, confidence: int,
        verifier_count: int, eb_hash: bytes, signature: bytes,
    ) -> dict[str, Any]:
        """One-phase: store + finalize atomically."""
        fn = self.contract.functions.submitVerification(
            Web3.to_checksum_address(job_contract),
            job_id, confidence, verifier_count, eb_hash, signature,
        )
        return self._send_tx(fn)

    def store_verification(
        self, job_contract: str, job_id: int, confidence: int,
        verifier_count: int, eb_hash: bytes, signature: bytes,
    ) -> dict[str, Any]:
        """Two-phase step 1: store without calling job contract."""
        fn = self.contract.functions.storeVerification(
            Web3.to_checksum_address(job_contract),
            job_id, confidence, verifier_count, eb_hash, signature,
        )
        return self._send_tx(fn)

    def finalize(self, job_contract: str, job_id: int) -> dict[str, Any]:
        """Two-phase step 2: call complete/reject on job contract (permissionless)."""
        fn = self.contract.functions.finalize(Web3.to_checksum_address(job_contract), job_id)
        return self._send_tx(fn)

    # ── Read Functions ──

    def get_verification(self, job_contract: str, job_id: int) -> VerificationInfo:
        """Get full verification result."""
        r = self._call_with_retry(
            self.contract.functions.getVerification(Web3.to_checksum_address(job_contract), job_id)
        )
        return VerificationInfo(
            job_contract=r[0], job_id=r[1], confidence=r[2], verifier_count=r[3],
            epistemic_block_hash=r[4], passed=r[5], threshold=r[6],
            job_call_succeeded=r[7], timestamp=r[8], finalized=r[9],
        )

    def is_verified(self, job_contract: str, job_id: int) -> bool:
        return self._call_with_retry(
            self.contract.functions.isVerified(Web3.to_checksum_address(job_contract), job_id)
        )

    def is_finalized(self, job_contract: str, job_id: int) -> bool:
        return self._call_with_retry(
            self.contract.functions.isFinalized(Web3.to_checksum_address(job_contract), job_id)
        )

    def get_effective_threshold(self, job_contract: str) -> int:
        return self._call_with_retry(
            self.contract.functions.getEffectiveThreshold(Web3.to_checksum_address(job_contract))
        )

    def get_stats(self) -> dict[str, int]:
        return {
            "total_verifications": self._call_with_retry(self.contract.functions.totalVerifications()),
            "total_completed": self._call_with_retry(self.contract.functions.totalCompleted()),
            "total_rejected": self._call_with_retry(self.contract.functions.totalRejected()),
        }

    def get_default_threshold(self) -> int:
        return self._call_with_retry(self.contract.functions.defaultThreshold())

    def get_verifier_signer(self) -> str:
        return self._call_with_retry(self.contract.functions.verifierSigner())

    # ── Admin ──

    def set_config(
        self, default_threshold: int, min_verifiers: int, verifier_signer: str,
    ) -> dict[str, Any]:
        fn = self.contract.functions.setConfig(
            default_threshold, min_verifiers, Web3.to_checksum_address(verifier_signer),
        )
        return self._send_tx(fn)

    def set_contract_tier(self, job_contract: str, tier: int) -> dict[str, Any]:
        fn = self.contract.functions.setContractTier(Web3.to_checksum_address(job_contract), tier)
        return self._send_tx(fn)
