import unittest

from core.units import convert_value, is_known_unit


class UnitTests(unittest.TestCase):
    def test_project_unit_vocabulary_uses_human_readable_symbols(self):
        for unit in ("°C", "RPM", "kB/s", "MiB", "GiB", "B", "V", "W", "Hz"):
            self.assertTrue(is_known_unit(unit), unit)
        for unit in ("Cel", "min-1", "kBy/s", "MiBy", "By", "packages", "events", "bitmask", "load"):
            self.assertFalse(is_known_unit(unit), unit)
        for unit in ("count", "lanes", "sectors", "h"):
            self.assertTrue(is_known_unit(unit), unit)

    def test_explicit_conversion_uses_registered_units(self):
        self.assertAlmostEqual(convert_value(50.0, "°C", "K"), 323.15)
        self.assertAlmostEqual(convert_value(1, "GiB", "B"), 1024**3)
        self.assertAlmostEqual(convert_value(1, "kB/s", "B/s"), 1000)

    def test_conversion_rejects_incompatible_dimensions(self):
        with self.assertRaisesRegex(ValueError, "incompatible units"):
            convert_value(1, "W", "V")
        with self.assertRaisesRegex(ValueError, "incompatible units"):
            convert_value(16, "lanes", "count")


if __name__ == "__main__":
    unittest.main()
