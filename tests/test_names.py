import unittest

from openms_email_sync.names import split_name


class SplitNameTests(unittest.TestCase):
    CASES = [
        ("Jane", ("Jane", "")),
        ("Jane Doe", ("Jane", "Doe")),
        ("Jane Mary Doe", ("Jane", "Mary Doe")),
        ("Maria de la Cruz", ("Maria", "de la Cruz")),
        ("Doe, Jane", ("Jane", "Doe")),
        ("Doe, Dr. Jane", ("Jane", "Doe")),
        ("Dr. Jane Doe", ("Jane", "Doe")),
        ("Prof Jane Doe", ("Jane", "Doe")),
        ("Prof. Dr. Jane Doe", ("Jane", "Doe")),
        ("  jane   doe ", ("jane", "doe")),
        ("Jane Doe, PhD", ("Jane", "Doe")),
        ("Jane Doe, Ph.D.", ("Jane", "Doe")),
        ("Dr", ("Dr", "")),
        ("Jane,", ("Jane", "")),
        ("", ("", "")),
        (None, ("", "")),
        ("   ", ("", "")),
        ("李 小龍", ("李", "小龍")),
    ]

    def test_cases(self):
        for raw, expected in self.CASES:
            with self.subTest(raw=raw):
                self.assertEqual(split_name(raw), expected)


if __name__ == "__main__":
    unittest.main()
