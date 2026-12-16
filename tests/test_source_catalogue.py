"""Contract checks for the shipped configuration, without pinning user choices."""
from pathlib import Path
import unittest

import collectors.readers  # Register the supported readers before validation.
from core.config import load_configuration
from core.source_registry import registered_source_readers


class ShippedConfigurationContractTests(unittest.TestCase):
    def test_shipped_configuration_is_valid_and_uses_registered_readers(self):
        config_dir = Path(__file__).resolve().parents[1] / "config"
        config, jobs = load_configuration(config_dir)

        self.assertTrue(config["enabled_devices"])
        readers = set(registered_source_readers())
        configured_readers = {job.reader for job in jobs}
        self.assertLessEqual(configured_readers, readers)

    def test_acquisition_code_does_not_embed_device_metric_namespaces(self):
        repository = Path(__file__).resolve().parents[1]
        acquisition_files = [repository / "collectors/gpu.py", repository / "collectors/disk.py"]
        acquisition_files.extend((repository / "collectors/readers").glob("*.py"))
        for path in acquisition_files:
            source = path.read_text(encoding="utf-8")
            with self.subTest(path=path.relative_to(repository)):
                self.assertNotIn('"gpu.', source)
                self.assertNotIn('"disk.', source)

    def test_configured_jobs_have_valid_scheduler_and_field_contracts(self):
        config_dir = Path(__file__).resolve().parents[1] / "config"
        _, jobs = load_configuration(config_dir)

        for job in jobs:
            with self.subTest(job=job.job_id):
                self.assertGreater(job.interval_ms, 0)
                self.assertGreater(job.timeout_ms, 0)
                self.assertIn(job.execution, {"thread", "process"})
                self.assertTrue(job.fields)
                self.assertTrue(all(field.get("id") and isinstance(field.get("pointer"), dict)
                                    for field in job.fields))


if __name__ == "__main__":
    unittest.main()
