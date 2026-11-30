-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_affine_02 (n x : ℕ) :
    ((fun y : ℕ => y + 10)^[n] x) % 5 = x % 5 := by
  sorry

end RsiLean.Fixture
