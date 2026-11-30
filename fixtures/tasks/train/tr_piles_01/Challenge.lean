-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_piles_01 (n : ℕ) :
    ((fun p : ℤ × ℤ => (p.1 + 3, p.2 - 3))^[n] (5, 7)).1 +
      ((fun p : ℤ × ℤ => (p.1 + 3, p.2 - 3))^[n] (5, 7)).2 = (5 : ℤ) + 7 := by
  sorry

end RsiLean.Fixture
