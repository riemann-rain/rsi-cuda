-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_affine_03 (n x : ℕ) :
    ((fun y : ℕ => y + 12)^[n] x) % 4 = x % 4 := by
  sorry

end RsiLean.Fixture
