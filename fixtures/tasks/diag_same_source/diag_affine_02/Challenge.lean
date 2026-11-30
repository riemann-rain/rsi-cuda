-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_affine_02 (n x : ℕ) :
    ((fun y : ℕ => y + 18)^[n] x) % 6 = x % 6 := by
  sorry

end RsiLean.Fixture
