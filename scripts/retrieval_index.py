"""Local index lifecycle CLI. Never loads evaluation labels."""
import argparse
import hashlib
import json
from pathlib import Path

from talentscout.domain.models import CandidateProfile
from talentscout.retrieval.engine import RetrievalEngine
from talentscout.retrieval.semantic import MiniLMEncoder


def source(path):
    data = path.read_bytes()
    profiles = [CandidateProfile.model_validate(p) for p in json.loads(data)]
    return profiles, hashlib.sha256(data).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["build", "inspect", "validate", "sync", "delete", "search", "rebuild", "compact"])
    parser.add_argument("--index", type=Path, default=Path("outputs/retrieval_index"))
    parser.add_argument("--cache", type=Path, default=Path("outputs/embedding_cache"))
    parser.add_argument("--profiles", type=Path, default=Path("data/profiles.json"))
    parser.add_argument("--profile-id")
    parser.add_argument("--query")
    parser.add_argument("--strategy", default="hybrid")
    parser.add_argument("--top-k", type=int, default=10)
    args = parser.parse_args()
    if args.command == "inspect":
        version = (args.index / "CURRENT").read_text().strip()
        print((args.index / version / "metadata.json").read_text())
        return
    encoder = MiniLMEncoder()
    if args.command in {"build", "rebuild"}:
        profiles, checksum = source(args.profiles)
        engine = RetrievalEngine(encoder, args.cache)
        report = engine.build(profiles, dataset_checksum=checksum)
        engine.save(args.index)
        print(json.dumps(report, indent=2))
        return
    engine = RetrievalEngine.load(args.index, encoder, args.cache)
    if args.command == "validate":
        _, checksum = source(args.profiles)
        engine.validate(expected_dataset_checksum=checksum)
        print("index consistent with source dataset")
    elif args.command == "sync":
        profiles, checksum = source(args.profiles)
        incoming = {p.id: p for p in profiles}
        deleted = sum(engine.delete(pid) for pid in set(engine.docs) - set(incoming))
        changed = sum(engine.upsert(profile) for profile in profiles)
        engine.dataset_checksum = checksum
        engine.save(args.index)
        print(json.dumps({"changed_profiles": changed, "deleted_profiles": deleted,
                          "new_embeddings": engine.cache.generated, "cache_hits": engine.cache.hits,
                          "index_version": engine.index_version}))
    elif args.command == "compact":
        engine.compact()
        engine.save(args.index)
        print("compacted", engine.index_version)
    elif args.command == "delete":
        if not args.profile_id:
            parser.error("delete requires --profile-id")
        print("deleted", engine.delete(args.profile_id))
        engine.dataset_checksum = "modified_without_source_snapshot"
        engine.save(args.index)
    else:
        if not args.query:
            parser.error("search requires --query")
        page = engine.search(args.query, strategy=args.strategy, top_k=args.top_k)
        print(json.dumps({"hits": [hit.__dict__ for hit in page.hits],
                          "next_cursor": page.next_cursor, "diagnostics": page.diagnostics}, indent=2))


if __name__ == "__main__":
    main()
