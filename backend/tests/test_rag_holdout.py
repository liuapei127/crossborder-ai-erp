"""Validate labels offline, without loading the retrieval stack."""

import re
from collections import Counter
from pathlib import Path
from unicodedata import normalize

import pytest

from tests.rag_holdout import NEGATIVES, POSITIVES, ROLE_CONTRASTS

DRAFTS = Path(__file__).resolve().parents[2] / "docs" / "knowledge_drafts"


def draft(title: str) -> str:
    paths = [p for p in DRAFTS.glob("[0-9][0-9]-*.md")
             if p.name[3:] == f"{title}.md"]
    assert len(paths) == 1, (title, paths)
    return paths[0].read_text(encoding="utf-8-sig")


TARGETS = Counter((title, heading) for title, heading, _ in POSITIVES)


@pytest.mark.parametrize("title,heading", list(TARGETS))
def test_unique_source_section(title, heading):
    headings = re.findall(r"^## \d+\. (.+)$", draft(title), re.MULTILINE)
    assert headings.count(heading) == 1


@pytest.mark.parametrize("title", ["库存与补货*", "库存与补货sop"])
def test_source_requires_literal_title(title):
    with pytest.raises(AssertionError):
        draft(title)


def test_positive_export_shape():
    assert isinstance(POSITIVES, list)
    assert all(isinstance(row, tuple) and len(row) == 3 for row in POSITIVES)


def test_coverage_and_distinct_wordings():
    assert len({title for title, _ in TARGETS}) == 5
    assert len(TARGETS) >= 15
    assert all(count >= 2 for count in TARGETS.values())
    assert NEGATIVES
    questions = [q for _, _, q in POSITIVES] + NEGATIVES
    assert all(q.strip() and q == q.strip() for q in questions)
    keys = [re.sub(r"[\s?!.。]+", "", normalize("NFKC", q).casefold()) for q in questions]
    assert all(re.search(r"[一-鿿]", key) for key in keys)
    assert len(set(keys)) == len(questions)


def audience_roles(title):
    audience = re.findall(r"^> 适用岗位：(.+)。$", draft(title), re.MULTILINE)
    assert len(audience) == 1
    return {role.split("（")[0].strip() for role in audience[0].split("、")}


def test_contrasts_use_known_roles():
    assert ROLE_CONTRASTS and len(set(ROLE_CONTRASTS)) == len(ROLE_CONTRASTS)
    known = set().union(*(audience_roles(t) for t in {title for title, _ in TARGETS}))
    assert all(unlisted in known for _, _, unlisted in ROLE_CONTRASTS)


@pytest.mark.parametrize("title,listed,unlisted", ROLE_CONTRASTS)
def test_draft_audience_contrast(title, listed, unlisted):
    assert any(source == title for source, _, _ in POSITIVES)
    roles = audience_roles(title)
    assert listed in roles
    assert unlisted not in roles
