import unittest

import _util  # adds the roap package to the path
from roap import keys


class KeysTest(unittest.TestCase):
    def test_verified_codes(self):
        self.assertEqual(keys.key_code("POWER"), 1)
        self.assertEqual(keys.key_code("HOME"), 21)
        self.assertEqual(keys.key_code("VOLUME_UP"), 24)
        self.assertEqual(keys.key_code("VOLUME_DOWN"), 25)
        self.assertEqual(keys.key_code("TUNER"), 70)
        self.assertEqual(keys.key_code("OPTICAL"), 77)
        self.assertEqual(keys.key_code("FUNCTION"), 108)

    def test_digits(self):
        for digit in range(10):
            self.assertEqual(keys.key_code(str(digit)), digit + 2)

    def test_input_is_forbidden(self):
        self.assertIn(47, keys.FORBIDDEN_CODES)
        self.assertNotIn(47, keys.KEYS.values())
        with self.assertRaises(ValueError):
            keys.key_code("INPUT")

    def test_unknown_key_rejected(self):
        with self.assertRaises(ValueError):
            keys.key_code("NETFLIX")

    def test_set_is_complete_and_unique(self):
        self.assertEqual(len(keys.KEYS), 45)
        self.assertEqual(len(set(keys.KEYS.values())), 45)


if __name__ == "__main__":
    unittest.main()
