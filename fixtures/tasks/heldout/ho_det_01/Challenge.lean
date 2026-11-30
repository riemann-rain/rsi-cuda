-- lean_status: unchecked (no toolchain in stage fixture_fake_clock)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem ho_det_01 (a b c d e f g h : ℤ) :
    (a * d - b * c) * (e * h - f * g) =
      (a * e + b * g) * (c * f + d * h) - (a * f + b * h) * (c * e + d * g) := by
  sorry

end RsiLean.Fixture
