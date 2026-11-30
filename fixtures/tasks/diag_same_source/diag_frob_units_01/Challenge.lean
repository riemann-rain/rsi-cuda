-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_frob_units_01 : ∀ x : ZMod 7, x ≠ 0 → x ^ (7 - 1) = 1 := by
  sorry

end RsiLean.Fixture
