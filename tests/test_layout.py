"""Tests for the layout tables of rsi.resource: the named physical layouts,
their two switches and arm labels, cell names, and the tables of physical
components, block states and contract-metric sources. No backend runs here
and no number is produced."""

import ast
import unittest
from pathlib import Path

from rsi import schema as S
from rsi.resource import (CONTRACT_METRIC_SOURCES, LAYOUT_ARM_LABELS, LAYOUT_SWITCHES,
                          LAYOUT_TABLE, MEMORY_KEYS, NOT_MEASURED, PHYSICAL_BLOCK_STATES,
                          PHYSICAL_COMPONENTS, PHYSICAL_PARTITION, RESERVED_SWITCH_VALUES,
                          RESOURCE_COMPONENTS, TWIN_SUFFIX, ColdHotCache, LayoutSpec,
                          PhysicalLayout, cell_layout, layout_for_arm, layout_from_switches,
                          layout_named, switch_distance)

REPO = Path(__file__).resolve().parents[1]
# name -> (retain, prefetch, arm label, simulator layout)
EXPECTED = {"recompute": ("none", "off", None, None),
            "on_demand": ("sequence", "off", "B0", PhysicalLayout.ON_DEMAND),
            "prefetch_deps": ("sequence", "events", "B1", PhysicalLayout.PREFETCH_DEPS)}


