-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_affine_01 (n x : ℕ) :
    ((fun y : ℕ => y + 14)^[n] x) % 7 = x % 7 := by
  sorry

end RsiLean.Fixture
