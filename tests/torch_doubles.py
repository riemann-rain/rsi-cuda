"""Model objects for the tests of the torch engine: small causal decoders
written with plain tensor operations and seeded weights. They have the
interface the engine expects from a model (``run`` and ``dims``) and an
explicit key/value state: per layer a (keys, values) pair of shape
[1, heads, positions, head size]. They stand in for a model so that the
engine can be exercised without model files; they model no real system and
their outputs mean nothing.

Importing this module needs ``torch``; the tests that use it are skipped
where it is absent.
"""

import math

import torch


class SeededDecoder(torch.nn.Module):
    """A causal decoder with learned position vectors. A pass over new ids
    continues a given state; the tensors of that state are read, never
    written: the grown keys and values are new tensors."""

    def __init__(self, *, vocabulary=320, width=32, heads=2, layers=2, max_positions=512,
                 seed=7):
        super().__init__()
        generator = torch.Generator().manual_seed(seed)

        def weights(*shape):
            values = torch.randn(*shape, generator=generator) * (1.0 / math.sqrt(shape[0]))
            return torch.nn.Parameter(values, requires_grad=False)

        self.heads = heads
        self.width = width
        self.token = weights(vocabulary, width)
        self.position = weights(max_positions, width)
        self.blocks = torch.nn.ParameterList()
        for _ in range(layers):
            for shape in ((width, width),) * 4 + ((width, 2 * width), (2 * width, width)):
                self.blocks.append(weights(*shape))
        self.layers = layers
        self.head = weights(width, vocabulary)
        self._dims = {"layers": layers, "vocabulary": vocabulary, "max_positions": max_positions}

    def dims(self):
        return dict(self._dims)

    @staticmethod
    def _normalise(x):
        return x / torch.sqrt((x * x).mean(dim=-1, keepdim=True) + 1e-5)

    def _split(self, x):                      # [n, width] -> [heads, n, head size]
        return x.reshape(x.shape[0], self.heads, -1).transpose(0, 1)

    def _positions(self, past, count):
        return self.position[past:past + count]

    def _grow(self, old, new):
        return torch.cat((old[0], new), dim=1)

    def run(self, input_ids, state, *, logits_to_keep):
        past = 0 if state is None else state[0][0].shape[2]
        count = input_ids.shape[1]
        x = self.token[input_ids[0]] + self._positions(past, count)
        grown = []
        # new position i may read every earlier position and itself
        blocked = torch.ones(count, past + count, dtype=torch.bool, device=x.device).triu(past + 1)
        for index in range(self.layers):
            q_w, k_w, v_w, o_w, up, down = self.blocks[6 * index:6 * index + 6]
            h = self._normalise(x)
            queries, keys, values = self._split(h @ q_w), self._split(h @ k_w), self._split(h @ v_w)
            if state is not None:
                keys = self._grow(state[index][0], keys)
                values = self._grow(state[index][1], values)
            scores = queries @ keys.transpose(-1, -2) / math.sqrt(keys.shape[-1])
            scores = scores.masked_fill(blocked, float("-inf"))
            mixed = torch.softmax(scores, dim=-1) @ values
            x = x + mixed.transpose(0, 1).reshape(count, self.width) @ o_w
            x = x + torch.relu(self._normalise(x) @ up) @ down
            grown.append((keys.unsqueeze(0), values.unsqueeze(0)))
        logits = self._normalise(x)[count - logits_to_keep:] @ self.head
        return logits.unsqueeze(0), tuple(grown)


class RaisingDecoder(SeededDecoder):
    """Once ``armed`` is set, every pass fails with a message that holds a
    directory and a figure."""

    MESSAGE = "cannot read /srv/models/abc/weights: 123456 bytes short"
    armed = False

    def run(self, input_ids, state, *, logits_to_keep):
        if self.armed:
            raise ValueError(self.MESSAGE)
        return super().run(input_ids, state, logits_to_keep=logits_to_keep)


class WritingDecoder(SeededDecoder):
    """A fault: a pass that continues a state scales the keys and values of
    that state in place, so the tensors of the caller change."""

    def _grow(self, old, new):
        old.mul_(1.5)
        return torch.cat((old[0], new), dim=1)


class ShiftedDecoder(SeededDecoder):
    """A fault: a pass that continues a state numbers its positions from
    zero again, as if nothing had come before."""

    def _positions(self, past, count):
        return self.position[0:count]
