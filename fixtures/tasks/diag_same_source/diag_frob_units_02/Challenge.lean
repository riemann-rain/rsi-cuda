-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_frob_units_02 : ∀ x : ZMod 13, x ≠ 0 → x ^ (13 - 1) = 1 := by
  sorry

end RsiLean.Fixture
