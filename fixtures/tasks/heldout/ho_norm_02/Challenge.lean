-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem ho_norm_02 (n : ℕ) (x y : ℤ) :
    ((fun p : ℤ × ℤ => (9 * p.1 + 20 * p.2, 4 * p.1 + 9 * p.2))^[n] (x, y)).1 ^ 2 -
      5 * ((fun p : ℤ × ℤ => (9 * p.1 + 20 * p.2, 4 * p.1 + 9 * p.2))^[n] (x, y)).2 ^ 2 =
      x ^ 2 - 5 * y ^ 2 := by
  sorry

end RsiLean.Fixture
