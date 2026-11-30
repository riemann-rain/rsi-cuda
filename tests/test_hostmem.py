"""Tests for rsi.hostmem: the memory counters of the own process. The
figures differ from run to run and from machine to machine; the tests check
their form only and keep none of them."""

import sys
import unittest
from unittest import mock

from rsi import hostmem

KEYS = ["working_set_bytes", "peak_working_set_bytes", "commit_bytes", "source"]
FIGURES = KEYS[:3]
EXPECTED_SOURCE = {"win32": "windows_psapi", "linux": "proc", "darwin": "getrusage"}


class HostMemoryTests(unittest.TestCase):
    def test_returns_integers_or_none_with_a_source(self):
        record = hostmem.process_memory()
        self.assertEqual(list(record), KEYS)
        self.assertIn(record["source"], hostmem.MEMORY_SOURCES)
        self.assertEqual(hostmem.MEMORY_SOURCES,
                         ("windows_psapi", "proc", "getrusage", "not_available"))
        for name in FIGURES:
            value = record[name]
            if value is not None:
                self.assertIs(type(value), int, name)
                self.assertGreater(value, 0, name)
        if sys.platform in EXPECTED_SOURCE:
            self.assertEqual(record["source"], EXPECTED_SOURCE[sys.platform])
            self.assertIsNotNone(record["peak_working_set_bytes"])
        if record["source"] == "not_available":
            self.assertEqual([record[name] for name in FIGURES], [None, None, None])
        if record["source"] in ("windows_psapi", "proc"):
            self.assertIsNotNone(record["working_set_bytes"])

    def test_peak_is_at_least_current(self):
        ballast = bytearray(8 << 20)             # held while the counters are read
        record = hostmem.process_memory()
        current, peak = record["working_set_bytes"], record["peak_working_set_bytes"]
        if current is not None and peak is not None:
            self.assertGreaterEqual(peak, current)
        if peak is not None:
            self.assertGreaterEqual(peak, len(ballast) // 2)
            self.assertGreaterEqual(hostmem.process_memory()["peak_working_set_bytes"], peak)

    def test_never_raises(self):
        empty = {"working_set_bytes": None, "peak_working_set_bytes": None, "commit_bytes": None,
                 "source": "not_available"}

        def boom(*args, **kwargs):
            raise OSError("cannot read /srv/secret/status")

        for readers in ({"side_effect": boom}, {"return_value": None}):
            with mock.patch.object(hostmem, "_windows", **readers), \
                    mock.patch.object(hostmem, "_unix", **readers):
                self.assertEqual(hostmem.process_memory(), empty)
        # the readers of the other platforms fail softly here too
        with mock.patch.object(hostmem, "_status_file", side_effect=boom), \
                mock.patch.object(hostmem, "_rusage_peak", side_effect=boom):
            self.assertIsNone(hostmem._unix())
        with mock.patch.object(hostmem, "_status_file",
                               return_value={"VmRSS": 4096, "VmHWM": 8192}), \
                mock.patch.object(hostmem, "_rusage_peak", return_value=None):
            self.assertEqual(hostmem._unix(), {"working_set_bytes": 4096,
                                               "peak_working_set_bytes": 8192,
                                               "commit_bytes": None, "source": "proc"})
        with mock.patch.object(hostmem, "_status_file", return_value={}), \
                mock.patch.object(hostmem, "_rusage_peak", return_value=12288):
            self.assertEqual(hostmem._unix(), {"working_set_bytes": None,
                                               "peak_working_set_bytes": 12288,
                                               "commit_bytes": None, "source": "getrusage"})
        with mock.patch.object(hostmem, "_status_file", return_value={"VmRSS": 4096}), \
                mock.patch.object(hostmem, "_rusage_peak", return_value=1024):
            self.assertEqual(hostmem._unix()["peak_working_set_bytes"], 4096)


if __name__ == "__main__":
    unittest.main()
