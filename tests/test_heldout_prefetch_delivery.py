import json
import unittest
from dataclasses import replace
from zipfile import ZipFile

from examples.heldout_prefetch_delivery import ARCHIVE, charge, key_history
from rsi.schema import PublishedMacro


class PrefetchDeliveryTest(unittest.TestCase):
    def test_removal_readdition_and_revocation(self):
        with ZipFile(ARCHIVE) as archive:
            records = json.loads(archive.read("pair.json"))["masked"]["library"]
        macro, = [PublishedMacro.from_dict(r["record"]) for r in records if r["record_type"] == "macro"]
        versions = []
        for offset, (add, remove) in enumerate(((True, False), (False, True), (True, False), (False, False))):
            versions.append(dict(index_version=macro.index_version+offset, visible_ns=macro.visible_ns+offset,
                                 added_ids=[macro.macro_id] if add else [], removed_ids=[macro.macro_id] if remove else []))
        revoked = replace(macro, revoked_version=versions[-1]["index_version"])
        rows = key_history(versions, [revoked], macro.env_fingerprint, [1], lambda s: s.encode())
        self.assertEqual([r["macro_ids"] for r in rows], [[macro.macro_id], [], [macro.macro_id], []])
        self.assertEqual(rows[0]["lib_key"], rows[2]["lib_key"])
        self.assertNotEqual(rows[1]["lib_key"], rows[2]["lib_key"])
        self.assertEqual(charge(10, 10, "a", "a"), "B1")
        self.assertEqual(charge(9, 10, "a", "a"), "B0")
        self.assertEqual(charge(10, 10, "b", "a"), "B0")

    def test_archived_delivery(self):
        report = json.loads(ARCHIVE.with_name("heldout_prefetch_delivery.json").read_text())
        changes = [(r["version"], r["at_ns"]) for r in report["history"] if r["trigger"]]
        self.assertEqual(changes, [(0, 0), (4, 928760000)])
        self.assertEqual(report["history"][-1]["version"], 21)
        cases = report["cases"]
        self.assertEqual({n for n in cases if cases[n]["layout"] == "B1"}, {"dedicated", "exact_fit"})
        cells = json.loads(ARCHIVE.with_name("heldout_layout_cpu.json").read_text())["cells"]
        times = {c["label"]: c["on_path_ns"] for c in cells}
        for case in cases.values():
            schedule = case["schedule"]
            self.assertEqual(schedule["added_first_score_ns"], times[case["layout"]])
            self.assertEqual(schedule["attempts"], ["timed_out"])
            self.assertEqual(schedule["free_slots_after_stop"], [dict(at_ns=9680000000, free_slots=1)])
            self.assertEqual((schedule["choices"], schedule["completed"], schedule["applied"], schedule["artifacts"]),
                             (0, 0, 0, []))
