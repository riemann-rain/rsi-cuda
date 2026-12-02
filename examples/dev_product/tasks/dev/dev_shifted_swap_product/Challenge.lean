-- lean_check: none (opt-in dev probe; compile the expanded macro)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem dev_shifted_swap_product (n : ℕ) (x y : ℤ) :
    ((fun p : ℤ × ℤ => (p.2, p.1 + 1))^[n] (x, y)).1 *
      ((fun p : ℤ × ℤ => (p.2, p.1 + 1))^[n] (x, y)).2 = x * y := by
  sorry

end RsiLean.Fixture
