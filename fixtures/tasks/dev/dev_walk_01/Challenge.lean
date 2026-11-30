-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem dev_walk_01 (n : ℕ) (x y : ℤ) :
    ((fun p : ℤ × ℤ => (p.1 + 1, p.2 + 1))^[n] (x, y)).1 -
      ((fun p : ℤ × ℤ => (p.1 + 1, p.2 + 1))^[n] (x, y)).2 = x - y := by
  sorry

end RsiLean.Fixture
