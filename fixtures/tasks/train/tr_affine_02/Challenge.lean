-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_affine_02 (n x : ℕ) :
    ((fun y : ℕ => y + 10)^[n] x) % 5 = x % 5 := by
  sorry

end RsiLean.Fixture
