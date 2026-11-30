-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_piles_01 (n : ℕ) :
    ((fun p : ℤ × ℤ => (p.1 + 4, p.2 - 4))^[n] (2, 3)).1 +
      ((fun p : ℤ × ℤ => (p.1 + 4, p.2 - 4))^[n] (2, 3)).2 = (2 : ℤ) + 3 := by
  sorry

end RsiLean.Fixture
