-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_piles_02 (n : ℕ) :
    ((fun p : ℤ × ℤ => (p.1 + 6, p.2 - 6))^[n] (10, 1)).1 +
      ((fun p : ℤ × ℤ => (p.1 + 6, p.2 - 6))^[n] (10, 1)).2 = (10 : ℤ) + 1 := by
  sorry

end RsiLean.Fixture
