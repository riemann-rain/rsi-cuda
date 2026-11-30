-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_piles_02 (n : ℕ) :
    ((fun p : ℤ × ℤ => (p.1 + 2, p.2 - 2))^[n] (4, 9)).1 +
      ((fun p : ℤ × ℤ => (p.1 + 2, p.2 - 2))^[n] (4, 9)).2 = (4 : ℤ) + 9 := by
  sorry

end RsiLean.Fixture
