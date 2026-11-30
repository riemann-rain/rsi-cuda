-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_affine_03 (n x : ℕ) :
    ((fun y : ℕ => y + 12)^[n] x) % 4 = x % 4 := by
  sorry

end RsiLean.Fixture
