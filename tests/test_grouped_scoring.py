"""CPU controls for grouped causal candidate scoring."""
from types import SimpleNamespace
import unittest

from rsi.backend import ExecutionError
from rsi.torch_backend import TorchEngine

try:
    import torch
except ImportError:
    torch = None


class PositionDecoder:
    """Next-token logits depend on every preceding ID and its absolute position."""

    def __init__(self):
        self.shapes = []

    def run(self, input_ids, state, *, logits_to_keep):
        self.shapes.append(tuple(input_ids.shape))
        past = state[0][0].shape[2] if state is not None else 0
        positions = torch.arange(past + 1, past + input_ids.shape[1] + 1)
        keys = input_ids[:, None, :, None]
        values = (positions * input_ids)[:, None, :, None]
        if state is not None:
            keys = torch.cat((state[0][0], keys), dim=2)
            values = torch.cat((state[0][1], values), dim=2)
        centers = values[:, 0, :, 0].cumsum(dim=1)[:, -logits_to_keep:] % 16
        logits = -(centers.unsqueeze(-1) - torch.arange(16)).abs().float()
        return logits, ((keys, values),)


@unittest.skipIf(torch is None, "requires the optional CPU torch runtime")
class GroupedScoringTest(unittest.TestCase):
    def setUp(self):
        self.decoder = PositionDecoder()
        self.engine = TorchEngine(SimpleNamespace(torch=torch), self.decoder, torch.device("cpu"), {})
        self.prompt = self.ids([2, 3, 5, 7])
        self.state, self.last = self.engine.extend(self.engine.empty_state(), self.prompt, want_last=True)

    def ids(self, tokens):
        return self.engine.h2d(self.engine.host_ids(tokens))

    def test_grouped_matches_serial_and_full_prompt(self):
        menu = [(1, 2, 3), (1,), (9, 6), (1, 2, 4), (1, 2, 3),
                (8, 2), (4, 1, 7), (10, 6, 11), (7, 1, 12, 2)]
        views = [self.ids(ids) for ids in menu]
        prefix_digest = self.engine.state_digest(self.state)
        self.decoder.shapes.clear()
        before = self.engine.counters()
        grouped = self.engine.score_group(self.state, self.last, views)
        after = self.engine.counters()
        self.assertCountEqual(self.decoder.shapes, [(4, 2), (1, 2), (2, 1), (1, 3)])
        self.assertEqual(after["forward_calls"] - before["forward_calls"], len(self.decoder.shapes))
        self.assertEqual(after["positions"] - before["positions"], sum(len(ids) - 1 for ids in menu))
        for key in ("h2d_bytes", "d2h_bytes", "h2d_calls", "d2h_calls"):
            self.assertEqual(after[key], before[key])
        self.assertEqual(self.engine.state_digest(self.state), prefix_digest)
        bits = [self.engine.d2h_bits(row) for row in grouped]
        self.assertEqual(bits, [self.engine.d2h_bits(self.engine.score(self.state, self.last, ids))
                                for ids in views])
        self.assertEqual(bits, [self.engine.d2h_bits(self.engine.reference(self.prompt, ids))
                                for ids in views])
        self.assertEqual([len(row) for row in bits], list(map(len, menu)))
        self.assertTrue(all(torch.isfinite(row.tensor).all().item() for row in grouped))
        self.assertEqual(bits[0], bits[4])             # duplicate candidates
        self.assertEqual(bits[0][:2], bits[3][:2])     # shared prefix, different third token
        self.assertNotEqual(bits[0][-1], bits[3][-1])

    def test_empty_inputs(self):
        valid, empty = self.ids([1, 2]), self.ids([])
        before = self.engine.counters()
        self.assertEqual(self.engine.score_group(self.state, self.last, []), [])
        with self.assertRaises(ExecutionError) as error:
            self.engine.score_group(self.state, self.last, [valid, valid, empty])
        self.assertEqual(error.exception.code, "state_fault")
        self.assertEqual(self.engine.counters(), before)
