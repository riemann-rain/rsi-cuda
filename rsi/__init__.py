"""Offline experiment harness over Lean 4 fixture tasks.

Stage fixture_fake_clock: four selection arms on a deterministic fake clock;
every outcome is simulated. Stage physical_factorial (first half): one frozen
scoring workload, replayed from a simulated logic trace, run under several
execution layouts; the toy backend gives simulated costs, the torch backend
measured physical costs on one machine. Physical costs are never read as a
change in reasoning ability. The core imports the standard library only; the
torch backend imports its optional libraries inside functions of one module.
"""

__version__ = "0.1.0"
