-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_ring_diffsq_01 (a b : ℤ) : (a - b) * (a + b) = a ^ 2 - b ^ 2 := by
  sorry

end RsiLean.Fixture
