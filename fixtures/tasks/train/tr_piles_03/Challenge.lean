-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_piles_03 (n : ℕ) :
    ((fun p : ℤ × ℤ => (p.1 + 5, p.2 - 5))^[n] (1, 1)).1 +
      ((fun p : ℤ × ℤ => (p.1 + 5, p.2 - 5))^[n] (1, 1)).2 = (1 : ℤ) + 1 := by
  sorry

end RsiLean.Fixture
