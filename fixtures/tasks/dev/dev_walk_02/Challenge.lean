-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem dev_walk_02 (n : ℕ) (x y : ℤ) :
    ((fun p : ℤ × ℤ => (p.1 + 2, p.2 + 2))^[n] (x, y)).1 -
      ((fun p : ℤ × ℤ => (p.1 + 2, p.2 + 2))^[n] (x, y)).2 = x - y := by
  sorry

end RsiLean.Fixture
