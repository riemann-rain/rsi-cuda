-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_piles_02 (n : ℕ) :
    ((fun p : ℤ × ℤ => (p.1 + 2, p.2 - 2))^[n] (4, 9)).1 +
      ((fun p : ℤ × ℤ => (p.1 + 2, p.2 - 2))^[n] (4, 9)).2 = (4 : ℤ) + 9 := by
  sorry

end RsiLean.Fixture
