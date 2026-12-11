import hashlib
import os
import stat
import pytest
from tests.test_learned_context_encoder import build_encoder
from skeleton.retrieval.semantic_long_context import ContextualRanker,SemanticPolicy,document_spans
from skeleton.retrieval.disk_semantic_ann import DiskANNPolicy,build_generation,DiskANN


@pytest.mark.parametrize("worker_mode",["thread","process"])
def test_disk_ann_real_shard_fanout_and_scope(tmp_path,worker_mode):
    enc=build_encoder(tmp_path)
    ranker=ContextualRanker(enc,SemanticPolicy(context_chars=128,min_cosine=.2))
    root=tmp_path/"index";root.mkdir(mode=0o700)
    spans=[]
    for i in range(24):
        text="cat" if i%2 else "motor"
        spans.extend(document_spans("source-"+str(i),hashlib.sha256(text.encode()).hexdigest(),
                   text,[(0,0,len(text),text)],ranker.policy))
    policy=DiskANNPolicy(shards=4,workers=2,worker_mode=worker_mode,bands=4,bits=6,probes=4,bucket_limit=32,global_candidate_limit=8)
    rows=((s,enc.spans(s.context,[(s.local_start,s.local_end)])[0]) for s in spans)
    made=build_generation(root,"generation",rows,space=ranker.identity,source_snapshot="a"*64,dimension=3,policy=policy)
    index=DiskANN(root/"generation",made["manifest_sha256"],expected_space=ranker.identity,expected_snapshot="a"*64)
    hits,receipt=index.search("feline",enc.query("feline").dense,limit=4)
    assert len(hits)==4 and all(int(h.source_id.split("-")[1])%2 for h in hits)
    assert receipt["shards_searched"]==4 and receipt["worker_mode"]==worker_mode and receipt["citation_authorized"] is False
    scoped,_=index.search("feline",enc.query("feline").dense,allowed_source_ids=["source-1"])
    assert scoped and all(h.source_id=="source-1" for h in scoped)
    with pytest.raises(ValueError,match="identity"):
        DiskANN(root/"generation",made["manifest_sha256"],expected_space=ranker.identity,expected_snapshot="b"*64)
    path=root/"generation"/"shard-000.sqlite"
    with path.open("ab") as stream:stream.write(b"changed")
    with pytest.raises(OSError,match="changed"):
        index.search("feline",enc.query("feline").dense)


@pytest.mark.parametrize("fail_sync", [False, True])
def test_shard_publication_requires_writable_durable_files(tmp_path, monkeypatch, fail_sync):
    """Windows requires a writable handle for fsync; failed sync publishes nothing."""
    from skeleton.retrieval import disk_semantic_ann as ann
    enc = build_encoder(tmp_path)
    ranker = ContextualRanker(enc, SemanticPolicy(context_chars=128, min_cosine=.2))
    root = tmp_path / "index"
    root.mkdir(mode=0o700)
    spans = document_spans("source-1", hashlib.sha256(b"cat").hexdigest(),
                           "cat", [(0, 0, 3, "cat")], ranker.policy)
    rows = ((span, enc.spans(span.context, [(span.local_start, span.local_end)])[0])
            for span in spans)
    original_sync = os.fsync
    synchronized = []

    def require_writable_sync(descriptor):
        if stat.S_ISREG(os.fstat(descriptor).st_mode):
            # Zero bytes change no file contents, but a readonly descriptor
            # fails here even on hosts whose fsync permits readonly handles.
            os.write(descriptor, b"")
            if fail_sync:
                raise OSError("durability unavailable")
            synchronized.append(descriptor)
        return original_sync(descriptor)

    monkeypatch.setattr(ann.os, "fsync", require_writable_sync)
    policy = DiskANNPolicy(shards=2)
    if fail_sync:
        with pytest.raises(OSError, match="durability unavailable"):
            build_generation(root, "generation", rows, space=ranker.identity,
                             source_snapshot="a" * 64, dimension=3, policy=policy)
        assert not list(root.iterdir())
    else:
        made = build_generation(root, "generation", rows, space=ranker.identity,
                                source_snapshot="a" * 64, dimension=3, policy=policy)
        index = DiskANN(root / "generation", made["manifest_sha256"],
                        expected_space=ranker.identity, expected_snapshot="a" * 64)
        hits, _ = index.search("feline", enc.query("feline").dense, limit=1)
        assert hits and hits[0].source_id == "source-1"
        assert len(synchronized) == policy.shards + 1
