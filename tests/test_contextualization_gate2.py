import unittest
from graphyra.models.chunk import Chunk
from graphyra.semantic.contextualize import format_contextualized_chunk


class TestContextualizationGate2(unittest.TestCase):
    def test_contextualize_preserves_original_chunk_and_adds_header(self):
        c = Chunk(
            id="CHK_1",
            artifact_id="ART_1",
            content="Location: Mondstadt",
            metadata={"section_id": "Profile"},
        )
        ctx = format_contextualized_chunk(c, artifact_title="Alois")
        self.assertEqual(ctx, "[Page: Alois | Section: Profile]\nLocation: Mondstadt")
        self.assertEqual(c.content, "Location: Mondstadt")
        self.assertEqual(c.id, "CHK_1")

    def test_contextualize_avoids_duplicate_header(self):
        c = Chunk(
            id="CHK_2",
            artifact_id="ART_1",
            content="[Page: Alois | Section: Profile]\nLocation: Mondstadt",
            metadata={"section_id": "Profile"},
        )
        ctx = format_contextualized_chunk(c, artifact_title="Alois")
        self.assertEqual(ctx, c.content)

    def test_contextualize_handles_missing_metadata(self):
        c = Chunk(id="CHK_3", artifact_id="ART_1", content="Plain text", metadata={})
        self.assertEqual(format_contextualized_chunk(c, artifact_title=None), "Plain text")
        self.assertEqual(format_contextualized_chunk(c, artifact_title="Ei"), "[Page: Ei]\nPlain text")


if __name__ == "__main__":
    unittest.main()
