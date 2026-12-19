import unittest
from compare_materialization_evidence import compare


class CompareTests(unittest.TestCase):
    def test_equal(self):
        a = {"result": "PASS", "controls": {"one": {"hash": "abc"}}}
        self.assertEqual(compare(a, a), compare(a, dict(a)))

    def test_reject_invalid(self):
        good = {"result": "PASS", "controls": {"one": 1}}
        for bad in (None, {}, {"result": "FAIL", "controls": {"one": 1}},
                    {"result": "PASS", "controls": {}},
                    {"result": "PASS", "controls": {"one": 2}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                compare(good, bad)


if __name__ == "__main__":
    unittest.main()
