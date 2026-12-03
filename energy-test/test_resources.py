import unittest

from resources import counters, io_counters, summarize


def stats(cpu, memory, read, write):
    return {
        "cpu_stats": {"cpu_usage": {"total_usage": cpu}},
        "memory_stats": {"usage": memory},
        "blkio_stats": {
            "io_service_bytes_recursive": [
                {"op": "Read", "value": read},
                {"op": "Write", "value": write},
            ]
        },
        "networks": {"eth0": {"rx_bytes": read, "tx_bytes": write}},
    }


class ResourceTests(unittest.TestCase):
    def test_cgroup_io_sums_devices_and_accepts_readable_empty_counter(self):
        self.assertEqual(
            io_counters("8:0 rbytes=4 wbytes=8 rios=1 wios=2\n8:1 rbytes=6 wbytes=2 rios=2 wios=1"),
            {"read_bytes": 10, "write_bytes": 10, "read_operations": 3, "write_operations": 3},
        )
        self.assertEqual(io_counters("")["read_bytes"], 0)
        with self.assertRaises(ValueError):
            io_counters("8:0 rbytes=4")

    def test_resource_units_and_deltas(self):
        samples = [
            {
                "seconds": t,
                "containers": {"worker": {"id": "abc", **counters(stats(cpu, mem, r, w))}},
            }
            for t, cpu, mem, r, w in [(0, 100, 10, 3, 4), (1, 200, 30, 5, 8), (2, 400, 20, 9, 12)]
        ]
        row = summarize(samples)["services"]["worker"]
        self.assertEqual(row["memory_median_bytes"], 20)
        self.assertEqual(row["memory_sampled_peak_bytes"], 30)
        self.assertEqual(row["read_bytes"], 6)
        self.assertEqual(row["write_bytes"], 8)
        self.assertEqual(row["network_rx_bytes"], 6)
        self.assertIsNone(row["read_operations"])
        self.assertTrue(summarize(samples)["gaps"])

    def test_restarts_counter_resets_and_missing_containers_reject(self):
        first = {
            "seconds": 0,
            "containers": {"worker": {"id": "a", **counters(stats(10, 10, 3, 4))}},
        }
        for changed in (
            {"worker": {"id": "b", **counters(stats(20, 10, 3, 4))}},
            {"worker": {"id": "a", **counters(stats(1, 10, 3, 4))}},
            {},
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                summarize([first, {"seconds": 1, "containers": changed}])

    def test_missing_resource_counters_stay_null(self):
        row = counters({})
        self.assertIsNone(row["memory_usage_bytes"])
        self.assertIsNone(row["read_bytes"])
        with self.assertRaises(ValueError):
            summarize([])
