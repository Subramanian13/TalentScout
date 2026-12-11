"""Measured local incremental indexing without changing frozen profile files."""
import json
import shutil
import tempfile
import time
from pathlib import Path

from talentscout.domain.models import CandidateProfile
from talentscout.retrieval.engine import RetrievalEngine, StaleIndexError
from talentscout.retrieval.semantic import MiniLMEncoder

ROOT = Path(__file__).resolve().parents[2]


def run():
    source = ROOT / "outputs/retrieval_index"
    cache = ROOT / "outputs/embedding_cache"
    raw = json.loads((ROOT / "data/profiles.json").read_text())
    profiles = [CandidateProfile.model_validate(p) for p in raw]
    encoder = MiniLMEncoder()
    with tempfile.TemporaryDirectory() as temporary:
        index_path = Path(temporary) / "index"
        shutil.copytree(source, index_path)
        engine = RetrievalEngine.load(index_path, encoder, cache)
        initial_version = engine.index_version
        initial_embedded = engine.cache.generated
        started = time.perf_counter()
        unchanged = engine.upsert(profiles[1])
        unchanged_seconds = time.perf_counter() - started
        changed = profiles[0].model_copy(deep=True)
        changed.title = "Principal Backend Platform Engineer"
        changed.profile_version += 1
        added = []
        for n in range(251, 256):
            profile = profiles[0].model_copy(deep=True)
            profile.id = f"P{n:03d}"
            profile.title = f"Platform Engineer {n}"
            profile.jobs[0].description += f" Maintained a distinct routing path for tenant {n}."
            added.append(profile)
        started = time.perf_counter()
        updated = engine.upsert(changed)
        added_count = sum(engine.upsert(profile) for profile in added)
        deleted = engine.delete("P010")
        incremental_seconds = time.perf_counter() - started
        new_embedded = engine.cache.generated - initial_embedded
        engine.dataset_checksum = "benchmark-modified-snapshot"
        publish_start = time.perf_counter()
        engine.save(index_path)
        publish_seconds = time.perf_counter() - publish_start
        reload_start = time.perf_counter()
        loaded = RetrievalEngine.load(index_path, encoder, cache,
                                      expected_dataset_checksum="benchmark-modified-snapshot")
        reload_seconds = time.perf_counter() - reload_start
        stale_detected = False
        try:
            loaded.validate(expected_dataset_checksum="frozen-original")
        except StaleIndexError:
            stale_detected = True
        full = RetrievalEngine(encoder, cache)
        full_profiles = [changed if p.id == "P001" else p for p in profiles if p.id != "P010"] + added
        full_report = full.build(full_profiles, dataset_checksum="benchmark-modified-snapshot")
        return {"initial_profiles": len(profiles), "final_profiles": len(loaded.docs),
                "unchanged_profile_reembedded": unchanged, "unchanged_seconds": unchanged_seconds,
                "changed_profiles": int(updated) + added_count, "added_profiles": added_count,
                "deleted_profiles": int(deleted), "new_chunks_embedded": new_embedded,
                "cache_hits": engine.cache.hits, "incremental_seconds": incremental_seconds,
                "full_rebuild_seconds": full_report["seconds"],
                "full_rebuild_embedded_chunks_after_shared_cache": full_report["embedded_chunks"],
                "publication_seconds": publish_seconds, "reload_seconds": reload_seconds,
                "initial_index_version": initial_version, "new_index_version": loaded.index_version,
                "stale_detected": stale_detected, "source_dataset_modified": False}


if __name__ == "__main__":
    result = run()
    path = ROOT / "outputs/incremental_benchmark.json"
    path.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
