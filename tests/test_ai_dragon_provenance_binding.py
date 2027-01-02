"""Regression tests for provenance-authoritative evidence independence."""
import pytest
from skeleton.ai.webcrawler.dragon_probabilistic_distillation import (
    EvidencePass, ProbabilisticKnowledgeDistiller,
)
from skeleton.ai.webcrawler.dragon_provenance_binding import (
    bind_provenance_independence,
)
from skeleton.ai.webcrawler.dragon_source_independence import SourceProvenance


def ev(source, caller_group):
    return EvidencePass(
        source, "r1", "pass-1", "claim", True, .9, .9,
        caller_group, "frame:1", "observation",
    )


def prov(source, digest, uri):
    return SourceProvenance(source, digest * 64, uri)


def test_caller_cannot_manufacture_independence_for_copies():
    evidence = (ev("a", "caller-a"), ev("b", "caller-b"))
    provenance = (
        prov("a", "a", "https://one.example/original"),
        prov("b", "a", "https://two.example/copy"),
    )
    bound = bind_provenance_independence(
        evidence, provenance, authorized=True,
    )
    assert bound[0].independence_group == bound[1].independence_group
    belief = ProbabilisticKnowledgeDistiller().distill("claim", bound)
    assert belief.independent_groups == 1


def test_unrelated_sources_receive_distinct_derived_groups():
    bound = bind_provenance_independence(
        (ev("a", "same"), ev("b", "same")),
        (
            prov("a", "a", "https://a.example/a"),
            prov("b", "b", "https://b.example/b"),
        ),
        authorized=True,
    )
    assert bound[0].independence_group != bound[1].independence_group


def test_unknown_evidence_source_fails_closed():
    with pytest.raises(ValueError, match="missing provenance"):
        bind_provenance_independence(
            (ev("missing", "fake"),),
            (prov("a", "a", "https://a.example/a"),),
            authorized=True,
        )


def test_binding_is_deterministic():
    evidence = (ev("a", "x"), ev("b", "y"))
    provenance = (
        prov("a", "a", "https://a.example/a"),
        prov("b", "b", "https://b.example/b"),
    )
    assert bind_provenance_independence(
        evidence, provenance, authorized=True,
    ) == bind_provenance_independence(
        evidence, provenance, authorized=True,
    )


def test_binding_requires_authorization():
    with pytest.raises(PermissionError):
        bind_provenance_independence((), (), authorized=False)


def test_review_page_groups_repeated_quotations_and_documents_without_disclosing_unrelated_rows():
    from skeleton.ai.webcrawler.dragon_truth_review import ReviewedPassage, review_passages

    def row(name, path, doc_hash, quote):
        return ReviewedPassage(name, "https://example.org/" + path, doc_hash * 64,
                                "Released in 2001, 2003 and 2005", quote)

    rows = (
        row("a", "alpha", "a", "Notes from 2001 through 2005."),
        row("b", "bravo", "a", "An unrelated part of the same page."),
        row("c", "third", "c", "NOTES  from 2001 through 2005."),
        row("d", "third?ref=indirect", "d", "An updated edition from 2003."),
        row("e", "fifth", "e", "No direct evidence here."),
    )
    result = review_passages(rows, authorized=True)
    assert result["a"]["related"] == ["b", "c", "d"]
    assert result["a"]["reasons"] == ["canonical_origin", "identical_content", "shared_lineage"]
    assert result["a"]["statement_only_years"] == [2003]
    assert result["d"]["statement_only_years"] == [2001, 2005]
    assert result["e"]["related"] == [] and result["e"]["reasons"] == []
    assert review_passages(tuple(reversed(rows)), authorized=True) == result
    scoped = review_passages((rows[0], rows[4]), authorized=True)
    assert scoped["a"]["related"] == [] and "b" not in scoped
    with pytest.raises(PermissionError):
        review_passages(rows, authorized=False)
    with pytest.raises(ValueError):
        review_passages((rows[0], rows[0]), authorized=True)
    with pytest.raises(ValueError, match="limit"):
        review_passages(rows * 2, authorized=True)


def test_review_years_match_the_browser_for_mixed_digit_scripts():
    from skeleton.ai.webcrawler.temporal_semantics import explicit_years

    assert explicit_years("1990-2002, 1990, 20٢٣, ١2007, 2008٤ and 2022.") == (1990, 2002, 2022)
