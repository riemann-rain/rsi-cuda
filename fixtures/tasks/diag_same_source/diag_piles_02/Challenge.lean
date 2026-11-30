-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_piles_02 (n : ℕ) :
    ((fun p : ℤ × ℤ => (p.1 + 6, p.2 - 6))^[n] (10, 1)).1 +
      ((fun p : ℤ × ℤ => (p.1 + 6, p.2 - 6))^[n] (10, 1)).2 = (10 : ℤ) + 1 := by
  sorry

end RsiLean.Fixture
