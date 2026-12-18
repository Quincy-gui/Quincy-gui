"""Manual retrieval tests run without the optional machine-learning packages."""
import unittest
from unittest.mock import patch

from longreport import matching, retrieval


OFF = dict(enabled=False)
ON = dict(enabled=True, model_path="offline-model", device="cpu")


def corpus(lines):
    items = [dict(id=str(n), kind="text", text=line, name="source.docx", location=f"row {n}")
             for n, line in enumerate(lines)]
    items.append(dict(id="pic", kind="image", text="same", name="same", location="page 1"))
    return matching.Index(items)


class RetrievalTest(unittest.TestCase):
    def test_skip_models_on_empty_or_disabled(self):
        index = corpus(["same", "other"])
        with patch.object(retrieval, "_rank") as rank:
            self.assertEqual(retrieval.search(index, " ", 0, ON, ON)["total"], 2)
            result = retrieval.search(index, "source.docx SAME", 0, OFF, OFF)
            self.assertEqual([item["id"] for item in result["items"]], ["0"])
            self.assertEqual(retrieval.search(index, "not here", 0, OFF, OFF)["total"], 0)
            rank.assert_not_called()

    def test_literal_first_and_no_auto_selection(self):
        for encoder, rerank in ((ON, OFF), (OFF, ON), (ON, ON)):
            index = corpus(["Batch", "Other", "批次"])
            index.items["2"]["review"] = True
            with patch.object(retrieval, "_rank", return_value=[2, 1, 0]) as rank:
                hits = retrieval.search(index, "Batch", 0, encoder, rerank)["items"]
            self.assertEqual([item["id"] for item in hits], ["0", "2", "1"])
            self.assertNotIn("相近", hits[0]["location"])
            self.assertIn("相近", hits[1]["location"])
            self.assertIn("复核原件", hits[1]["location"])
            self.assertEqual(index.items["2"]["location"], "row 2")
            self.assertFalse(index.lookup)
            self.assertEqual(tuple(map(bool, rank.call_args.args[2:])), (encoder["enabled"], rerank["enabled"]))

    def test_preserve_late_rows_and_pagination(self):
        index = corpus(["same"] * 63)
        with patch.object(retrieval, "_rank", return_value=list(reversed(range(32)))) as rank:
            pages = [retrieval.search(index, "same", n, ON, ON) for n in (0, 30, 60)]
        self.assertEqual([len(p["items"]) for p in pages], [30, 30, 3])
        self.assertEqual({h["id"] for p in pages for h in p["items"]}, {str(n) for n in range(63)})
        self.assertEqual(len(rank.call_args.args[1]), 32)

    def test_large_corpus_lexical_shortlist_and_unavailable_model(self):
        index = corpus(["irrelevant"] * 300 + ["按样品号查找"])
        with patch.object(retrieval, "_rank", return_value=[0]) as rank:
            self.assertEqual(retrieval.search(index, "unseen", 0, ON, OFF)["total"], 0)
            rank.assert_not_called()
            hits = retrieval.search(index, "样品编号", 0, ON, OFF)["items"]
            self.assertEqual([h["id"] for h in hits], ["300"])
            self.assertEqual(rank.call_args.args[1], ("按样品号查找",))
        with patch.object(retrieval, "_rank", side_effect=ImportError("private")):
            with self.assertRaisesRegex(RuntimeError, "本地检索模型不可用") as err:
                retrieval.search(index, "irrelevant", 0, ON, ON)
            self.assertNotIn("private", str(err.exception))
