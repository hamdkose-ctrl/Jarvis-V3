import unittest

from jarvis.conversation_view import inventory_matches


class InventorySearchTests(unittest.TestCase):
    def test_search_keeps_original_rows_and_supports_turkish_i(self):
        names = ("Ankara.txt", "\u0130stanbul.txt", "I\u015f\u0131k.md", "Bursa.csv", "rapor [2].txt")
        self.assertEqual(inventory_matches(names, ""), tuple(enumerate(names)))
        self.assertEqual(inventory_matches(names, "  istANbul  "), ((1, names[1]),))
        self.assertEqual(inventory_matches(names, "I\u015eIK"), ((2, names[2]),))
        self.assertEqual(inventory_matches(names, "bUR"), ((3, names[3]),))
        self.assertEqual(inventory_matches(names, "[2]"), ((4, names[4]),))
        self.assertEqual(inventory_matches(names, "*"), ())
        self.assertEqual(inventory_matches(names, "d\u0131\u015far\u0131"), ())
