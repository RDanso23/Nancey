"""Verify recovered model bundles against independently retrieved artifact anchors."""

import hashlib
import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from app.domain.monthly import fingerprint


def aware(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError("Model provenance timestamps require timezones")
    return result


def verify_model_bundle(bundle, artifact, period_start, expected_evidence_hash, trusted_anchors):
    """Anchors come from an independent audit, NEVER from the supplied bundle/UI.

    Matching metadata alone proves consistency, not that an artifact existed then.
    The current application has no recovered trusted pre-period anchor.
    """
    errors = []
    try:
        raw = Path(artifact).read_bytes()
        if hashlib.sha256(raw).hexdigest() != bundle["artifact_sha256"]:
            errors.append("Model artifact checksum mismatch")
        evidence = json.loads(raw)
        if fingerprint(evidence) != expected_evidence_hash:
            errors.append("Recovered model does not match frozen evidence")
        created = aware(bundle["created_at"])
        available = aware(bundle["available_at"])
        cutoff = aware(bundle["training_cutoff"])
        if not cutoff <= created <= available < period_start:
            errors.append("Model/training evidence did not exist before the historical period")
        if not re.fullmatch(r"[a-f0-9]{40}", bundle["git_sha"]):
            errors.append("Missing exact model Git commit")
        if not bundle["strategy_version"] or not re.fullmatch(r"[a-f0-9]{64}", bundle["feature_transform_sha256"]):
            errors.append("Missing strategy/feature-transform identity")
        for field in ("scoring_weights", "risk_settings"):
            if not isinstance(bundle[field], dict) or not bundle[field]:
                errors.append(f"Missing frozen {field}")
        datasets = bundle["training_datasets"]
        if not datasets:
            errors.append("Missing training dataset identities")
        for dataset in datasets:
            if not dataset["identity"] or not re.fullmatch(r"[a-f0-9]{64}", dataset["sha256"]):
                errors.append("Invalid training dataset identity/checksum")
            if aware(dataset["available_through"]) > cutoff:
                errors.append("Training dataset extends beyond declared cutoff")
        anchor = trusted_anchors.get(bundle["artifact_sha256"])
        if not anchor:
            errors.append("No independently verified pre-period artifact anchor; timestamps cannot be self-certified")
        elif (anchor["git_sha"] != bundle["git_sha"] or not cutoff <= aware(anchor["created_at"]) < period_start or anchor["artifact_sha256"] != bundle["artifact_sha256"] or anchor["manifest_sha256"] != fingerprint(bundle)):
            errors.append("Independent artifact anchor disagrees with model metadata")
    except (OSError, KeyError, TypeError, ValueError):
        errors.append("Incomplete or malformed model provenance bundle")
    return {"category": "HISTORICAL_AS_OF", "verified": not errors, "errors": list(dict.fromkeys(errors)), "artifact_sha256": bundle.get("artifact_sha256"), "training_cutoff": bundle.get("training_cutoff")}


def audit_git_history(root, period_start):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, text=True).strip()
    commits = git("log", "--all", "--before=" + period_start.isoformat(), "--format=%H %cI %s", "--", "backend/app/services/alpha_profit_v4.py").splitlines()
    candidates = []
    if commits:
        sha = commits[0].split()[0]
        paths = git("ls-tree", "-r", "--name-only", sha).splitlines()
        candidates = [p for p in paths if p.endswith((".json", ".pkl", ".pt", ".joblib", ".onnx")) and any(word in p.lower() for word in ("model", "evidence", "training"))]
    return {"examined_at": datetime.now(UTC).isoformat(), "head_git_sha": git("rev-parse", "HEAD"), "cutoff": period_start.isoformat(), "preperiod_model_source_commits": commits, "tags": git("tag").splitlines(), "remote_branches": git("branch", "-r", "--format=%(refname:short)").splitlines(), "tracked_model_candidates": candidates, "authentic_matching_model_recovered": False, "historical_as_of": "UNAVAILABLE", "retrospective": "Today's frozen model only; never historically out-of-sample", "missing": ["Matching saved learner evidence", "Independent artifact creation anchor", "Training dataset hashes and cutoff", "Frozen feature transforms, scoring weights and risk settings"], "scope_limitations": ["Git dates are not independent creation evidence", "Untracked external storage is not exhaustively discoverable", "Inspected PR-run artifacts contained availability reports, not model bundles"]}
