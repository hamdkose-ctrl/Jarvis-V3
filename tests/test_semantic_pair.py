"""15.3 actual selected documents; evidence integrity, not a live model test."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis.document_versions import (SemanticRelation, QuoteReference,
                                      SemanticPairProposal, bind_semantic_pair)
from jarvis.file_documents import FileObservationError, ReadFailure, read_document, select_file


class SemanticPairTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.left = self.doc("old.txt", "Teslim tarihi 15 Aralık.\nNot: taslak.")
        self.right = self.doc("new.txt", "Not: kesinleşti.\nTeslim 20 Aralık.")
        self.proposal = SemanticPairProposal(SemanticRelation.CONTRADICTS,
            QuoteReference(self.left.digest, "line:1", "15 Aralık"),
            QuoteReference(self.right.digest, "line:2", "20 Aralık"), "Farklı teslim tarihleri")

    def doc(self, name, text):
        raw = text.encode()
        path = self.root / name
        path.write_bytes(raw)
        return read_document(select_file(path), byte_budget=len(raw))

    def bind(self, proposal=None, *, left=None, right=None, budget=1000):
        return bind_semantic_pair(self.left if left is None else left,
            self.right if right is None else right, self.proposal if proposal is None else proposal,
            character_budget=budget)

    def test_model_proposal_bound_to_real_sources_without_truth_claim(self):
        result = self.bind(right=replace(self.right, limitations=("partial_read",)))
        self.assertEqual(result.proposal.relation, SemanticRelation.CONTRADICTS)
        self.assertEqual(result.left.source, self.left.source)
        self.assertEqual(result.right.source, self.right.source)
        self.assertEqual(result.right.value.text, "Teslim 20 Aralık.")
        self.assertIn("partial_read", result.limitations)
        self.assertIn("model_relation_not_independently_verified", result.limitations)
        self.assertIn("selected_pair_only_not_full_document_coverage", result.limitations)
        uncertain = self.bind(replace(self.proposal, relation=SemanticRelation.UNCERTAIN))
        self.assertIs(uncertain.proposal.relation, SemanticRelation.UNCERTAIN)

    def test_wrong_coordinate_quote_and_stale_digest_rejected(self):
        for reference, error in (
                (replace(self.proposal.right, location="line:1"), "quote_not_in_observed_location"),
                (replace(self.proposal.right, quote="25 Aralık"), "quote_not_in_observed_location"),
                (replace(self.proposal.right, digest=self.left.digest), "invalid_quote_reference"),
                (replace(self.proposal.right, quote=" "), "invalid_quote_reference")):
            with self.subTest(error=error):
                with self.assertRaisesRegex(FileObservationError, error):
                    self.bind(replace(self.proposal, right=reference))

    def test_unreadable_and_duplicate_sources_not_distinct_evidence(self):
        with self.assertRaisesRegex(FileObservationError, "observed_document_required"):
            self.bind(right=ReadFailure(self.right.source, "read_unavailable"))
        copy = self.doc("copy.txt", "Teslim tarihi 15 Aralık.\nNot: taslak.")
        with self.assertRaisesRegex(FileObservationError, "distinct_document_contents_required"):
            self.bind(right=copy)
        duplicate = replace(self.right, values=self.right.values * 2)
        with self.assertRaisesRegex(FileObservationError, "ambiguous_source_coordinate"):
            self.bind(right=duplicate)

    def test_schema_and_budget_are_explicit(self):
        with self.assertRaisesRegex(FileObservationError, "invalid_semantic_proposal"):
            self.bind(replace(self.proposal, relation="contradicts"))
        with self.assertRaisesRegex(FileObservationError, "semantic_proposal_budget_exceeded"):
            self.bind(budget=1)
        with self.assertRaisesRegex(FileObservationError, "invalid_document_digest"):
            self.bind(right=replace(self.right, digest="fake"))
