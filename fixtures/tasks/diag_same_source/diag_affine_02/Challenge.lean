-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_affine_02 (n x : ℕ) :
    ((fun y : ℕ => y + 18)^[n] x) % 6 = x % 6 := by
  sorry

end RsiLean.Fixture
