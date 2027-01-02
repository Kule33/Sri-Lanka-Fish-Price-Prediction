import unittest

from src.preprocessing import split_dataset


def record(fish, forecast, target):
    study, _ = split_dataset.features.reporting_schedule()
    return {
        "fish_type": fish,
        "reporting_period": forecast,
        "target_reporting_period": target,
        "forecast_cutoff_local": study[forecast].cutoff.isoformat(),
    }


class TargetPeriodSplitTests(unittest.TestCase):
    def test_target_at_boundary_goes_into_its_own_partition(self):
        before = record("anchovy", "2026-04-W3", "2026-04-W4")
        validation = record("anchovy", "2026-04-W4", "2026-05-W1")
        first_test = record("trevally (l)", "2026-07-W4", "2026-08-W1")
        same_target = record("anchovy", "2026-07-W4", "2026-08-W1")
        partitions, duplicates = split_dataset.split_rows([first_test, validation, same_target, before])
        self.assertEqual(partitions["train"], [before])
        self.assertEqual(partitions["validation"], [validation])
        self.assertEqual(partitions["test"], [same_target, first_test])
        self.assertFalse(any(duplicates.values()))

    def test_duplicate_fish_target_period_is_rejected(self):
        row = record("anchovy", "2026-04-W3", "2026-04-W4")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            split_dataset.split_rows([row, row.copy()])

    def test_next_observed_period_cannot_replace_next_scheduled_period(self):
        row = record("anchovy", "2026-09-W3", "2026-10-W1")
        with self.assertRaisesRegex(ValueError, "study calendar"):
            split_dataset.split_rows([row])


if __name__ == "__main__":
    unittest.main()
