-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_frob_02 : ∀ x : ZMod 7, x ^ 7 = x := by
  sorry

end RsiLean.Fixture
