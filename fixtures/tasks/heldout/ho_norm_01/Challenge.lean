-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem ho_norm_01 (n : ℕ) (x y : ℤ) :
    ((fun p : ℤ × ℤ => (3 * p.1 + 4 * p.2, 2 * p.1 + 3 * p.2))^[n] (x, y)).1 ^ 2 -
      2 * ((fun p : ℤ × ℤ => (3 * p.1 + 4 * p.2, 2 * p.1 + 3 * p.2))^[n] (x, y)).2 ^ 2 =
      x ^ 2 - 2 * y ^ 2 := by
  sorry

end RsiLean.Fixture
