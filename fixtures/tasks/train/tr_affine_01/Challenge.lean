-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_affine_01 (n x : ℕ) :
    ((fun y : ℕ => y + 6)^[n] x) % 3 = x % 3 := by
  sorry

end RsiLean.Fixture
