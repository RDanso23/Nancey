from app.domain.enums import InformationStatus
from app.domain.schemas import InformationProvenance


class InformationProvenanceEngine:
    """Blocks unverified or possible MNPI before scoring can influence trading."""

    def evaluate(self, provenance: InformationProvenance) -> InformationProvenance:
        if provenance.possible_mnpi:
            provenance.public_status = InformationStatus.BLOCKED
            provenance.verification_status = "blocked_possible_mnpi"
            provenance.reliability = 0.0
            return provenance

        if provenance.public_status != InformationStatus.PUBLIC:
            provenance.verification_status = "blocked_public_status_unverified"
            provenance.reliability = min(provenance.reliability, 0.2)
            return provenance

        if provenance.reliability < 0.5:
            provenance.verification_status = "public_but_low_reliability"
        else:
            provenance.verification_status = "verified_public"
        return provenance

    def trading_weight(self, provenance: InformationProvenance) -> float:
        reviewed = self.evaluate(provenance)
        if reviewed.public_status != InformationStatus.PUBLIC or reviewed.possible_mnpi:
            return 0.0
        return reviewed.reliability
