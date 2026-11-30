-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_affine_01 (n x : ℕ) :
    ((fun y : ℕ => y + 14)^[n] x) % 7 = x % 7 := by
  sorry

end RsiLean.Fixture
