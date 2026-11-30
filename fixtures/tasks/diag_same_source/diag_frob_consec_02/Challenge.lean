-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_frob_consec_02 : ∀ x : ZMod 24, x * (x + 1) * (x + 2) * (x + 3) = 0 := by
  sorry

end RsiLean.Fixture
