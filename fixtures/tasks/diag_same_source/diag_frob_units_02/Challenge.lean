-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_frob_units_02 : ∀ x : ZMod 13, x ≠ 0 → x ^ (13 - 1) = 1 := by
  sorry

end RsiLean.Fixture
