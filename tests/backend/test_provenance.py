from app.domain.enums import InformationStatus
from app.domain.provenance import InformationProvenanceEngine
from app.domain.schemas import InformationProvenance


def test_possible_mnpi_has_zero_trading_weight():
    engine = InformationProvenanceEngine()
    provenance = InformationProvenance(
        source="unknown_tip",
        public_status=InformationStatus.UNVERIFIED,
        possible_mnpi=True,
        reliability=1.0,
    )

    assert engine.trading_weight(provenance) == 0
    assert provenance.public_status == InformationStatus.BLOCKED


def test_verified_public_source_keeps_weight():
    engine = InformationProvenanceEngine()
    provenance = InformationProvenance(
        source="sec_form_4",
        public_status=InformationStatus.PUBLIC,
        reliability=0.8,
    )

    assert engine.trading_weight(provenance) == 0.8
    assert provenance.verification_status == "verified_public"