class LayoutTests(unittest.TestCase):
    def test_named_layouts_and_switches(self):
        self.assertEqual(list(LAYOUT_TABLE), list(EXPECTED))
        self.assertEqual(list(LAYOUT_SWITCHES), ["retain", "prefetch"])
        for name, (retain, prefetch, arm, member) in EXPECTED.items():
            layout = layout_named(name)
            self.assertEqual((layout.name, layout.retain, layout.prefetch),
                             (name, retain, prefetch))
            self.assertEqual(layout.switches(), {"retain": retain, "prefetch": prefetch})
            self.assertEqual(layout.to_dict(),
                             {"name": name, "retain": retain, "prefetch": prefetch})
            self.assertEqual(layout.physical_arm(), arm)
            self.assertIs(layout.enum(), member)
            self.assertEqual(layout_from_switches(layout.switches()), layout)
            self.assertEqual(layout_from_switches(dict(reversed(list(layout.switches().items())))),
                             layout)
            for switch, value in layout.switches().items():
                self.assertIn(value, LAYOUT_SWITCHES[switch])
            if arm is not None:
                self.assertEqual(layout_for_arm(arm), layout)
        # the arm labels are reserved arms of the logic command, one layout each
        self.assertEqual(LAYOUT_ARM_LABELS, {"on_demand": "B0", "prefetch_deps": "B1"})
        self.assertTrue(set(LAYOUT_ARM_LABELS.values()) <= set(S.RESERVED_ARMS))
        for bad in ("A3", "b0", "on_demand", "", None):
            with self.assertRaises(S.SchemaError):
                layout_for_arm(bad)
        for bad in ("on_demand" + TWIN_SUFFIX, "B0", "ON_DEMAND", "", None, 3, ["recompute"]):
            with self.assertRaises(S.SchemaError):
                layout_named(bad)

    def test_neighbours_differ_by_one_switch(self):
        recompute, on_demand, prefetch_deps = (layout_named(n) for n in LAYOUT_TABLE)
        self.assertEqual(switch_distance(recompute, on_demand), 1)
        self.assertEqual(switch_distance(on_demand, prefetch_deps), 1)
        self.assertEqual(switch_distance(recompute, prefetch_deps), 2)
        self.assertEqual(recompute.retain, "none")           # the switch of the first pair
        self.assertNotEqual(on_demand.retain, recompute.retain)
        self.assertNotEqual(prefetch_deps.prefetch, on_demand.prefetch)
        for a in (recompute, on_demand, prefetch_deps):
            self.assertEqual(switch_distance(a, a), 0)
            for b in (recompute, on_demand, prefetch_deps):
                self.assertEqual(switch_distance(a, b), switch_distance(b, a))

    def test_invalid_and_reserved_values(self):
        with self.assertRaises(S.SchemaError):
            layout_from_switches({"retain": "none", "prefetch": "events"})
        self.assertEqual(RESERVED_SWITCH_VALUES,
                         {"retain": ("task",), "prefetch": ("arrival", "speculative")})
        for switch, values in RESERVED_SWITCH_VALUES.items():
            self.assertEqual(set(values) & set(LAYOUT_SWITCHES[switch]), set())
            for value in values:
                for base in LAYOUT_TABLE.values():
                    with self.assertRaises(NotImplementedError):
                        layout_from_switches(dict(base, **{switch: value}))
        # a value that is neither implemented nor reserved is invalid, also
        # next to a reserved one
        for bad in ({"retain": "always", "prefetch": "off"},
                    {"retain": "sequence", "prefetch": "Events"},
                    {"retain": "always", "prefetch": "arrival"},
                    {"retain": "task", "prefetch": 1},
                    {"retain": None, "prefetch": "off"},
                    {"retain": ["none"], "prefetch": "off"}):
            with self.assertRaises(S.SchemaError):
                layout_from_switches(bad)
        # the keys are exactly the two switches
        for bad in ({"retain": "sequence"}, {}, None, "on_demand", [("retain", "none")],
                    {"retain": "sequence", "prefetch": "off", "candidate_mode": "single"}):
            with self.assertRaises(S.SchemaError):
                layout_from_switches(bad)
        # a spec is always a row of the table
        for args in (("on_demand", "none", "off"), ("recompute", "none", "events"),
                     ("other", "sequence", "off"), ("on_demand" + TWIN_SUFFIX, "sequence", "off"),
                     (None, "sequence", "off"), (["on_demand"], "sequence", "off")):
            with self.assertRaises(S.SchemaError):
                LayoutSpec(*args)

    def test_layout_digest_is_stable_and_distinct(self):
        digests = []
        for name in LAYOUT_TABLE:
            first, second = layout_named(name), layout_named(name)
            self.assertIsNot(first, second)
            self.assertEqual(first, second)
            self.assertEqual(first.digest(), second.digest())
            self.assertEqual(first.digest(), S.sha256_hex(first.to_dict()))
            S.check_hex64(first.digest(), "digest")
            self.assertEqual(layout_from_switches(first.switches()).digest(), first.digest())
            digests.append(first.digest())
        self.assertEqual(len(set(digests)), len(LAYOUT_TABLE))
        # the twin cell is the same layout, so it has the same digest
        self.assertEqual(cell_layout("on_demand" + TWIN_SUFFIX)[0].digest(),
                         layout_named("on_demand").digest())

    def test_cell_names(self):
        self.assertEqual(TWIN_SUFFIX, "-twin")
        self.assertEqual(cell_layout("on_demand-twin"), (layout_named("on_demand"), "twin"))
        for name in LAYOUT_TABLE:
            self.assertEqual(cell_layout(name), (layout_named(name), "primary"))
        for role in (cell_layout("on_demand")[1], cell_layout("on_demand-twin")[1]):
            self.assertIn(role, S.CELL_ROLES)
        # a twin of another layout, and anything else, is refused
        for bad in ("recompute-twin", "prefetch_deps-twin", "on_demand-twin-twin", "-twin",
                    "twin", "on_demand-", "on_demand_twin", "B0", "B0-twin", "", None, 7):
            with self.assertRaises(S.SchemaError):
                cell_layout(bad)

    def test_simulator_layout_enum_is_unchanged(self):
        self.assertEqual([(m.name, m.value) for m in PhysicalLayout],
                         [("ON_DEMAND", "on_demand"), ("PREFETCH_DEPS", "prefetch_deps")])
        # every simulator layout is a named layout with an arm label; the
        # diagnostic layout has neither a simulator layout nor a label
        for member in PhysicalLayout:
            layout = layout_named(member.value)
            self.assertIs(layout.enum(), member)
            self.assertIsNotNone(layout.physical_arm())
            self.assertIs(ColdHotCache(layout.enum()).layout, member)
        with self.assertRaises(ValueError):
            PhysicalLayout("recompute")
        with self.assertRaises(S.SchemaError):
            ColdHotCache(layout_named("recompute").enum())

    def test_component_tables(self):
        # the partition: five host intervals of one chunk, all components
        self.assertEqual(PHYSICAL_PARTITION,
                         ("pre_sync_ns", "prep_ns", "launch_ns", "wait_ns", "select_ns"))
        for name in PHYSICAL_PARTITION + ("service_ns",):
            self.assertEqual(PHYSICAL_COMPONENTS[name], "ns")
        self.assertNotIn("service_ns", PHYSICAL_PARTITION)
        # every unit is known, and a name says its unit
        self.assertEqual(set(PHYSICAL_COMPONENTS.values()), {"ns", "bytes", "count"})
        self.assertEqual(set(PHYSICAL_BLOCK_STATES.values()), {"ns", "bytes", "count", "readings"})
        for table in (PHYSICAL_COMPONENTS, PHYSICAL_BLOCK_STATES):
            for name, unit in table.items():
                self.assertEqual(unit == "ns", name.endswith("_ns"), name)
                self.assertEqual(unit == "bytes", "_bytes" in name, name)
        # the counted components are the cumulative counters of an engine
        self.assertEqual([n for n, u in PHYSICAL_COMPONENTS.items() if u != "ns"],
                         ["h2d_bytes", "d2h_bytes", "h2d_calls", "d2h_calls", "forward_calls",
                          "positions"])
        # components, block states and the simulator's components never share a name
        self.assertEqual(len(PHYSICAL_COMPONENTS), 15)
        self.assertEqual(len(PHYSICAL_BLOCK_STATES), 11)
        self.assertEqual(set(PHYSICAL_COMPONENTS) & set(PHYSICAL_BLOCK_STATES), set())
        self.assertEqual(set(PHYSICAL_COMPONENTS) & set(RESOURCE_COMPONENTS), set())
        self.assertEqual(set(PHYSICAL_BLOCK_STATES) & set(RESOURCE_COMPONENTS), set())
        # there is no scalar total among the components (the one total among
        # the block states is the memory size of the device)
        self.assertFalse(any("total" in n for n in PHYSICAL_COMPONENTS))
        self.assertEqual([n for n in PHYSICAL_BLOCK_STATES if "total" in n],
                         ["device_total_bytes"])
        # the memory keys of an engine: byte figures and allocator counters
        self.assertEqual(len(MEMORY_KEYS), 9)
        self.assertEqual(len(set(MEMORY_KEYS)), 9)
        self.assertEqual([k for k in MEMORY_KEYS if not k.endswith("_bytes")],
                         ["num_device_alloc", "num_alloc_retries", "num_ooms",
                          "num_sync_all_streams"])
        # the seven physical contract metrics have sources
        self.assertEqual(set(CONTRACT_METRIC_SOURCES),
                         {"gpu_ms", "bytes_h2d", "bytes_d2h", "peak_hbm_bytes",
                          "peak_host_bytes", "planning_ms", "queued_ms"})
        self.assertTrue(set(CONTRACT_METRIC_SOURCES) <= set(S.REQUIRED_METRICS))
        self.assertTrue(set(NOT_MEASURED) <= set(CONTRACT_METRIC_SOURCES))
        units = dict(PHYSICAL_COMPONENTS, **PHYSICAL_BLOCK_STATES)
        units["peak_working_set_bytes"] = "bytes"      # the process counter; see the table
        for metric, sources in CONTRACT_METRIC_SOURCES.items():
            self.assertTrue(sources, metric)
            self.assertEqual(len(set(sources)), len(sources), metric)
            for source in sources:
                self.assertEqual(units[source], "ns" if metric.endswith("_ms") else "bytes",
                                 (metric, source))
        self.assertEqual(CONTRACT_METRIC_SOURCES["planning_ms"], ("prep_ns", "select_ns"))
        self.assertEqual(CONTRACT_METRIC_SOURCES["peak_hbm_bytes"],
                         ("hbm_allocated_peak_bytes", "hbm_reserved_bytes"))

    def test_resource_module_reads_no_clock(self):
        # Checked on the syntax tree, so that prose in comments and docstrings
        # does not count: the module imports no clock, names none, and reads
        # no attribute of a module called time.
        tree = ast.parse((REPO / "rsi" / "resource.py").read_text(encoding="utf-8"))
        imported, names, attribute_owners = set(), set(), set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported.add("." * node.level + (node.module or ""))
            elif isinstance(node, ast.Name):
                names.add(node.id)
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                attribute_owners.add(node.value.id)
        self.assertEqual(imported, {"__future__", "enum", "hashlib", "random", "re",
                                    "dataclasses", "typing", ".schema"})
        clock_words = {"time", "datetime", "perf_counter", "perf_counter_ns", "monotonic",
                       "monotonic_ns", "process_time", "process_time_ns", "time_ns", "sleep"}
        self.assertEqual(names & clock_words, set())
        self.assertEqual(attribute_owners & clock_words, set())


if __name__ == "__main__":
    unittest.main()
