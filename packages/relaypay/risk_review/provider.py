"""Deterministic in-process provider for risk findings, used until a vendor model is configured."""

import json

from relaypay.agent_runtime.contracts import ModelRequest, ModelResult, TerminalModelError
from relaypay.idempotency import canonical_json_bytes
from relaypay.risk_review.findings import ModelFindings, deterministic_findings

_OPEN = "<relaypay-untrusted-evidence>\n"
_CLOSE = "\n</relaypay-untrusted-evidence>"


class RiskFindingsFakeProvider:
    name = "fake"

    def generate_structured(self, request: ModelRequest) -> ModelResult:
        if request.schema is not ModelFindings:
            raise TerminalModelError("unsupported risk findings schema")
        # The prompt carries the snapshot as delimited JSON.
        start = request.prompt.index(_OPEN) + len(_OPEN)
        snapshot = json.loads(request.prompt[start : request.prompt.index(_CLOSE, start)])
        output = deterministic_findings(snapshot)
        request_bytes = canonical_json_bytes({"model": request.model_id, "prompt": request.prompt})
        response_bytes = canonical_json_bytes(output.model_dump(mode="json"))
        return ModelResult(
            output=output,
            provider=self.name,
            model_id=request.model_id,
            request_bytes=request_bytes,
            response_bytes=response_bytes,
            latency_ms=0,
            input_tokens=max(1, len(request.prompt) // 4),
            output_tokens=max(1, len(response_bytes) // 4),
            finish_status="STOP",
        )
