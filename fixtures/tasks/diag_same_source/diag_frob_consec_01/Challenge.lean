-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_frob_consec_01 : ∀ x : ZMod 6, x * (x + 1) * (x + 2) = 0 := by
  sorry

end RsiLean.Fixture
