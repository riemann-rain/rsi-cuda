-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_piles_zmod_02 (n : ℕ) (x y : ZMod 7) :
    ((fun p : ZMod 7 × ZMod 7 => (p.1 + 3, p.2 - 3))^[n] (x, y)).1 +
      ((fun p : ZMod 7 × ZMod 7 => (p.1 + 3, p.2 - 3))^[n] (x, y)).2 = x + y := by
  sorry

end RsiLean.Fixture
