-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem dev_sq_01 : ∀ x : ZMod 4, x ^ 2 = 0 ∨ x ^ 2 = 1 := by
  sorry

end RsiLean.Fixture
