"""Darwin 22 registers interrupt parents by AAPL,phandle."""
from pathlib import Path
import struct
import sys
import unittest

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / "scripts"), str(root / ".local/ref/UniXNU/scripts")]
from check_board import check_interrupts, darwin_adt, decode_adt
from unixnu import devicetree as fdt


class InterruptTests(unittest.TestCase):
    def setUp(self):
        self.gic = struct.pack("<I", 1)
        self.gpio = struct.pack("<I", 2)
        self.tree = fdt.node("device-tree", children=[fdt.node("arm-io", children=[
            fdt.node("timer", [("interrupt-parent", self.gic),
                               ("interrupts", struct.pack("<3I", 1, 4, 0xff08))]),
            fdt.node("intc", [("phandle", self.gic), ("interrupt-controller", b""),
                              ("#interrupt-cells", struct.pack("<I", 3))]),
            fdt.node("tlmm", [("phandle", self.gpio), ("interrupt-controller", b""),
                              ("#interrupt-cells", struct.pack("<I", 2)),
                              ("interrupt-parent", self.gic), ("interrupts", struct.pack("<3I", 0, 208, 0))])
        ])])

    def test_publish_controllers_before_iokit_mapping(self):
        original = decode_adt(self.tree)
        with self.assertRaisesRegex(ValueError, "AAPL,phandle"):
            check_interrupts(original)
        data = darwin_adt(self.tree, fdt)
        self.assertEqual(darwin_adt(data, fdt), data)
        actual = decode_adt(data)
        check_interrupts(actual)
        for name, handle in (("intc", self.gic), ("tlmm", self.gpio)):
            self.assertEqual(actual["/device-tree/arm-io/" + name].pop("AAPL,phandle"), handle)
        self.assertEqual(actual, original)

    def test_reject_broken_interrupt_references(self):
        for node, changes in (
                ("timer", {"interrupt-parent": struct.pack("<I", 3)}),
                ("timer", {"interrupts": bytes(8)}),
                ("tlmm", {"AAPL,phandle": self.gic, "phandle": self.gic}),
                ("tlmm", {"AAPL,phandle": self.gic}),
                ("intc", {"#interrupt-cells": bytes(4)})):
            with self.subTest(node=node, changes=changes):
                nodes = decode_adt(darwin_adt(self.tree, fdt))
                nodes["/device-tree/arm-io/" + node].update(changes)
                with self.assertRaises(ValueError):
                    check_interrupts(nodes)
