-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_piles_03 (n : ℕ) :
    ((fun p : ℤ × ℤ => (p.1 + 5, p.2 - 5))^[n] (1, 1)).1 +
      ((fun p : ℤ × ℤ => (p.1 + 5, p.2 - 5))^[n] (1, 1)).2 = (1 : ℤ) + 1 := by
  sorry

end RsiLean.Fixture
