"""Slice 7 regression tests. None of these need credentials or network access."""
import inspect

import numpy as np

from scripts import evaluate_assessment, evaluate_held_out
from talentscout.retrieval.semantic import VectorConfig, VectorIndex


def test_heldout_prediction_phase_never_touches_labels_or_key():
    source = inspect.getsource(evaluate_held_out.predict) + inspect.getsource(evaluate_held_out.gate_check)
    for forbidden in ("Fernet", "KEY_PATH", "LABEL_MEMBER", "held_out.fernet", ".jsonl", "ZipFile"):
        assert forbidden not in source, forbidden
    # the scoring phase opens labels only after predictions are read from disk
    score_source = inspect.getsource(evaluate_held_out.score)
    assert score_source.index("PREDICTIONS.read_text") < score_source.index("Fernet(")


def test_undefined_metrics_are_none_not_zero():
    assert evaluate_assessment.ratio(0, 0) is None
    assert evaluate_assessment.ratio(0, 5) == 0


def test_selected_ann_operating_point_is_the_default_and_exact_for_self_queries():
    config = VectorConfig()
    assert (config.m, config.ef_construction, config.ef_search) == (32, 200, 512)
    rng = np.random.default_rng(7)
    vectors = rng.normal(size=(400, 32)).astype(np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    index = VectorIndex(32, VectorConfig(max_elements=500))
    for i, vector in enumerate(vectors):
        index.upsert(f"V{i}", vector)
    assert all(index.search(vectors[i], top_k=5)[0].profile_id == f"V{i}" for i in range(0, 400, 40))


def test_live_prompt_specifies_evidence_path_format():
    """Slice 7 dev defect: the shared assessment prompt omitted the field-path format, so every LLM-only
    baseline citation failed validation. Both configurations share this instruction."""
    from talentscout.assessment.cache import PROMPT_VERSION

    engine_source = inspect.getsource(__import__("talentscout.assessment.engine", fromlist=["x"]))
    assert "jobs.0.description" in engine_source and "never brackets" in engine_source
    assert PROMPT_VERSION != "candidate-evidence-v2"


def test_recovered_label_scorer_verifies_checksum_before_use_and_predict_cannot_import_it():
    from scripts import score_held_out_recovered as scorer

    source = inspect.getsource(scorer.load_labels)
    assert source.index("hashlib.sha256") < source.index("io.StringIO")
    assert "score_held_out_recovered" not in inspect.getsource(evaluate_held_out.predict)
    assert "~/.talentscout" not in source and ".env" not in source
