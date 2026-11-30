-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_frob_consec_01 : ∀ x : ZMod 6, x * (x + 1) * (x + 2) = 0 := by
  sorry

end RsiLean.Fixture
